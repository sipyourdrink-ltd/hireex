"""Unit tests for :mod:`core.llm.free_pool.rank` (MT-941).

Coverage:

* ``rank_pool`` empty input -> empty result.
* All-fail mix -> qualified=0, slugs=[], discarded carries reasons.
* Mixed fail / pass -> only passing models in slugs.
* Tiebreaker: among qualified models, lower latency wins; ties keep
  stable input order.
* Threshold edge case: exactly 0.9 (3/3 trials) qualifies; 2/3 (~0.67)
  does not.
* Top-5 cap: a 7-qualified shortlist returns the 5 fastest.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Final

import pytest

from core.llm.free_pool.probe import ProbeResult
from core.llm.free_pool.rank import RankResult, rank_pool


# ---------------------------------------------------------------------
# Per-slug deterministic probe stubs.
# ---------------------------------------------------------------------
class _Plan:
    """Driver that emits a fixed sequence of ``ProbeResult`` outcomes.

    Each call to :meth:`__call__` consumes the next entry. The plan
    can be keyed per (probe-name, slug) so a slug that passes the
    extractor + scorer but fails the archetype is expressible.
    """

    def __init__(
        self,
        results: dict[tuple[str, str], list[ProbeResult]],
    ) -> None:
        self._results = results
        self._calls: dict[tuple[str, str], int] = {}

    def make_fn(self, probe_name: str):
        async def _fn(model: str) -> ProbeResult:
            key = (probe_name, model)
            idx = self._calls.get(key, 0)
            seq = self._results.get(key, [])
            if idx >= len(seq):
                # Out-of-budget tests pin trials_per_probe=3, but be
                # explicit when the plan under-provided.
                raise AssertionError(
                    f"plan exhausted for {probe_name=} {model=}",
                )
            self._calls[key] = idx + 1
            return seq[idx]

        return _fn


def _ok(latency_ms: int = 100) -> ProbeResult:
    return ProbeResult(success=True, latency_ms=latency_ms, error=None)


def _fail(error: str = "shape", latency_ms: int = 30000) -> ProbeResult:
    return ProbeResult(success=False, latency_ms=latency_ms, error=error)


def _seq(*results: ProbeResult) -> list[ProbeResult]:
    return list(results)


def _plan_all_pass(slug: str, latency_ms: int = 100) -> dict:
    """Plan that lets ``slug`` pass every probe with a fixed latency."""
    return {
        ("extractor", slug): _seq(*([_ok(latency_ms)] * 3)),
        ("scorer", slug): _seq(*([_ok(latency_ms)] * 3)),
        ("archetype", slug): _seq(*([_ok(latency_ms)] * 3)),
    }


def _plan_all_fail(slug: str) -> dict:
    """Plan where ``slug`` fails every probe."""
    return {
        ("extractor", slug): _seq(*([_fail()] * 3)),
        ("scorer", slug): _seq(*([_fail()] * 3)),
        ("archetype", slug): _seq(*([_fail()] * 3)),
    }


def _merge(*plans: dict) -> dict:
    out: dict = {}
    for p in plans:
        out.update(p)
    return out


# ---------------------------------------------------------------------
# Tests.
# ---------------------------------------------------------------------
@pytest.mark.asyncio
async def test_rank_empty_shortlist() -> None:
    """Empty input short-circuits to an empty :class:`RankResult`."""
    result = await rank_pool([])
    assert result == RankResult(
        slugs=[],
        qualified_count=0,
        candidates_seen=0,
        discarded=[],
    )


@pytest.mark.asyncio
async def test_rank_all_fail_returns_no_pool() -> None:
    """Nobody qualifies -> empty slugs + every input in ``discarded``."""
    plan = _Plan(_merge(_plan_all_fail("x:free"), _plan_all_fail("y:free")))
    result = await rank_pool(
        ["x:free", "y:free"],
        _probe_extractor=plan.make_fn("extractor"),
        _probe_scorer=plan.make_fn("scorer"),
        _probe_archetype=plan.make_fn("archetype"),
    )
    assert result.slugs == []
    assert result.qualified_count == 0
    assert result.candidates_seen == 2
    assert {d["slug"] for d in result.discarded} == {"x:free", "y:free"}
    # Each discard reason mentions the probe + a 0/3 ratio.
    assert all("0/3" in d["reason"] for d in result.discarded)


@pytest.mark.asyncio
async def test_rank_mixed_drops_failers() -> None:
    """Only models that pass every probe make it into ``slugs``."""
    pass_slug = "good:free"
    fail_slug = "bad:free"
    plan = _Plan(_merge(_plan_all_pass(pass_slug), _plan_all_fail(fail_slug)))
    result = await rank_pool(
        [pass_slug, fail_slug],
        _probe_extractor=plan.make_fn("extractor"),
        _probe_scorer=plan.make_fn("scorer"),
        _probe_archetype=plan.make_fn("archetype"),
    )
    assert result.slugs == [pass_slug]
    assert result.qualified_count == 1
    assert [d["slug"] for d in result.discarded] == [fail_slug]


@pytest.mark.asyncio
async def test_rank_latency_tiebreak_orders_qualified() -> None:
    """Among qualified, lower-latency wins."""
    plan = _Plan(
        _merge(
            _plan_all_pass("slow:free", latency_ms=500),
            _plan_all_pass("fast:free", latency_ms=100),
            _plan_all_pass("mid:free", latency_ms=300),
        ),
    )
    result = await rank_pool(
        ["slow:free", "fast:free", "mid:free"],
        _probe_extractor=plan.make_fn("extractor"),
        _probe_scorer=plan.make_fn("scorer"),
        _probe_archetype=plan.make_fn("archetype"),
    )
    assert result.slugs == ["fast:free", "mid:free", "slow:free"]
    assert result.qualified_count == 3
    assert result.discarded == []


@pytest.mark.asyncio
async def test_rank_threshold_at_2_of_3_disqualifies() -> None:
    """2/3 success rate (~0.67) is below 0.9 -> disqualified."""
    slug = "borderline:free"
    plan = _Plan(
        {
            ("extractor", slug): _seq(_ok(100), _ok(100), _ok(100)),
            ("scorer", slug): _seq(_ok(100), _ok(100), _fail()),
            ("archetype", slug): _seq(_ok(100), _ok(100), _ok(100)),
        },
    )
    result = await rank_pool(
        [slug],
        _probe_extractor=plan.make_fn("extractor"),
        _probe_scorer=plan.make_fn("scorer"),
        _probe_archetype=plan.make_fn("archetype"),
    )
    assert result.slugs == []
    assert result.qualified_count == 0
    assert result.discarded[0]["slug"] == slug
    assert "scorer" in result.discarded[0]["reason"]


@pytest.mark.asyncio
async def test_rank_threshold_at_3_of_3_qualifies() -> None:
    """Exactly 3/3 (1.0 success rate) clears the 0.9 floor."""
    plan = _Plan(_plan_all_pass("clean:free"))
    result = await rank_pool(
        ["clean:free"],
        _probe_extractor=plan.make_fn("extractor"),
        _probe_scorer=plan.make_fn("scorer"),
        _probe_archetype=plan.make_fn("archetype"),
    )
    assert result.slugs == ["clean:free"]
    assert result.qualified_count == 1


@pytest.mark.asyncio
async def test_rank_caps_pool_at_top_5() -> None:
    """Seven qualified candidates -> only the five fastest survive."""
    slugs = [f"m{i}:free" for i in range(7)]
    # Latencies 100, 200, 300, 400, 500, 600, 700 ms.
    plans = [
        _plan_all_pass(slug, latency_ms=(i + 1) * 100) for i, slug in enumerate(slugs)
    ]
    plan = _Plan(_merge(*plans))
    result = await rank_pool(
        slugs,
        _probe_extractor=plan.make_fn("extractor"),
        _probe_scorer=plan.make_fn("scorer"),
        _probe_archetype=plan.make_fn("archetype"),
    )
    assert result.qualified_count == 7
    assert len(result.slugs) == 5
    # Five fastest, in latency-ascending order.
    assert result.slugs == ["m0:free", "m1:free", "m2:free", "m3:free", "m4:free"]


@pytest.mark.asyncio
async def test_rank_stable_order_on_latency_tie() -> None:
    """Equal latencies preserve the input order via stable sort."""
    plan = _Plan(
        _merge(
            _plan_all_pass("a:free", latency_ms=100),
            _plan_all_pass("b:free", latency_ms=100),
            _plan_all_pass("c:free", latency_ms=100),
        ),
    )
    result = await rank_pool(
        ["a:free", "b:free", "c:free"],
        _probe_extractor=plan.make_fn("extractor"),
        _probe_scorer=plan.make_fn("scorer"),
        _probe_archetype=plan.make_fn("archetype"),
    )
    assert result.slugs == ["a:free", "b:free", "c:free"]


@pytest.mark.asyncio
async def test_rank_runs_probes_sequentially() -> None:
    """Each candidate uses 9 probe calls (3 trials × 3 probes), in order.

    The plan dict is keyed (probe_name, slug); we count how many times
    each (probe, slug) is invoked. Sequential execution with
    ``trials_per_probe=3`` MUST land at exactly 3 per (probe, slug).
    """
    plan = _Plan(_plan_all_pass("seq:free"))
    await rank_pool(
        ["seq:free"],
        _probe_extractor=plan.make_fn("extractor"),
        _probe_scorer=plan.make_fn("scorer"),
        _probe_archetype=plan.make_fn("archetype"),
    )
    assert plan._calls == {  # noqa: SLF001 -- internal counter is the contract here.
        ("extractor", "seq:free"): 3,
        ("scorer", "seq:free"): 3,
        ("archetype", "seq:free"): 3,
    }
