"""Integration tests for the T-506 onboarding routes (T-508 gate rule).

Covers:
- ``GET  /settings/onboarding``       → defaults (archetype null only).
- ``PUT  /settings/onboarding``       → persists + echoes.
- ``GET/POST /settings/overrides``    → round-trip the overrides markdown.
- ``GET  /settings/scoring_prompt``   → returns the three-layer resolved prompt.
- ``POST /onboarding/classify_archetype`` → classifier path with a stub LLM.

T-508 removed ``POST /onboarding/finish`` / ``POST /onboarding/reset``:
the gate now reads file state via ``/settings/personalization``. The
``onboarded`` field was also removed from the ``/settings/onboarding``
schema — archetype is the only remaining knob on that route.

The LLM is stubbed at import boundary; prompt file IO is redirected to a
``tmp_path`` layout so the tests do not touch the repo's real prompts.
The per-user settings row (``core.settings_store``) is an in-memory row
with the store's UPSERT contract (a ``None`` value keeps the stored one).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from api.main import app
from api.routes import onboarding as onboarding_route, settings as settings_route
from core.profile import archetype_classifier
from core.scoring_prompts import resolver as resolver_mod
from core.settings_store import _DEFAULTS


@pytest.fixture
def redirect_settings(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Back the settings routes with one in-memory row.

    Returns the list of raw dicts passed to ``save_user_settings``.
    """
    row: dict[str, Any] = {}
    saves: list[dict[str, Any]] = []

    def _load(_user_id: Any = None) -> dict[str, Any]:
        return {**_DEFAULTS, **row}

    def _save(_user_id: Any, data: dict[str, Any]) -> None:
        saves.append(dict(data))
        row.update({k: v for k, v in data.items() if v is not None})

    for module in (settings_route, onboarding_route):
        monkeypatch.setattr(module, "load_user_settings", _load)
        monkeypatch.setattr(module, "save_user_settings", _save)
    return saves


@pytest.fixture
def redirect_prompts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Set up the prompts/ layout and redirect resolver + settings route."""
    prompts_dir = tmp_path / "prompts"
    (prompts_dir / "archetypes").mkdir(parents=True)
    (prompts_dir / "user").mkdir(parents=True)
    (prompts_dir / "filter_job_base.md").write_text(
        "BASE PROMPT CONTENT\n",
        encoding="utf-8",
    )
    (prompts_dir / "archetypes" / "backend.md").write_text(
        "BACKEND ARCHETYPE\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(resolver_mod, "_PROMPTS_DIR", prompts_dir)
    monkeypatch.setattr(
        resolver_mod,
        "_FILTER_BASE",
        prompts_dir / "filter_job_base.md",
    )
    monkeypatch.setattr(
        resolver_mod,
        "_LEGACY_FILTER_JOB",
        prompts_dir / "filter_job.md",
    )
    monkeypatch.setattr(
        resolver_mod,
        "_FILTER_EXAMPLE",
        prompts_dir / "filter_job.example.md",
    )
    monkeypatch.setattr(
        resolver_mod,
        "_USER_OVERRIDES",
        prompts_dir / "user" / "overrides.md",
    )
    # Let the settings route write to the same redirected overrides file.
    monkeypatch.setattr(
        settings_route,
        "_USER_OVERRIDES_PATH",
        prompts_dir / "user" / "overrides.md",
    )
    return prompts_dir


@pytest.fixture
def stub_classifier(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Swap ``classify_archetype`` for a sync stub returning a fixed slug."""
    calls: dict[str, Any] = {"count": 0, "text": None}

    async def _stub(resume_text: str, **_kw: Any) -> str | None:
        calls["count"] += 1
        calls["text"] = resume_text[:80]
        if "LLMS ENGINEER" in resume_text.upper():
            return "ai_engineer"
        return None

    monkeypatch.setattr(
        onboarding_route,
        "classify_archetype",
        _stub,
    )
    # Also patch the module-level symbol the classifier imports from —
    # used when the route calls the classifier via the shared function.
    monkeypatch.setattr(archetype_classifier, "classify_archetype", _stub)
    # Calls made for a user need that user's own key (no operator fallback).
    monkeypatch.setattr(
        "core.llm.backends.openrouter.load_user_settings",
        lambda *_a, **_kw: {"openrouter_api_key": "sk-user-test-unused"},
    )
    return calls


# ---------------------------------------------------------------------------
# /settings/onboarding round-trip
# ---------------------------------------------------------------------------


async def _client() -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.mark.asyncio
async def test_onboarding_defaults(
    redirect_settings: list[dict[str, Any]],
) -> None:
    """T-508: the response shape lost ``onboarded`` — only archetype remains."""
    async with await _client() as client:
        resp = await client.get("/settings/onboarding")
    assert resp.status_code == 200
    assert resp.json() == {"archetype": None}


