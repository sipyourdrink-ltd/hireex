"""Integration smoke tests for ``/settings/auto_profile`` + commit.

The LLM call is mocked — the focus is the endpoint's request-validation
path, text-extraction wiring, and the ``<profile_json>`` parser. Real
LLM traffic is covered by manual testing during dev.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from api.main import app
from api.routes import auto_profile as auto_profile_mod
from core.llm.backends.openrouter import OpenRouterBackend
from core.profile import io as profile_io

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "resumes"


@pytest.fixture
def redirect_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Redirect the candidate_profile.toml paths to a tmp file.

    MT-519: ``_user_profile_path`` is the single resolver every read
    and write site goes through; redirect it so the per-user file
    lands in ``tmp_path`` instead of the live ``users/{id}/`` slot.
    The legacy ``DEFAULT_PROFILE_PATH`` patches are kept for any
    sibling test that still touches the import (no production code
    reads the constant after MT-519, but harmless on the path).
    """
    target = tmp_path / "candidate_profile.toml"
    monkeypatch.setattr(
        auto_profile_mod,
        "_user_profile_path",
        lambda _uid: target,
    )
    monkeypatch.setattr(profile_io, "DEFAULT_PROFILE_PATH", target)
    monkeypatch.setattr(auto_profile_mod, "DEFAULT_PROFILE_PATH", target)
    monkeypatch.setattr(
        auto_profile_mod,
        "_BACKUP_PATH",
        tmp_path / "candidate_profile.bak.toml",
    )
    return target


# ---------------------------------------------------------------------------
# Canned LLM responses
# ---------------------------------------------------------------------------

_CANNED_PROFILE = {
    "candidateProfile": {
        "identity": "Senior Python Engineer, remote-EMEA",
        "summary": "Ships backend services end-to-end.",
        "total_years": 8,
        "target_roles": ["Staff Backend", "Platform Engineer"],
    },
    "core": {"tools": ["Python", "FastAPI", "Postgres"]},
    "secondary": {"tools": ["Go", "Kubernetes"]},
    "exploratory": {"tools": ["Deep ML research"]},
    "constraints": {
        "preferred_work_modes": ["remote"],
        "salary": {"floor": {"EUR": 110000}},
    },
}
_CANNED_WRAP = f"<profile_json>\n{json.dumps(_CANNED_PROFILE)}\n</profile_json>"


async def _canned_chain(
    self: object,
    *,
    prompt: str,
    max_tokens: int = 4000,
    temperature: float = 0.2,
    chain: object = None,
    validate: object = None,
    per_tier_timeout_s: object = None,
) -> tuple[str, str, int]:
    return _CANNED_WRAP, "canned/test-model:free", 1234


