"""Tests for :mod:`core.llm.json_salvage` (MT-940).

The salvage helper sits between the prompt-contract validator and the
model fallback chain — it must succeed on the high-frequency LLM
output shapes (markdown fences, trailing commas, prose-around-JSON,
truncated tails) and stay honest about un-parseable garbage so the
fallback chain still fires for genuine model failures.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import json
from pathlib import Path

import httpx
import pytest

from core.llm.json_salvage import salvage_json

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "resumes"


# ---------------------------------------------------------------------------
# Pure-function unit tests
# ---------------------------------------------------------------------------


def test_salvage_happy_path_dict() -> None:
    """Clean JSON object round-trips with no salvage."""
    assert salvage_json('{"a": 1, "b": "x"}') == {"a": 1, "b": "x"}


def test_salvage_happy_path_list() -> None:
    """Clean JSON array round-trips with no salvage."""
    assert salvage_json("[1, 2, 3]") == [1, 2, 3]


def test_salvage_strips_markdown_fence() -> None:
    """nvidia-nemotron-shaped output: a fence-wrapped JSON body."""
    raw = '```json\n{"headline": "x", "skills": ["py"]}\n```'
    assert salvage_json(raw) == {"headline": "x", "skills": ["py"]}


def test_salvage_strips_unlabeled_fence() -> None:
    """Plain triple-backtick fence (no ``json`` hint) still resolves."""
    raw = '```\n{"a": 1}\n```'
    assert salvage_json(raw) == {"a": 1}


def test_salvage_picks_largest_fence() -> None:
    """Multiple fences — the longest body wins (it's the JSON payload)."""
    raw = (
        "```js\nconsole.log('hi')\n```\n\n"
        '```json\n{"a": 1, "b": [1, 2, 3, 4, 5]}\n```'
    )
    assert salvage_json(raw) == {"a": 1, "b": [1, 2, 3, 4, 5]}


def test_salvage_repairs_trailing_comma() -> None:
    """``json_repair`` handles the canonical trailing-comma footgun."""
    raw = '{"a": 1, "b": 2,}'
    assert salvage_json(raw) == {"a": 1, "b": 2}


def test_salvage_handles_prose_around_json() -> None:
    """Free-tier chat prose around the JSON block — largest substring wins."""
    raw = (
        "Sure! Here is the structured profile you asked for:\n\n"
        '{"headline": "Senior Engineer", "skills": ["Python", "Go"]}\n\n'
        "Let me know if you need anything else."
    )
    out = salvage_json(raw)
    assert isinstance(out, dict)
    assert out.get("headline") == "Senior Engineer"


def test_salvage_recovers_truncated_tail() -> None:
    """Model hit ``max_tokens`` mid-array — repair returns a partial dict."""
    raw = '{"a": [1, 2, 3'
    out = salvage_json(raw)
    # ``json_repair`` closes the brace; we accept any non-None container.
    assert isinstance(out, (dict, list))


def test_salvage_returns_none_on_garbage() -> None:
    """Pure prose with no JSON-shaped content — ``None`` so the chain fires."""
    assert salvage_json("I can't help with that.") is None


def test_salvage_returns_none_on_empty() -> None:
    """Empty string short-circuits to ``None``."""
    assert salvage_json("") is None


def test_salvage_returns_none_on_whitespace() -> None:
    """Whitespace-only input short-circuits to ``None``."""
    assert salvage_json("   \n\t  ") is None


def test_salvage_returns_none_on_none() -> None:
    """``None`` input short-circuits — defensive guard for upstream contracts."""
    assert salvage_json(None) is None


def test_salvage_returns_none_on_non_str() -> None:
    """Non-string inputs are rejected — type contract guard."""
    assert salvage_json(123) is None  # type: ignore[arg-type]


def test_salvage_rejects_naked_scalar() -> None:
    """A bare scalar (number, string, bool) is not a useful payload."""
    assert salvage_json('"just a string"') is None
    assert salvage_json("42") is None
    assert salvage_json("true") is None


def test_salvage_handles_nested_braces_in_string() -> None:
    """Closing brace inside a string literal must not close the container."""
    raw = '{"note": "this } is fine", "ok": true}'
    assert salvage_json(raw) == {"note": "this } is fine", "ok": True}


def test_salvage_extracts_json_after_label() -> None:
    """Pattern: ``Result: {...}`` — largest balanced substring strips the label."""
    raw = 'Result: {"score": 0.95, "ok": true}'
    out = salvage_json(raw)
    assert isinstance(out, dict)
    assert out.get("score") == 0.95
    assert out.get("ok") is True


# ---------------------------------------------------------------------------
# Integration: auto-profile path uses salvage when nvidia-shaped body lands
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_llm_nvidia_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    r"""Patch the OpenRouter chain so the FIRST tier returns a fenced body.

    Matches the canonical MT-939 production miss: nvidia-nemotron emitted
    valid JSON but wrapped in ``\`\`\`json ... \`\`\``` instead of the
    ``<profile_json>`` tags the prompt asked for. Pre-MT-940 the
    extractor raised ``ValueError`` and the fallback chain burnt a
    second tier round-trip; with MT-940 the salvage layer recovers
    on tier 1.
    """
    from api.routes import auto_profile as auto_profile_mod
    from core.llm.backends.openrouter import OpenRouterBackend

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-unused")
    # Calls made for a user need that user's own key (no operator fallback).
    monkeypatch.setattr(
        "core.llm.backends.openrouter.load_user_settings",
        lambda *_a, **_kw: {"openrouter_api_key": "sk-user-test-unused"},
    )

    payload = {
        "candidateProfile": {
            "identity": "Senior Backend Engineer",
            "summary": "Ships backend services end-to-end.",
            "total_years": 8,
            "target_roles": ["Senior Backend"],
        },
        "core": {"tools": ["Python", "FastAPI"]},
        "secondary": {"tools": []},
        "exploratory": {"tools": []},
        "constraints": {"preferred_work_modes": ["remote"]},
    }
    fenced = f"```json\n{json.dumps(payload)}\n```"

    chain_calls: list[str] = []

    async def _chain(
        self: object,
        *,
        prompt: str,
        max_tokens: int = 4000,
        temperature: float = 0.2,
        chain: object = None,
        validate: object = None,
        per_tier_timeout_s: object = None,
        chain_timeout_s: object = None,
    ) -> tuple[str, str, int]:
        chain_calls.append("call")
        return fenced, "nvidia/nemotron:free", 1234

    async def _aclose(self: object) -> None:
        return None

    monkeypatch.setattr(OpenRouterBackend, "complete_text_chain", _chain)
    monkeypatch.setattr(OpenRouterBackend, "aclose", _aclose)
    # Pin a pointer so the test can assert the chain fired exactly once.
    monkeypatch.setattr(
        auto_profile_mod,
        "_chain_call_log",
        chain_calls,
        raising=False,
    )


@pytest.fixture
async def http_client() -> AsyncIterator[httpx.AsyncClient]:
    """ASGI transport client for the auto_profile route."""
    from api.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as c:
        yield c


@pytest.mark.asyncio
async def test_auto_profile_salvages_nvidia_fence_without_falling_through(
    mock_llm_nvidia_shape: None,
    http_client: httpx.AsyncClient,
) -> None:
    """MT-940 acceptance test: tier 1 fenced body parses on the first call.

    Pre-MT-940 a nvidia-nemotron body wrapped in markdown fences raised
    ``ValueError("did not contain a <profile_json> block")`` and the
    user got a 422 — the SPA's recovery copy advised the operator to
    re-run, burning a second OR call. With MT-940 the salvage step
    parses the fenced body in-place and the endpoint returns 200 from
    the FIRST tier.
    """
    with (_FIXTURES / "sample.txt").open("rb") as fh:
        resp = await http_client.post(
            "/settings/auto_profile",
            files=[("files", ("resume.txt", fh.read(), "text/plain"))],
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # The salvaged body validated against ``CandidateProfile`` —
    # round-trip identity field arrives intact.
    assert (
        body["draft_profile"]["candidateProfile"]["identity"]
        == "Senior Backend Engineer"
    )
    assert body["model_used"] == "nvidia/nemotron:free"


# ---------------------------------------------------------------------------
# Smoke: chain still fires when salvage cannot parse (don't break MT-939)
# ---------------------------------------------------------------------------


def test_salvage_returns_none_for_canned_chain_failure() -> None:
    """Genuine model failure → ``None`` so the caller raises ``ValueError``.

    This is the smoke contract that keeps the MT-939 fallback chain
    intact: when the salvage layer cannot recover anything from a
    response, it MUST yield ``None`` (not a synthetic default), so the
    auto-profile validator's ``raise ValueError`` still fires and the
    next tier in the chain gets a chance.
    """
    # Pure refusal; no JSON-shaped content anywhere.
    assert salvage_json("I cannot complete that request.") is None
    # Empty body (cache miss / model returned nothing).
    assert salvage_json("") is None


@pytest.mark.asyncio
async def test_auto_profile_falls_through_when_salvage_cannot_parse(
    monkeypatch: pytest.MonkeyPatch,
    http_client: httpx.AsyncClient,
) -> None:
    """Genuine model gibberish → 422 ``llm_no_json`` (MT-939 contract intact).

    The point of MT-940 is to RAISE the success rate of tier 1 — not
    to mask genuine failures. When salvage cannot find a profile-shaped
    body, the route still raises ``ValueError`` and the SPA still gets
    the 422 envelope it relies on for retry copy.
    """
    from core.llm.backends.openrouter import OpenRouterBackend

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
        chain_timeout_s: object = None,
    ) -> tuple[str, str, int]:
        # No JSON-shaped content; salvage_json returns None.
        return (
            "I can't help with that. Please rephrase the question.",
            "bad/model:free",
            42,
        )

    async def _aclose(self: object) -> None:
        return None

    monkeypatch.setattr(OpenRouterBackend, "complete_text_chain", _bad_chain)
    monkeypatch.setattr(OpenRouterBackend, "aclose", _aclose)

    with (_FIXTURES / "sample.txt").open("rb") as fh:
        resp = await http_client.post(
            "/settings/auto_profile",
            files=[("files", ("resume.txt", fh.read(), "text/plain"))],
        )
    assert resp.status_code == 422
    body = resp.json()
    assert body["detail"]["kind"] == "llm_no_json"


# ---------------------------------------------------------------------------
# Defensive: salvage rejects non-profile-shaped salvaged dicts
# ---------------------------------------------------------------------------


def test_extract_profile_block_rejects_non_profile_shaped_dict() -> None:
    """Salvage may yield a dict that is NOT a profile (e.g. error envelope).

    The ``_extract_profile_block`` helper checks the salvaged dict for
    profile-keyed shape; otherwise raise so the caller advances the
    chain instead of feeding pydantic a known-bad body and fielding the
    confusing ``llm_invalid_schema`` 422.
    """
    from api.routes import auto_profile as auto_profile_mod

    # Valid JSON, valid dict, but obviously not a profile.
    raw = '{"error": "rate_limited", "retry_after": 30}'
    with pytest.raises(ValueError, match="profile-shaped"):
        auto_profile_mod._extract_profile_block(raw)


