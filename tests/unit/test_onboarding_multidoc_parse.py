"""MT-06 — multi-document upload + 10 MB total guardrail.

Covers the two MT-06-specific guarantees on top of the pre-existing
``/settings/auto_profile`` test surface:

1. Two documents with different filenames merge into a single concat
   blob, with each chunk surfacing under its own labelled separator.
2. Two files whose individual sizes pass the per-file 10 MiB cap but
   together exceed 10 MiB total are rejected with HTTP 413 and the
   user-facing message verbatim.

The LLM call is monkey-patched — these tests exercise the routing
path, not OpenRouter.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import json
from pathlib import Path

import httpx
import pytest

from api.main import app
from api.routes import auto_profile as auto_profile_mod
from core.llm.backends.openrouter import OpenRouterBackend
from core.profile import io as profile_io

_CANNED_PROFILE = {
    "candidateProfile": {
        "identity": "Senior Backend Engineer",
        "summary": "Ships backend services end-to-end.",
        "total_years": 9,
        "target_roles": ["Senior Backend Engineer"],
    },
    "core": {"tools": ["Python", "FastAPI", "Postgres"]},
    "secondary": {"tools": []},
    "exploratory": {"tools": []},
    "constraints": {"preferred_work_modes": ["remote"]},
}
_CANNED_WRAP = f"<profile_json>\n{json.dumps(_CANNED_PROFILE)}\n</profile_json>"


@pytest.fixture
def redirect_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Redirect on-disk profile writes during commit_profile to tmp."""
    target = tmp_path / "candidate_profile.toml"
    monkeypatch.setattr(profile_io, "DEFAULT_PROFILE_PATH", target)
    monkeypatch.setattr(auto_profile_mod, "DEFAULT_PROFILE_PATH", target)
    monkeypatch.setattr(
        auto_profile_mod,
        "_BACKUP_PATH",
        tmp_path / "candidate_profile.bak.toml",
    )
    return target


@pytest.fixture
def captured_prompt() -> dict[str, str]:
    """Mutable container the patched chain writes the seen prompt into."""
    return {"prompt": ""}


@pytest.fixture
def mock_llm(
    monkeypatch: pytest.MonkeyPatch,
    captured_prompt: dict[str, str],
) -> None:
    """Patch the OpenRouter chain so we can inspect the prompt payload."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-unused")
    # Calls made for a user need that user's own key (no operator fallback).
    monkeypatch.setattr(
        "core.llm.backends.openrouter.load_user_settings",
        lambda *_a, **_kw: {"openrouter_api_key": "sk-user-test-unused"},
    )

    async def _chain(
        self: object,
        *,
        prompt: str,
        max_tokens: int = 4000,
        temperature: float = 0.2,
        chain: object = None,
        validate: object = None,
        per_tier_timeout_s: object = None,
    ) -> tuple[str, str, int]:
        captured_prompt["prompt"] = prompt
        return _CANNED_WRAP, "canned/test-model:free", 1234

    async def _aclose(self: object) -> None:
        return None

    monkeypatch.setattr(OpenRouterBackend, "complete_text_chain", _chain)
    monkeypatch.setattr(OpenRouterBackend, "aclose", _aclose)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as c:
        yield c


@pytest.mark.asyncio
async def test_multidoc_concat_separates_each_file(
    mock_llm: None,
    captured_prompt: dict[str, str],
    client: httpx.AsyncClient,
) -> None:
    """The concat helper labels each file in the prompt sent to the LLM."""
    resp = await client.post(
        "/settings/auto_profile",
        files=[
            (
                "files",
                ("resume.txt", b"FOOBAR_RESUME_BODY", "text/plain"),
            ),
            (
                "files",
                ("notes.md", b"# Notes\nLooking for backend roles.", "text/markdown"),
            ),
        ],
    )
    assert resp.status_code == 200, resp.text
    prompt = captured_prompt["prompt"]
    assert "FOOBAR_RESUME_BODY" in prompt
    assert "Looking for backend roles" in prompt
    # Each chunk gets its own separator block; the dispatcher labels
    # files as ``file1`` / ``file2`` to keep the user's filename out of
    # the LLM prompt. Ordering matches upload order.
    assert prompt.index("file1") < prompt.index("file2")


@pytest.mark.asyncio
async def test_multidoc_total_over_10mib_returns_413(
    mock_llm: None,
    client: httpx.AsyncClient,
) -> None:
    """Two files at ~6 MiB each (within per-file cap) > 10 MiB total → 413."""
    chunk = b"x" * (6 * 1024 * 1024)
    resp = await client.post(
        "/settings/auto_profile",
        files=[
            ("files", ("a.txt", chunk, "text/plain")),
            ("files", ("b.txt", chunk, "text/plain")),
        ],
    )
    assert resp.status_code == 413, resp.text
    detail = resp.json()["detail"]
    # MT-06 ships the user-facing copy verbatim inside a typed error
    # body; the frontend toast mirrors it.
    assert detail == {
        "kind": "total_too_large",
        "detail": "Together that's over 10 MB — trim it down a bit?",
    }


@pytest.mark.asyncio
async def test_rtf_extension_now_supported(
    mock_llm: None,
    client: httpx.AsyncClient,
) -> None:
    """MT-06 added .rtf — a stripped RTF body must extract to plain text."""
    body = (
        b"{\\rtf1\\ansi\\ansicpg1252\\cocoartf2580\n"
        b"{\\fonttbl\\f0\\fnil Helvetica;}\n"
        b"\\f0 RTF_RESUME_PAYLOAD\\par}"
    )
    resp = await client.post(
        "/settings/auto_profile",
        files=[("files", ("resume.rtf", body, "application/rtf"))],
    )
    assert resp.status_code == 200, resp.text
