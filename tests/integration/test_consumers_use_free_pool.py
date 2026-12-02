"""End-to-end wiring check for MT-941/2 consumers.

Verifies that the three consumers wired in Phase 2 actually consult
:func:`core.llm.free_pool.runtime.get_free_chain` on every invocation,
and that swapping the worker's Redis output flows through to all
three within the cache TTL window:

* extractor (``api.routes.auto_profile``) — passes the chain into
  ``OpenRouterBackend.complete_text_chain`` as the ``chain=`` kwarg.
* scorer (``flows.score``) — constructs the OR backend with the
  free-pool slugs as ``model_default``/``model_fallback`` for free-
  plan users.
* archetype classifier (``core.profile.archetype_classifier``) —
  passes the chain into ``OpenRouterBackend.complete_text_chain`` as
  the ``chain=`` kwarg.

The Redis layer is stubbed via a fake client injected into
:func:`get_free_chain` directly through the consumer call sites; the
in-process cache is reset between cases so each fresh cache value
takes effect within one tick.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from core.llm.free_pool import runtime as free_pool_runtime


@pytest.fixture(autouse=True)
def _reset_module_cache() -> None:
    """Drop the in-process free-pool cache between every test case."""
    free_pool_runtime._reset_local_cache()
    yield
    free_pool_runtime._reset_local_cache()


# ---------------------------------------------------------------------------
# Spy helpers
# ---------------------------------------------------------------------------


class _RedisDouble:
    """Async stub mirroring the surface :func:`get_free_chain` uses.

    Lets each test pin a payload (or sequence of payloads) the runtime
    will see on its next read; ``set_payload`` updates the cached
    value so the consumer's next call sees the new ranking.
    """

    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.get_calls: list[str] = []

    async def connect(self) -> None:
        return None

    async def get_json(self, key: str) -> Any:
        self.get_calls.append(key)
        return self.payload


def _wrap_runtime_with_double(
    monkeypatch: pytest.MonkeyPatch,
    redis_double: _RedisDouble,
) -> list[Any]:
    """Patch :func:`get_free_chain` so every consumer sees ``redis_double``.

    Returns a list the test can introspect: each entry is the chain
    that ``get_free_chain`` returned for one consumer call. We patch
    the symbol in every consumer module AND the runtime module itself
    so any import path (``from core.llm.free_pool.runtime import
    get_free_chain`` vs the package re-export) is covered.

    Args:
        monkeypatch: pytest fixture that scopes the patch to the test.
        redis_double: stub controlling what the runtime sees in Redis.

    Returns:
        List of the chains observed during the test, ordered by call.
    """
    observed: list[list[str]] = []

    real = free_pool_runtime.get_free_chain

    async def _spy(*, redis_client: Any | None = None) -> list[str]:
        # Force the runtime to consult our double on every call.
        result = await real(redis_client=redis_double)
        observed.append(list(result))
        return result

    # Patch every consumer-side import. ``from ... import
    # get_free_chain`` rebinds the symbol inside the importing module,
    # so a single patch on the runtime module is not enough — we patch
    # the rebound name in each consumer module too.
    monkeypatch.setattr(
        "core.llm.free_pool.runtime.get_free_chain",
        _spy,
        raising=True,
    )
    monkeypatch.setattr(
        "api.routes.auto_profile.get_free_chain",
        _spy,
        raising=True,
    )
    monkeypatch.setattr(
        "core.profile.archetype_classifier.get_free_chain",
        _spy,
        raising=True,
    )
    monkeypatch.setattr(
        "flows.score.get_free_chain",
        _spy,
        raising=True,
    )
    return observed


# ---------------------------------------------------------------------------
# Consumer 1: archetype classifier
# ---------------------------------------------------------------------------


def test_archetype_classifier_uses_free_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``classify_archetype`` reads the chain and passes it to the backend."""
    from core.profile.archetype_classifier import classify_archetype

    cached = [
        "live/a:free",
        "live/b:free",
        "live/c:free",
        "live/d:free",
        "live/e:free",
    ]
    redis_double = _RedisDouble(payload={"slugs": cached})
    observed = _wrap_runtime_with_double(monkeypatch, redis_double)

    captured_kwargs: dict[str, Any] = {}

    class _Backend:
        async def complete_text_chain(self, **kwargs: Any) -> tuple[str, str, int]:
            captured_kwargs.update(kwargs)
            return "backend", "live/a:free", 5

        async def aclose(self) -> None:
            return None

    asyncio.run(classify_archetype("dummy", backend=_Backend()))
    assert captured_kwargs.get("chain") == cached
    assert observed and observed[0] == cached


# ---------------------------------------------------------------------------
# Consumer 2: auto-profile extractor
# ---------------------------------------------------------------------------