@pytest.fixture
def mock_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch the backend so no HTTP call fires."""
    # Avoid the real OpenRouterBackend constructor that requires an API key.
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-unused")
    # Calls made for a user need that user's own key (no operator fallback).
    monkeypatch.setattr(
        "core.llm.backends.openrouter.load_user_settings",
        lambda *_a, **_kw: {"openrouter_api_key": "sk-user-test-unused"},
    )

    async def _aclose(self: object) -> None:
        return None

    monkeypatch.setattr(
        OpenRouterBackend,
        "complete_text_chain",
        _canned_chain,
    )
    monkeypatch.setattr(OpenRouterBackend, "aclose", _aclose)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as c:
        yield c


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auto_profile_happy_path(
    mock_llm: None,
    client: httpx.AsyncClient,
) -> None:
    with (_FIXTURES / "sample.txt").open("rb") as fh:
        resp = await client.post(
            "/settings/auto_profile",
            files=[("files", ("resume.txt", fh.read(), "text/plain"))],
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["draft_profile"]["candidateProfile"]["total_years"] == 8
    assert body["draft_profile"]["core"]["tools"] == [
        "Python",
        "FastAPI",
        "Postgres",
    ]
    assert body["model_used"] == "canned/test-model:free"
    assert body["token_cost"] == 1234


@pytest.mark.asyncio
async def test_auto_profile_rejects_too_many_files(
    mock_llm: None,
    client: httpx.AsyncClient,
) -> None:
    payload = (_FIXTURES / "sample.txt").read_bytes()
    # MT-06 raised the file-count cap to 10. 11 trips the guard.
    files = [("files", (f"r{i}.txt", payload, "text/plain")) for i in range(11)]
    resp = await client.post("/settings/auto_profile", files=files)
    assert resp.status_code == 422
    # MT-531: detail is now a structured envelope.
    body = resp.json()
    assert body["detail"]["kind"] == "too_many_files"
    assert "too many" in body["detail"]["detail"].lower()


@pytest.mark.asyncio
async def test_auto_profile_rejects_oversize(
    mock_llm: None,
    client: httpx.AsyncClient,
) -> None:
    # MT-06 raised the per-file ceiling to 10 MiB and added a 10 MiB
    # *total* cap. 11 MiB in a single file trips the per-file guard.
    big = b"x" * (11 * 1024 * 1024)
    resp = await client.post(
        "/settings/auto_profile",
        files=[("files", ("big.txt", big, "text/plain"))],
    )
    assert resp.status_code == 413


@pytest.mark.asyncio
async def test_auto_profile_rejects_unsupported_extension(
    mock_llm: None,
    client: httpx.AsyncClient,
) -> None:
    # MT-06 added .rtf to the supported list; .zip remains unsupported
    # and is the canonical "unknown extension" rejection path.
    resp = await client.post(
        "/settings/auto_profile",
        files=[
            (
                "files",
                ("resume.zip", b"PK\x03\x04", "application/zip"),
            )
        ],
    )
    assert resp.status_code == 415


@pytest.mark.asyncio
async def test_auto_profile_surfaces_chain_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
    client: httpx.AsyncClient,
) -> None:
    """MT-939: every tier returning a no-block 200 surfaces as 502 +
    ``llm_tiers_exhausted``.

    Pre-MT-939 the route called ``complete_text_chain`` once and the
    parse failure on a single broken tier surfaced as 422 +
    ``llm_no_json``. Post-MT-939 the chain walks past prose-only
    responses; only when EVERY tier fails do we surface 502 with the
    "all tiers failed" copy. The dropzone branches the same way it did
    for the legacy 502 path (no paste-text fallback — the user retry-
    button shows the legacy "model hiccup" copy).
    """
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-unused")
    # Calls made for a user need that user's own key (no operator fallback).
    monkeypatch.setattr(
        "core.llm.backends.openrouter.load_user_settings",
        lambda *_a, **_kw: {"openrouter_api_key": "sk-user-test-unused"},
    )

    async def _bad_chain(
        self: object,
        *,
        prompt: str,
        max_tokens: int = 4000,
        temperature: float = 0.2,
        chain: object = None,
        validate: object = None,
        per_tier_timeout_s: object = None,
    ) -> tuple[str, str, int]:
        from core.llm.backends.openrouter import AllTiersExhausted

        raise AllTiersExhausted([
            (0, "bad/model:free", ValueError("no profile block")),
            (1, "bad/model2:free", ValueError("no profile block")),
        ])

    async def _aclose(self: object) -> None:
        return None

    monkeypatch.setattr(
        OpenRouterBackend,
        "complete_text_chain",
        _bad_chain,
    )
    monkeypatch.setattr(OpenRouterBackend, "aclose", _aclose)

    with (_FIXTURES / "sample.txt").open("rb") as fh:
        resp = await client.post(
            "/settings/auto_profile",
            files=[("files", ("resume.txt", fh.read(), "text/plain"))],
        )
    assert resp.status_code == 502, resp.text
    body = resp.json()
    assert body["detail"]["kind"] == "llm_tiers_exhausted"
    assert "all llm tiers failed" in body["detail"]["detail"].lower()


@pytest.mark.asyncio
async def test_auto_profile_rejects_invalid_schema_with_kind(
    monkeypatch: pytest.MonkeyPatch,
    client: httpx.AsyncClient,
) -> None:
    """MT-531: LLM that returns wrapped JSON failing the schema → ``llm_invalid_schema``.

    The dropzone must NOT mount the paste-text fallback for this kind —
    the user pasting the same résumé bytes won't change the model's
    output. Use the kind to drive a "model hiccup, retry" copy instead.
    """
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-unused")
    # Calls made for a user need that user's own key (no operator fallback).
    monkeypatch.setattr(
        "core.llm.backends.openrouter.load_user_settings",
        lambda *_a, **_kw: {"openrouter_api_key": "sk-user-test-unused"},
    )

    async def _bad_schema(
        self: object,
        *,
        prompt: str,
        max_tokens: int = 4000,
        temperature: float = 0.2,
        chain: object = None,
        validate: object = None,
        per_tier_timeout_s: object = None,
    ) -> tuple[str, str, int]:
        # Wrapped JSON shaped like CandidateProfile but with a wrong-type
        # field (``candidateProfile`` must be the section dict, not a
        # bare string) → pydantic ValidationError.
        return (
            '<profile_json>{"candidateProfile": "not-a-dict"}</profile_json>',
            "bad/schema:free",
            10,
        )

    async def _aclose(self: object) -> None:
        return None

    monkeypatch.setattr(OpenRouterBackend, "complete_text_chain", _bad_schema)
    monkeypatch.setattr(OpenRouterBackend, "aclose", _aclose)

    with (_FIXTURES / "sample.txt").open("rb") as fh:
        resp = await client.post(
            "/settings/auto_profile",
            files=[("files", ("resume.txt", fh.read(), "text/plain"))],
        )
    assert resp.status_code == 422
    body = resp.json()
    assert body["detail"]["kind"] == "llm_invalid_schema"


@pytest.fixture
def no_embedding(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Replace the post-commit embedding refresh (it loads model weights)."""
    refresh = AsyncMock(return_value=None)
    monkeypatch.setattr(auto_profile_mod, "recompute_user_embedding", refresh)
    return refresh