@pytest.mark.asyncio
async def test_put_onboarding_persists(
    redirect_settings: list[dict[str, Any]],
) -> None:
    """PUT writes only the archetype; legacy ``onboarded`` payload is ignored."""
    async with await _client() as client:
        resp = await client.put(
            "/settings/onboarding",
            json={"archetype": "devops", "onboarded": True},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"archetype": "devops"}
    assert redirect_settings[-1]["archetype"] == "devops"

    # Re-read to confirm the stored row survives a fresh GET.
    async with await _client() as client:
        resp2 = await client.get("/settings/onboarding")
    assert resp2.json() == body


@pytest.mark.asyncio
async def test_put_onboarding_coerces_unknown_to_none(
    redirect_settings: list[dict[str, Any]],
) -> None:
    async with await _client() as client:
        resp = await client.put(
            "/settings/onboarding",
            json={"archetype": "finance_exec", "onboarded": True},
        )
    assert resp.status_code == 200
    # Unknown slug must collapse to None so the resolver stays on the
    # back-compat path.
    assert resp.json()["archetype"] is None


@pytest.mark.asyncio
async def test_put_onboarding_never_writes_onboarded_flag(
    redirect_settings: list[dict[str, Any]],
) -> None:
    """T-508 DNB: PUT /settings/onboarding does not write ``onboarded``."""
    async with await _client() as client:
        await client.put(
            "/settings/onboarding",
            json={"archetype": "backend", "onboarded": True},
        )
    # Inspect what the route hands to the store — the onboarded flag
    # must not appear in new writes.
    assert redirect_settings
    assert all("onboarded" not in saved for saved in redirect_settings)


@pytest.mark.asyncio
async def test_onboarding_finish_route_removed() -> None:
    """T-508: /onboarding/finish and /onboarding/reset are gone."""
    async with await _client() as client:
        resp = await client.post(
            "/onboarding/finish",
            json={"archetype": "backend"},
        )
    assert resp.status_code in (404, 405)
    async with await _client() as client:
        reset = await client.post("/onboarding/reset")
    assert reset.status_code in (404, 405)


# ---------------------------------------------------------------------------
# /settings/overrides round-trip
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_overrides_roundtrip(
    redirect_prompts: Path,
    redirect_settings: list[dict[str, Any]],
) -> None:
    async with await _client() as client:
        # Empty by default.
        resp0 = await client.get("/settings/overrides")
    assert resp0.status_code == 200
    assert resp0.text == ""

    async with await _client() as client:
        resp = await client.post(
            "/settings/overrides",
            json={"content": "Hard cap US roles to 0.1"},
        )
    assert resp.status_code == 200
    assert resp.json()["bytes"] > 0

    assert (redirect_prompts / "user" / "overrides.md").read_text() == (
        "Hard cap US roles to 0.1"
    )

    async with await _client() as client:
        resp2 = await client.get("/settings/overrides")
    assert resp2.text == "Hard cap US roles to 0.1"


@pytest.mark.asyncio
async def test_overrides_rejects_oversize(
    redirect_prompts: Path,
    redirect_settings: list[dict[str, Any]],
) -> None:
    huge = "x" * (13 * 1024)
    async with await _client() as client:
        resp = await client.post(
            "/settings/overrides",
            json={"content": huge},
        )
    assert resp.status_code == 400
    assert "too large" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# /settings/scoring_prompt (resolver through the HTTP layer)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_resolved_prompt_layers(
    redirect_prompts: Path,
    redirect_settings: list[dict[str, Any]],
) -> None:
    async with await _client() as client:
        await client.put(
            "/settings/onboarding",
            json={"archetype": "backend", "onboarded": True},
        )
        await client.post(
            "/settings/overrides",
            json={"content": "Boost Pydantic to 0.8"},
        )
        resp = await client.get("/settings/scoring_prompt")
    assert resp.status_code == 200
    body = resp.text
    assert "BASE PROMPT CONTENT" in body
    assert "## Archetype focus" in body
    assert "BACKEND ARCHETYPE" in body
    assert "## User overrides" in body
    assert "Boost Pydantic to 0.8" in body


# ---------------------------------------------------------------------------
# /onboarding/classify_archetype
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_classify_returns_slug(
    stub_classifier: dict[str, Any],
) -> None:
    async with await _client() as client:
        resp = await client.post(
            "/onboarding/classify_archetype",
            files={
                "files": (
                    "resume.txt",
                    b"Senior LLMS Engineer at Anthropic",
                    "text/plain",
                ),
            },
        )
    assert resp.status_code == 200
    assert resp.json()["archetype"] == "ai_engineer"


@pytest.mark.asyncio
async def test_classify_returns_null_on_unknown(
    stub_classifier: dict[str, Any],
) -> None:
    async with await _client() as client:
        resp = await client.post(
            "/onboarding/classify_archetype",
            files={
                "files": (
                    "resume.txt",
                    b"Nondescript generalist background",
                    "text/plain",
                ),
            },
        )
    assert resp.status_code == 200
    # Classifier returned None; endpoint must not 5xx.
    assert resp.json()["archetype"] is None
    assert "ai_engineer" in resp.json()["known_archetypes"]