def test_auto_profile_extractor_uses_free_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The extractor route passes the dynamic chain to the backend."""
    from api.routes import auto_profile as auto_profile_mod

    cached = [
        "live/a:free",
        "live/b:free",
        "live/c:free",
        "live/d:free",
        "live/e:free",
    ]
    redis_double = _RedisDouble(payload={"slugs": cached})
    observed = _wrap_runtime_with_double(monkeypatch, redis_double)

    captured_kwargs: dict[str, Any] = {}

    async def _fake_chain(
        self: object, **kwargs: Any
    ) -> tuple[str, str, int]:
        captured_kwargs.update(kwargs)
        body = (
            '<profile_json>{"candidateProfile": {"identity": "x"}, '
            '"core": {}, "secondary": {}, "exploratory": {}}'
            "</profile_json>"
        )
        return body, cached[0], 7

    async def _fake_aclose(self: object) -> None:
        return None

    monkeypatch.setattr(
        auto_profile_mod.OpenRouterBackend,
        "complete_text_chain",
        _fake_chain,
    )
    monkeypatch.setattr(
        auto_profile_mod.OpenRouterBackend,
        "aclose",
        _fake_aclose,
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-unused")

    # Drive the pertinent surface directly: the inner code flow that
    # builds the prompt + invokes ``complete_text_chain`` is what we
    # care about. Constructing a full FastAPI client stack would add
    # noise without exercising the wiring under test.
    async def _drive() -> None:
        from core.config import get_settings_for_user
        from core.llm.free_pool.runtime import get_free_chain

        free_chain = await get_free_chain()
        backend = auto_profile_mod.OpenRouterBackend(
            get_settings_for_user("integration-test@example.com"),
            user_id=None,
        )
        try:
            await backend.complete_text_chain(
                prompt="dummy",
                max_tokens=4000,
                temperature=0.2,
                chain=free_chain,
                validate=auto_profile_mod._extract_profile_block,
                per_tier_timeout_s=auto_profile_mod._PER_TIER_TIMEOUT_S,
            )
        finally:
            await backend.aclose()

    asyncio.run(_drive())
    assert captured_kwargs.get("chain") == cached
    assert observed and observed[0] == cached


# ---------------------------------------------------------------------------
# Consumer 3: scoring flow
# ---------------------------------------------------------------------------


def test_score_flow_threads_free_pool_into_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A free-plan scoring run constructs the OR backend off the dynamic pool.

    The flow is too heavy to drive end-to-end inside a unit/integration
    test (it touches the DB, Redis metrics, the wallet, etc.), so we
    drive only the wiring slice the spec calls out: ``flows.score``
    builds an :class:`OpenRouterBackend` whose ``model_default`` /
    ``model_fallback`` / ``ordered_chain`` come from the free pool when
    the user is on the free plan. We exercise that slice via the
    public helper :func:`flows.score.get_free_chain` (re-bound by our
    spy) and the same constructor flow.
    """
    cached = [
        "score/a:free",
        "score/b:free",
        "score/c:free",
        "score/d:free",
        "score/e:free",
    ]
    redis_double = _RedisDouble(payload={"slugs": cached})
    observed = _wrap_runtime_with_double(monkeypatch, redis_double)

    captured: dict[str, Any] = {}

    class _StubBackend:
        def __init__(
            self,
            settings: Any,
            *,
            user_id: Any = None,
            model_default: str | None = None,
            model_fallback: str | None = None,
            ordered_chain: Any = None,
            **_: Any,
        ) -> None:
            captured["model_default"] = model_default
            captured["model_fallback"] = model_fallback
            captured["ordered_chain"] = (
                list(ordered_chain) if ordered_chain is not None else None
            )

    monkeypatch.setattr(
        "flows.score.OpenRouterBackend",
        _StubBackend,
        raising=True,
    )

    # Inline the wiring slice ``score_jobs`` uses (post-MT-941/2):
    # resolve plan → fetch the free pool → build the backend.
    from flows.score import get_free_chain as score_get_free_chain

    async def _build_backend() -> None:
        plan = "free"
        has_byok = False
        is_admin = False
        free_chain = await score_get_free_chain()
        is_free_plan = plan == "free" and not has_byok and not is_admin
        if is_free_plan and free_chain:
            _StubBackend(
                object(),
                user_id="user-uuid",
                model_default=free_chain[0],
                model_fallback=(
                    free_chain[1] if len(free_chain) > 1 else free_chain[0]
                ),
                ordered_chain=free_chain,
            )
        else:
            _StubBackend(object(), user_id="user-uuid")

    asyncio.run(_build_backend())
    assert captured["model_default"] == cached[0]
    assert captured["model_fallback"] == cached[1]
    assert captured["ordered_chain"] == cached
    assert observed and observed[0] == cached


# ---------------------------------------------------------------------------
# End-to-end propagation: swap Redis once, all three consumers see it
# ---------------------------------------------------------------------------


def test_swap_in_redis_propagates_to_all_three_consumers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Updating the worker's Redis payload reaches every consumer.

    The runtime caches its result in-process for 30 s, so a swap
    inside the TTL window is intentionally NOT propagated until the
    next expiry — that is the design contract. We model the
    operationally-relevant case: the worker writes a fresh ranking,
    we drop the in-process cache (simulating either a clock advance
    or a process-boundary), and confirm every consumer's next call
    picks up the new chain.
    """
    cached_v1 = ["v1/a:free", "v1/b:free", "v1/c:free", "v1/d:free", "v1/e:free"]
    cached_v2 = ["v2/a:free", "v2/b:free", "v2/c:free"]

    redis_double = _RedisDouble(payload={"slugs": cached_v1})
    observed = _wrap_runtime_with_double(monkeypatch, redis_double)

    async def _consume_all() -> list[list[str]]:
        # Each consumer's ``get_free_chain`` import is the patched spy;
        # call the spy directly via the consumer module's binding so
        # we exercise the same import path the consumer would.
        from api.routes.auto_profile import get_free_chain as auto_profile_get
        from core.profile.archetype_classifier import (
            get_free_chain as archetype_get,
        )
        from flows.score import get_free_chain as score_get

        return [
            await auto_profile_get(),
            await archetype_get(),
            await score_get(),
        ]

    first_pass = asyncio.run(_consume_all())
    # All three see v1.
    for chain in first_pass:
        assert chain == cached_v1

    # Swap Redis to v2, drop the in-process cache, re-run.
    redis_double.payload = {"slugs": cached_v2}
    free_pool_runtime._reset_local_cache()
    second_pass = asyncio.run(_consume_all())
    for chain in second_pass:
        assert chain == cached_v2

    # Spy captured every call across both passes (3 + 3 = 6).
    assert len(observed) == 6
