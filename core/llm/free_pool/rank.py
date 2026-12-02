"""Per-candidate qualification + latency-tiebreak ranker (MT-941).

Given a shortlist of free OR slugs, runs each probe N times (default
3), qualifies models that pass each probe with rate >= 0.9, and
returns the top-5 sorted by average latency ascending.

Probes run SEQUENTIALLY -- the OR free tier rate-limits aggressively
and a 15 × 9 fan-out would trip 429s before we finish one round. The
worst-case wallclock with 15 candidates × 3 probes × 3 trials × 30 s
is ~67 min, well below the 3 h scheduler cadence.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
from statistics import median

from core.llm.free_pool.probe import (
    ProbeResult,
    probe_archetype,
    probe_extractor,
    probe_scorer,
)

log = logging.getLogger(__name__)

# Qualification floor: success rate per probe must meet OR exceed this
# threshold. With 3 trials this means ALL 3 must pass; with 4 trials
# 3/4 would qualify, etc. The spec pins 3 trials so the boundary is
# integer-clean.
_QUALIFY_RATE: float = 0.9

# Top-N pool size returned to Agent Y's runtime. The spec pins 5 -- a
# tighter pool keeps the runtime cache cheap to read and the chain
# walk fast on misses.
_POOL_SIZE: int = 5


@dataclass(frozen=True, slots=True)
class _CandidateOutcome:
    """Per-probe outcome bundle for one candidate slug.

    Attributes:
        slug: OR model slug under test.
        extractor_results: 3 :class:`ProbeResult` from the extractor probe.
        scorer_results: 3 :class:`ProbeResult` from the scorer probe.
        archetype_results: 3 :class:`ProbeResult` from the archetype probe.
    """

    slug: str
    extractor_results: tuple[ProbeResult, ...]
    scorer_results: tuple[ProbeResult, ...]
    archetype_results: tuple[ProbeResult, ...]

    def success_rate(self, results: tuple[ProbeResult, ...]) -> float:
        """Return the fraction of ``results`` whose ``success`` is ``True``."""
        if not results:
            return 0.0
        return sum(1 for r in results if r.success) / len(results)

    def qualifies(self) -> bool:
        """Return ``True`` iff every probe meets :data:`_QUALIFY_RATE`."""
        return (
            self.success_rate(self.extractor_results) >= _QUALIFY_RATE
            and self.success_rate(self.scorer_results) >= _QUALIFY_RATE
            and self.success_rate(self.archetype_results) >= _QUALIFY_RATE
        )

    def avg_p50_latency_ms(self) -> float:
        """Return the mean of per-probe P50 latencies.

        ``median`` is used for per-probe P50; mean across the three
        probes. Computed from successful trials only when at least one
        succeeded -- a probe with all failures contributes the median
        of its observed (failed) latencies, which is conservative
        (failures usually time out at 30 s, biasing the score up).
        """
        per_probe_p50s = [
            self._p50_for(self.extractor_results),
            self._p50_for(self.scorer_results),
            self._p50_for(self.archetype_results),
        ]
        return sum(per_probe_p50s) / len(per_probe_p50s)

    @staticmethod
    def _p50_for(results: tuple[ProbeResult, ...]) -> float:
        """Return the median latency_ms across ``results``."""
        if not results:
            return 0.0
        return float(median(r.latency_ms for r in results))

    def discard_reason(self) -> str:
        """Return a short human-readable failure summary.

        Used in the discarded list emitted by :func:`rank_pool` so the
        operator can grep ``free_pool.swap`` for "extractor 0/3" and
        spot a sunset slug.
        """
        rates = [
            ("extractor", self.extractor_results),
            ("scorer", self.scorer_results),
            ("archetype", self.archetype_results),
        ]
        weakest = min(
            rates,
            key=lambda kv: self.success_rate(kv[1]),
        )
        passed = sum(1 for r in weakest[1] if r.success)
        return f"{weakest[0]} {passed}/{len(weakest[1])}"


@dataclass(frozen=True, slots=True)
class RankResult:
    """Output of :func:`rank_pool`.

    Attributes:
        slugs: Up to :data:`_POOL_SIZE` qualified slugs sorted by avg
            latency ascending. Empty when nobody qualified.
        qualified_count: Number of candidates that hit the qualification
            floor (may exceed ``len(slugs)`` if more than 5 qualified).
        candidates_seen: Length of the input shortlist (for telemetry).
        discarded: Per-disqualified-candidate ``{"slug": ..., "reason": ...}``
            dicts in input order. Empty when all candidates qualified.
    """

    slugs: list[str]
    qualified_count: int
    candidates_seen: int
    discarded: list[dict[str, str]]


# Probe-runner type alias for tests that swap in deterministic stubs.
_ProbeFn = Callable[[str], Awaitable[ProbeResult]]


async def _run_trials(
    probe_fn: _ProbeFn,
    model: str,
    trials: int,
) -> tuple[ProbeResult, ...]:
    """Run ``probe_fn(model)`` ``trials`` times sequentially.

    Sequential by design -- the OR free tier rate-limits aggressively
    and a fan-out across N candidates × 3 probes × 3 trials would
    burn 429s before finishing one round.
    """
    results: list[ProbeResult] = []
    for _ in range(trials):
        result = await probe_fn(model)
        results.append(result)
    return tuple(results)


async def _evaluate_candidate(
    slug: str,
    *,
    trials_per_probe: int,
    extractor_fn: _ProbeFn,
    scorer_fn: _ProbeFn,
    archetype_fn: _ProbeFn,
) -> _CandidateOutcome:
    """Run all three probes ``trials_per_probe`` times each on ``slug``."""
    extractor = await _run_trials(extractor_fn, slug, trials_per_probe)
    scorer = await _run_trials(scorer_fn, slug, trials_per_probe)
    archetype = await _run_trials(archetype_fn, slug, trials_per_probe)
    return _CandidateOutcome(
        slug=slug,
        extractor_results=extractor,
        scorer_results=scorer,
        archetype_results=archetype,
    )


async def rank_pool(
    shortlist: list[str],
    *,
    trials_per_probe: int = 3,
    _probe_extractor: _ProbeFn | None = None,
    _probe_scorer: _ProbeFn | None = None,
    _probe_archetype: _ProbeFn | None = None,
) -> RankResult:
    """Rank ``shortlist`` and return the top-5 qualified slugs.

    For each candidate, runs each probe ``trials_per_probe`` times.
    Qualifies on >= 0.9 success rate per probe; ranks qualified by
    mean-of-P50 latency ascending.

    Args:
        shortlist: Free OR slugs to evaluate. Order is preserved in
            ``RankResult.discarded``.
        trials_per_probe: How many times to run each probe per
            candidate. Default 3 per spec.
        _probe_extractor: Test seam; ``None`` resolves to the
            module-level ``probe_extractor`` at call time so
            ``monkeypatch.setattr(rank_mod, "probe_extractor", ...)``
            works as a test override.
        _probe_scorer: Test seam.
        _probe_archetype: Test seam.

    Returns:
        :class:`RankResult` with up to 5 slugs and per-disqualified
        candidate reasons.
    """
    if not shortlist:
        return RankResult(
            slugs=[],
            qualified_count=0,
            candidates_seen=0,
            discarded=[],
        )

    # Resolve probe callables AT CALL TIME so test monkeypatches on
    # the module-level names take effect. Default-argument bindings
    # would freeze at import time and ignore later patches.
    extractor_fn = _probe_extractor or probe_extractor
    scorer_fn = _probe_scorer or probe_scorer
    archetype_fn = _probe_archetype or probe_archetype

    qualified: list[_CandidateOutcome] = []
    discarded: list[dict[str, str]] = []
    for slug in shortlist:
        outcome = await _evaluate_candidate(
            slug,
            trials_per_probe=trials_per_probe,
            extractor_fn=extractor_fn,
            scorer_fn=scorer_fn,
            archetype_fn=archetype_fn,
        )
        if outcome.qualifies():
            qualified.append(outcome)
        else:
            reason = outcome.discard_reason()
            log.info(
                "free_pool.rank.discard slug=%s reason=%s",
                slug,
                reason,
            )
            discarded.append({"slug": slug, "reason": reason})

    # Sort qualified by mean-of-P50 latency ASC -- faster wins. Ties
    # are broken by stable input order so a re-run with the same
    # latencies returns the same pool.
    qualified.sort(key=lambda c: c.avg_p50_latency_ms())
    pool = [c.slug for c in qualified[:_POOL_SIZE]]
    log.info(
        "free_pool.rank candidates=%d qualified=%d pool=%d",
        len(shortlist),
        len(qualified),
        len(pool),
    )
    return RankResult(
        slugs=pool,
        qualified_count=len(qualified),
        candidates_seen=len(shortlist),
        discarded=discarded,
    )


__all__ = (
    "RankResult",
    "rank_pool",
)