@pytest.fixture
def seeded_profile(redirect_profile: Path) -> Path:
    """Redirected path that already holds a prior profile TOML."""
    redirect_profile.write_text("# old profile\n", encoding="utf-8")
    return redirect_profile


@pytest.mark.asyncio
async def test_commit_profile_writes_file_and_backup(
    seeded_profile: Path,
    client: httpx.AsyncClient,
    no_embedding: AsyncMock,
) -> None:
    """commit writes TOML and preserves the prior file as .bak.toml."""
    resp = await client.post(
        "/settings/commit_profile",
        json={"profile": _CANNED_PROFILE},
    )
    assert resp.status_code == 200, resp.text
    # The commit refreshes the profile embedding once.
    no_embedding.assert_awaited_once()
    toml_text = await asyncio.to_thread(
        seeded_profile.read_text,
        encoding="utf-8",
    )
    # Round-trip: the committed file contains the identity string.
    assert "Senior Python Engineer" in toml_text
    # Backup was written with the previous contents.
    backup = seeded_profile.parent / "candidate_profile.bak.toml"
    backup_text = await asyncio.to_thread(backup.read_text, encoding="utf-8")
    assert backup_text == "# old profile\n"


@pytest.mark.asyncio
async def test_commit_profile_no_backup_when_missing(
    redirect_profile: Path,
    client: httpx.AsyncClient,
    no_embedding: AsyncMock,
) -> None:
    """First-time commit has no prior file — no backup is created."""
    resp = await client.post(
        "/settings/commit_profile",
        json={"profile": _CANNED_PROFILE},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["backup_path"] is None
    # The commit created the file.
    text = await asyncio.to_thread(
        redirect_profile.read_text,
        encoding="utf-8",
    )
    assert text.strip()


def test_extract_profile_block_accepts_tag() -> None:
    """Direct unit coverage of the tag extractor (MT-940: returns dict)."""
    payload = {"headline": "x", "skills": ["py"]}
    raw = f"prose before\n<profile_json>{json.dumps(payload)}</profile_json> more"
    assert auto_profile_mod._extract_profile_block(raw) == payload


def test_extract_profile_block_accepts_fence() -> None:
    """MT-940: ``salvage_json`` strips a markdown fence when no tag is present."""
    payload = {"headline": "x", "skills": ["py"]}
    raw = f"```json\n{json.dumps(payload)}\n```"
    assert auto_profile_mod._extract_profile_block(raw) == payload


def test_extract_profile_block_accepts_bare_json() -> None:
    """MT-940: bare profile-shaped JSON parses through ``salvage_json``."""
    payload = {"headline": "x", "skills": ["py"]}
    raw = f"  {json.dumps(payload)}  "
    assert auto_profile_mod._extract_profile_block(raw) == payload


def test_extract_profile_block_rejects_prose() -> None:
    """No JSON, no salvage — ``ValueError`` so the fallback chain advances."""
    with pytest.raises(ValueError, match="profile-shaped"):
        auto_profile_mod._extract_profile_block("no json here")
