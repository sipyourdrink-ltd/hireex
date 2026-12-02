"""Unit tests for :mod:`core.llm.free_pool.discover` (MT-941).

Coverage:

* Free-only filter: paid models are dropped, free models are kept.
* Limit honoured: only the first N matches survive.
* TTL cache: a second call within the window does NOT touch the wire.
* TTL cache: a forced reset DOES touch the wire again.
* 5xx surfaces as the underlying ``httpx.HTTPError`` so the worker can
  fall back gracefully.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from core.llm.free_pool.discover import (
    _is_free,
    _reset_cache_for_tests,
    fetch_free_top_weekly,
)


_OR_MODELS_URL = "https://openrouter.ai/api/v1/models"


def _model(slug: str, *, prompt: str = "0", completion: str = "0") -> dict:
    """Build a minimal model entry shaped like OR's catalog body."""
    return {
        "id": slug,
        "name": slug,
        "pricing": {
            "prompt": prompt,
            "completion": completion,
        },
    }


def _catalog(models: list[dict]) -> dict:
    return {"data": models}


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    """Drop the in-process TTL cache before AND after every test."""
    _reset_cache_for_tests()
    yield
    _reset_cache_for_tests()


# ---------------------------------------------------------------------
# _is_free unit-level
# ---------------------------------------------------------------------
def test_is_free_string_zeros() -> None:
    """OR returns prices as strings -- coercion must accept that."""
    assert _is_free({"pricing": {"prompt": "0", "completion": "0"}}) is True


def test_is_free_paid_completion() -> None:
    assert (
        _is_free({"pricing": {"prompt": "0", "completion": "0.000005"}}) is False
    )


def test_is_free_missing_pricing() -> None:
    assert _is_free({"id": "x"}) is False


def test_is_free_numeric_zero() -> None:
    """Future-proof: a numeric 0 should also count as free."""
    assert _is_free({"pricing": {"prompt": 0, "completion": 0}}) is True


# ---------------------------------------------------------------------
# fetch_free_top_weekly
# ---------------------------------------------------------------------
@pytest.mark.asyncio
@respx.mock
async def test_fetch_free_only_filter_drops_paid_models() -> None:
    """Paid models in the catalog are silently dropped."""
    catalog = _catalog(
        [
            _model("free/a:free"),
            _model("paid/b", prompt="0.000003", completion="0.000005"),
            _model("free/c:free"),
            _model("paid/d", prompt="0", completion="0.0001"),
        ],
    )
    route = respx.get(_OR_MODELS_URL).mock(
        return_value=httpx.Response(200, json=catalog),
    )

    slugs = await fetch_free_top_weekly(limit=15)

    assert slugs == ["free/a:free", "free/c:free"]
    assert route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_fetch_respects_limit() -> None:
    """``limit`` truncates the result list at the API-order boundary."""
    catalog = _catalog([_model(f"free/m{i}:free") for i in range(20)])
    respx.get(_OR_MODELS_URL).mock(return_value=httpx.Response(200, json=catalog))

    slugs = await fetch_free_top_weekly(limit=5)

    assert len(slugs) == 5
    assert slugs == [f"free/m{i}:free" for i in range(5)]


@pytest.mark.asyncio
async def test_fetch_zero_limit_short_circuits() -> None:
    """A misconfigured caller with limit<=0 never touches the wire."""
    # No respx.mock -> any wire call would error out.
    slugs = await fetch_free_top_weekly(limit=0)
    assert slugs == []


@pytest.mark.asyncio
@respx.mock
async def test_fetch_caches_within_ttl_window() -> None:
    """A second call in the same TTL window must NOT hit the wire."""
    catalog = _catalog([_model("free/a:free"), _model("free/b:free")])
    route = respx.get(_OR_MODELS_URL).mock(
        return_value=httpx.Response(200, json=catalog),
    )

    first = await fetch_free_top_weekly(limit=10)
    second = await fetch_free_top_weekly(limit=10)

    assert first == second == ["free/a:free", "free/b:free"]
    assert route.call_count == 1, "TTL cache should suppress the second wire call"


@pytest.mark.asyncio
@respx.mock
async def test_fetch_cache_reset_re_fetches() -> None:
    """After a manual reset, the next call hits the wire again."""
    catalog = _catalog([_model("free/a:free")])
    route = respx.get(_OR_MODELS_URL).mock(
        return_value=httpx.Response(200, json=catalog),
    )

    await fetch_free_top_weekly(limit=10)
    _reset_cache_for_tests()
    await fetch_free_top_weekly(limit=10)

    assert route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_fetch_5xx_raises_for_worker_to_handle() -> None:
    """5xx must bubble so :mod:`free_pool_worker` can WARN-log + skip."""
    respx.get(_OR_MODELS_URL).mock(return_value=httpx.Response(503))

    with pytest.raises(httpx.HTTPStatusError):
        await fetch_free_top_weekly(limit=15)


@pytest.mark.asyncio
@respx.mock
async def test_fetch_unexpected_body_shape_raises() -> None:
    """No ``data`` key -> RuntimeError (so worker falls back cleanly)."""
    respx.get(_OR_MODELS_URL).mock(
        return_value=httpx.Response(200, json={"models": []}),
    )

    with pytest.raises(RuntimeError):
        await fetch_free_top_weekly(limit=15)
