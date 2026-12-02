"""MT-253 — prefilter cache wires Redis helpers in front of OpenRouter.

Asserts the content-keyed Redis cache short-circuits a second
``classify`` call on identical text, and that a cache miss falls
through to the LLM and persists the response under the same key.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from core.cache import redis_helper as cache_module
from core.filters.llm_prefilter import (
    LLMPrefilter,
    PreFilterResponse,
    _prefilter_fingerprint,
)


class _StubBackend:
    """Records every ``complete`` call so the test can assert call counts."""

    def __init__(self, response: PreFilterResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, type[Any]]] = []

    async def complete(self, *, prompt: str, response_model: type[Any]) -> Any:
        self.calls.append((prompt, response_model))
        # Return a fresh copy so callers cannot mutate the stub.
        return self.response.model_copy()

    async def aclose(self) -> None:
        return None


class _FakeCache:
    """Stand-in for ``core.cache.redis_helper.cache``.

    MT-595: tests now exercise ``single_flight``; the bookkeeping shape
    matches production (``prefilter:<fp>`` key, JSON-encoded payload).
    """

    def __init__(self) -> None:
        self.store: dict[str, dict[str, Any]] = {}

    async def single_flight(
        self,
        cache_key: str,
        ttl: int,
        compute_fn: Any,
        **_: Any,
    ) -> dict[str, Any]:
        if cache_key in self.store:
            return self.store[cache_key]
        value = await compute_fn()
        self.store[cache_key] = value
        return value


def _run(coro: Any) -> Any:
    return asyncio.get_event_loop().run_until_complete(coro)


@pytest.fixture
def fake_cache(monkeypatch: pytest.MonkeyPatch) -> _FakeCache:
    fake = _FakeCache()
    monkeypatch.setattr(cache_module, "cache", fake)
    # The prefilter module imports the cache instance by name at import
    # time; rebind the attribute on the prefilter module too.
    from core.filters import llm_prefilter as pf_mod

    monkeypatch.setattr(pf_mod, "_redis_cache", fake)
    return fake


def _make_prefilter(backend: _StubBackend) -> LLMPrefilter:
    """Build an ``LLMPrefilter`` with a stub backend; no settings load."""
    pf = LLMPrefilter.__new__(LLMPrefilter)
    pf._backend = backend
    pf._user_id = "test@example.com"
    pf._prompt_path = None
    pf._archetype_override = "default"
    pf._user_overrides_override = None
    pf._settings = None  # type: ignore[assignment]
    return pf


def test_classify_hits_cache_on_second_call(fake_cache: _FakeCache) -> None:
    """Two identical classify() calls yield ONE OpenRouter request.

    MT-512: cache key now folds ``user_id`` + archetype + overrides
    digest so the test recomputes the fingerprint with the same
    tokens.
    """
    response = PreFilterResponse(
        match_score=0.7,
        confidence=0.9,
        reasoning="ok",
        elapsed_s=0.1,
    )
    backend = _StubBackend(response)
    pf = _make_prefilter(backend)

    # Stub the prompt builder (the real one needs a Settings + prompt
    # template; the cache test doesn't care about prompt content).
    pf._build_prompt = lambda title, desc: f"{title}|{desc}"  # type: ignore[method-assign]

    title = "ML Engineer"
    description = "Lots of pytorch."
    _run(pf.classify(title, description))
    _run(pf.classify(title, description))

    assert len(backend.calls) == 1, "second call should hit cache"
    from core.scoring_prompts import overrides_hash

    expected_fp = _prefilter_fingerprint(
        title,
        description,
        user_id=pf._user_id,
        archetype=pf._archetype_override,
        overrides_digest=overrides_hash(pf._user_overrides_override),
    )
    assert f"prefilter:{expected_fp}" in fake_cache.store


def test_classify_persists_validated_payload(fake_cache: _FakeCache) -> None:
    """The cached payload round-trips through PreFilterResponse cleanly."""
    response = PreFilterResponse(
        match_score=0.5,
        confidence=0.8,
        reasoning="meh",
        elapsed_s=0.1,
    )
    backend = _StubBackend(response)
    pf = _make_prefilter(backend)
    pf._build_prompt = lambda t, d: f"{t}|{d}"  # type: ignore[method-assign]

    res = _run(pf.classify("Title", "Desc"))
    assert res.match_score == pytest.approx(0.5)

    from core.scoring_prompts import overrides_hash

    fp = _prefilter_fingerprint(
        "Title",
        "Desc",
        user_id=pf._user_id,
        archetype=pf._archetype_override,
        overrides_digest=overrides_hash(pf._user_overrides_override),
    )
    cached = fake_cache.store[f"prefilter:{fp}"]
    parsed = PreFilterResponse.model_validate(cached)
    assert parsed.match_score == pytest.approx(0.5)
    assert parsed.reasoning == "meh"


def test_fingerprint_is_whitespace_invariant() -> None:
    """Trailing whitespace on the JD must not bust the cache."""
    fp_a = _prefilter_fingerprint("Title  ", "Desc\n")
    fp_b = _prefilter_fingerprint("Title", "Desc")
    assert fp_a == fp_b


def test_fingerprint_caps_description_length() -> None:
    """Description hashing is capped at 2000 chars (cosmetic re-format
    of a long footer mustn't bust the cache)."""
    long_desc = "X" * 5000
    fp_a = _prefilter_fingerprint("T", long_desc)
    fp_b = _prefilter_fingerprint("T", long_desc + "\n--end of footer--")
    assert fp_a == fp_b


# ---------------------------------------------------------------------------
# MT-512 — per-tenant fingerprint folds user + archetype + overrides
# ---------------------------------------------------------------------------


def test_fingerprint_changes_per_user_id() -> None:
    """Two tenants with the SAME content must hash to DIFFERENT keys.

    Regression for MT-512: pre-fix the cache was content-only, so the
    first user's prefilter verdict overwrote every subsequent user's
    read on identical job text.
    """
    fp_a = _prefilter_fingerprint(
        "Title",
        "Desc",
        user_id="alice@example.com",
    )
    fp_b = _prefilter_fingerprint(
        "Title",
        "Desc",
        user_id="bob@example.com",
    )
    assert fp_a != fp_b, (
        "MT-512 regression: cache key ignored user_id, two tenants share a slot."
    )


def test_fingerprint_changes_per_archetype() -> None:
    """Same user + content but DIFFERENT archetype must yield different key.

    Two archetypes legitimately produce different prefilter verdicts
    for the same JD; the cache MUST respect that.
    """
    fp_eng = _prefilter_fingerprint(
        "Title",
        "Desc",
        user_id="alice@example.com",
        archetype="ml-engineer",
    )
    fp_pm = _prefilter_fingerprint(
        "Title",
        "Desc",
        user_id="alice@example.com",
        archetype="pm",
    )
    assert fp_eng != fp_pm


def test_fingerprint_changes_per_overrides_digest() -> None:
    """Editing per-user overrides invalidates the cache."""
    fp_v1 = _prefilter_fingerprint(
        "Title",
        "Desc",
        user_id="alice@example.com",
        archetype="ml-engineer",
        overrides_digest="aaaa",
    )
    fp_v2 = _prefilter_fingerprint(
        "Title",
        "Desc",
        user_id="alice@example.com",
        archetype="ml-engineer",
        overrides_digest="bbbb",
    )
    assert fp_v1 != fp_v2


def test_classify_does_not_share_cache_between_tenants(
    fake_cache: _FakeCache,
) -> None:
    """Two LLMPrefilters with different user_ids share the SAME job text
    but MUST produce two distinct cache rows.

    Regression for MT-512: with content-only keys, tenant B inherited
    tenant A's verdict on every classified job — silent cross-tenant
    contamination at the most expensive layer of the scoring path.
    """
    response_a = PreFilterResponse(
        match_score=0.9,
        confidence=0.95,
        reasoning="ml-engineer match",
        elapsed_s=0.1,
    )
    response_b = PreFilterResponse(
        match_score=0.1,
        confidence=0.95,
        reasoning="pm mismatch",
        elapsed_s=0.1,
    )
    backend_a = _StubBackend(response_a)
    backend_b = _StubBackend(response_b)

    pf_a = _make_prefilter(backend_a)
    pf_a._user_id = "alice@example.com"
    pf_a._archetype_override = "ml-engineer"
    pf_a._build_prompt = lambda t, d: f"A|{t}|{d}"  # type: ignore[method-assign]

    pf_b = _make_prefilter(backend_b)
    pf_b._user_id = "bob@example.com"
    pf_b._archetype_override = "pm"
    pf_b._build_prompt = lambda t, d: f"B|{t}|{d}"  # type: ignore[method-assign]

    title = "ML Engineer"
    desc = "Build models."
    res_a = _run(pf_a.classify(title, desc))
    res_b = _run(pf_b.classify(title, desc))

    assert res_a.match_score == pytest.approx(0.9)
    assert res_b.match_score == pytest.approx(0.1), (
        "MT-512 regression: tenant B inherited tenant A's cached "
        "verdict on identical job content."
    )
    # Both fingerprints landed in the cache — distinct rows.
    assert len(fake_cache.store) == 2
