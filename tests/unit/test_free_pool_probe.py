"""Unit tests for :mod:`core.llm.free_pool.probe` (MT-941).

Each probe is exercised against ``respx``-mocked OpenRouter
``/chat/completions`` traffic. We cover:

* Clean JSON happy path -> ``ProbeResult.success is True``.
* Fenced JSON happy path -> salvage rescues, success.
* Wrong-shape JSON -> success False with ``error == "shape"``.
* HTTP 5xx -> success False with ``error == "http"``.
* Timeout -> success False with ``error == "timeout"``.

All probes share one infrastructure (master-key backend + 30 s
asyncio.timeout + ``salvage_json``), so the matrix above runs against
each probe to guarantee no probe-specific bypass slips through.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import respx

from core.cache import redis_helper
from core.llm.backends import openrouter as backend_mod
from core.llm.free_pool import probe as probe_mod
from core.llm.free_pool.probe import (
    ProbeResult,
    probe_archetype,
    probe_extractor,
    probe_scorer,
)


_OR_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
_TEST_MODEL = "openrouter/test-model:free"


class _FakeRedisCache:
    """Inert dict-backed stand-in for ``core.cache.redis_helper.cache``.

    The OR backend's ``_call`` (JSON path) consults the LLM response
    cache; ``_call_text`` does not. We still neutralise it to keep the
    probe path purely wire-driven for the tests.
    """

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get_llm_response(self, key: str) -> str | None:
        return self.store.get(key)

    async def set_llm_response(self, key: str, value: str) -> None:
        self.store[key] = value


@pytest.fixture(autouse=True)
def _neutralize_user_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bypass :func:`core.settings_store.load_user_settings` lookups."""
    monkeypatch.setattr(backend_mod, "load_user_settings", lambda *a, **k: {})


@pytest.fixture(autouse=True)
def _fake_cache(monkeypatch: pytest.MonkeyPatch) -> _FakeRedisCache:
    fake = _FakeRedisCache()
    monkeypatch.setattr(redis_helper, "cache", fake)
    return fake


@pytest.fixture(autouse=True)
def _or_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-master-key")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    yield


def _ok_body(content: str) -> dict[str, Any]:
    """Return a minimal OR response with ``content`` in choices[0]."""
    return {
        "id": "gen-test",
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
    }


# ---------------------------------------------------------------------
# probe_extractor
# ---------------------------------------------------------------------
_GOOD_EXTRACT_BODY = (
    '{"headline":"Senior Backend Engineer",'
    ' "skills":["python","postgres"],'
    ' "experience":[{"company":"X","role":"Y"}]}'
)
_FENCED_EXTRACT_BODY = (
    "Here is the JSON:\n```json\n"
    + _GOOD_EXTRACT_BODY
    + "\n```\nLet me know if you need more."
)
_WRONG_SHAPE_BODY = '{"foo":"bar","baz":[]}'


@pytest.mark.asyncio
@respx.mock
async def test_probe_extractor_clean_json_success() -> None:
    """Plain JSON body with all three required keys -> success."""
    route = respx.post(_OR_ENDPOINT).mock(
        return_value=httpx.Response(200, json=_ok_body(_GOOD_EXTRACT_BODY)),
    )

    result = await probe_extractor(_TEST_MODEL)

    assert isinstance(result, ProbeResult)
    assert result.success is True
    assert result.error is None
    assert result.latency_ms >= 0
    assert route.call_count >= 1


@pytest.mark.asyncio
@respx.mock
async def test_probe_extractor_fenced_json_success() -> None:
    """Markdown-fenced JSON: salvage_json strips the fence -> success."""
    respx.post(_OR_ENDPOINT).mock(
        return_value=httpx.Response(200, json=_ok_body(_FENCED_EXTRACT_BODY)),
    )

    result = await probe_extractor(_TEST_MODEL)

    assert result.success is True


@pytest.mark.asyncio
@respx.mock
async def test_probe_extractor_wrong_shape_failure() -> None:
    """JSON parses but missing headline/skills/experience -> shape failure."""
    respx.post(_OR_ENDPOINT).mock(
        return_value=httpx.Response(200, json=_ok_body(_WRONG_SHAPE_BODY)),
    )

    result = await probe_extractor(_TEST_MODEL)

    assert result.success is False
    assert result.error == "shape"


@pytest.mark.asyncio
@respx.mock
async def test_probe_extractor_5xx_failure() -> None:
    """HTTP 500 (after retries) -> http failure."""
    respx.post(_OR_ENDPOINT).mock(return_value=httpx.Response(500))

    result = await probe_extractor(_TEST_MODEL)

    assert result.success is False
    assert result.error == "http"


@pytest.mark.asyncio
async def test_probe_extractor_timeout_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A wall-clock hang past 30 s -> timeout failure.

    We patch the probe's timeout floor down to 0.1 s and force the
    backend's ``_call_text`` to sleep past it, so the test runs in a
    fraction of a second while still exercising the
    :func:`asyncio.timeout` path.
    """
    monkeypatch.setattr(probe_mod, "_PROBE_TIMEOUT_S", 0.1)

    async def _slow_call_text(
        backend: Any,
        prompt: str,
        model: str,
    ) -> tuple[str, str, int]:
        await asyncio.sleep(1.0)
        return "{}", model, 0

    monkeypatch.setattr(probe_mod, "_single_tier_call_text", _slow_call_text)

    result = await probe_extractor(_TEST_MODEL)

    assert result.success is False
    assert result.error == "timeout"


# ---------------------------------------------------------------------
# probe_scorer
# ---------------------------------------------------------------------
_GOOD_SCORE_BODY = (
    '{"match_score":72,"penalty_score":18,"risk_score":22,'
    '"friction_score":15,"role_fit":7.5,"stack_match":7.8,'
    '"ai_depth":4.0,"salary_potential":7.0,"growth":7.5,'
    '"reasoning":"good fit on python+postgres"}'
)
_OUT_OF_RANGE_SCORE_BODY = (
    '{"match_score":150,"penalty_score":18,"risk_score":22,'
    '"friction_score":15,"role_fit":7.5,"stack_match":7.8,'
    '"ai_depth":4.0,"salary_potential":7.0,"growth":7.5,'
    '"reasoning":"x"}'
)


@pytest.mark.asyncio
@respx.mock
async def test_probe_scorer_clean_json_success() -> None:
    """ScorePayload validates + score in [0, 100] -> success."""
    respx.post(_OR_ENDPOINT).mock(
        return_value=httpx.Response(200, json=_ok_body(_GOOD_SCORE_BODY)),
    )

    result = await probe_scorer(_TEST_MODEL)

    assert result.success is True


@pytest.mark.asyncio
@respx.mock
async def test_probe_scorer_out_of_range_failure() -> None:
    """match_score=150 fails the [0, 100] gate -> shape failure."""
    respx.post(_OR_ENDPOINT).mock(
        return_value=httpx.Response(200, json=_ok_body(_OUT_OF_RANGE_SCORE_BODY)),
    )

    result = await probe_scorer(_TEST_MODEL)

    assert result.success is False
    assert result.error == "shape"


@pytest.mark.asyncio
@respx.mock
async def test_probe_scorer_5xx_failure() -> None:
    respx.post(_OR_ENDPOINT).mock(return_value=httpx.Response(503))

    result = await probe_scorer(_TEST_MODEL)

    assert result.success is False
    assert result.error == "http"


# ---------------------------------------------------------------------
# probe_archetype
# ---------------------------------------------------------------------
@pytest.mark.asyncio
@respx.mock
async def test_probe_archetype_bare_slug_success() -> None:
    """Bare slug answer -> success."""
    respx.post(_OR_ENDPOINT).mock(
        return_value=httpx.Response(200, json=_ok_body("backend")),
    )

    result = await probe_archetype(_TEST_MODEL)

    assert result.success is True


@pytest.mark.asyncio
@respx.mock
async def test_probe_archetype_hedged_slug_success() -> None:
    """Prose-wrapped answer with the slug somewhere -> success."""
    respx.post(_OR_ENDPOINT).mock(
        return_value=httpx.Response(200, json=_ok_body("Looks like: ai_engineer.")),
    )

    result = await probe_archetype(_TEST_MODEL)

    assert result.success is True


@pytest.mark.asyncio
@respx.mock
async def test_probe_archetype_unknown_token_failure() -> None:
    """Hedging without ANY known slug -> shape failure."""
    respx.post(_OR_ENDPOINT).mock(
        return_value=httpx.Response(200, json=_ok_body("not sure here")),
    )

    result = await probe_archetype(_TEST_MODEL)

    assert result.success is False
    assert result.error == "shape"


@pytest.mark.asyncio
@respx.mock
async def test_probe_archetype_5xx_failure() -> None:
    respx.post(_OR_ENDPOINT).mock(return_value=httpx.Response(500))

    result = await probe_archetype(_TEST_MODEL)

    assert result.success is False
    assert result.error == "http"


# ---------------------------------------------------------------------
# Validator unit coverage (no wire IO).
# ---------------------------------------------------------------------
def test_validate_extractor_rejects_empty_dict() -> None:
    from core.llm.free_pool.probe import _validate_extractor

    assert _validate_extractor("{}") is False


def test_validate_extractor_rejects_missing_skills() -> None:
    from core.llm.free_pool.probe import _validate_extractor

    body = '{"headline":"x","skills":[],"experience":[1]}'
    assert _validate_extractor(body) is False


def test_validate_archetype_handles_punctuation() -> None:
    from core.llm.free_pool.probe import _validate_archetype

    assert _validate_archetype(" Backend. ") is True
    assert _validate_archetype("**frontend**") is True


def test_validate_scorer_rejects_negative_match() -> None:
    from core.llm.free_pool.probe import _validate_scorer

    body = (
        '{"match_score":-3,"penalty_score":1,"risk_score":1,'
        '"friction_score":1,"role_fit":1,"stack_match":1,'
        '"ai_depth":1,"salary_potential":1,"growth":1,"reasoning":"x"}'
    )
    assert _validate_scorer(body) is False
