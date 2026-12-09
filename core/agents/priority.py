"""Priority function + BM25-lite relevance helpers for A-12 scheduler.

Implements the §3.2 weighted priority function and the §8 pure-Python
relevance helpers. Zero LLM. Zero I/O. Pure data → float transforms.

Conventions:

* The raw §3.2 score is higher for more urgent tasks; the heap in
  :mod:`core.agents.scheduler` stores ``-score`` so :mod:`heapq` pops
  the most urgent task first.
* ``task.metadata`` carries the per-task signals that drive the score.
  The coordinator (A-14) fills these keys from live DB state before
  seeding or recomputing the heap; the scheduler only reads them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import math
import re
from typing import TYPE_CHECKING, Any

from core.agents.tasks import Task, TaskKind

if TYPE_CHECKING:
    from core.agents.config import AgentScheduler


# §3.2 estimated_cost table (ticket A-12, blueprint §3.2).
#
# Variants for ``PROBE_CAREERS_PAGE`` and ``RESOLVE_SIGNAL_ENTITY`` are
# selected via ``task.metadata["variant"]`` — ``"b" | "c" | "d"`` for
# careers-page paths, ``"deterministic" | "llm"`` for resolution. Missing
# metadata falls back to the cheapest variant so the default push cost
# never penalises a freshly-minted task.
_COSTS_SIMPLE: dict[TaskKind, int] = {
    TaskKind.VERIFY_JOBPOSTING: 0,
    TaskKind.POLL_ATS: 1,
    TaskKind.CRAWL_SIGNAL_CHANNEL: 1,
    TaskKind.FIRE_QUERY: 5,
    TaskKind.EXPAND_VIA_BACKLINKS: 1,
    TaskKind.RECOVERY_PROBE: 5,
}

_PROBE_CAREERS_COSTS: dict[str, int] = {"b": 1, "c": 2, "d": 10}
_RESOLVE_SIGNAL_COSTS: dict[str, int] = {"deterministic": 0, "llm": 8}

# Default freshness half-life (days) when the task carries no override.
# Mirrors :data:`core.agents.freshness._HALF_LIFE_DAYS` but kept local so
# this module has zero dependency on the freshness surface.
_FRESHNESS_HALF_LIFE_DAYS: int = 30

# Staleness cap — a task that has never been probed (or was probed an
# eon ago) is clamped to this many days so one dormant row cannot
# monopolise the heap at seed time.
_STALENESS_CAP_DAYS: float = 30.0

# Token split regex — extracts ASCII word characters. Lowercased by the
# caller before the regex runs.
_TOKEN_RE: re.Pattern[str] = re.compile(r"[a-z0-9]+")


# --------------------------------------------------------------------------- #
# Cost table.
# --------------------------------------------------------------------------- #


def estimated_cost(kind: TaskKind, metadata: dict[str, Any] | None = None) -> int:
    """Return the §3.2 cost coefficient for ``kind``.

    ``PROBE_CAREERS_PAGE`` and ``RESOLVE_SIGNAL_ENTITY`` have variant-
    dependent costs encoded in ``metadata["variant"]``. Unknown variants
    fall back to the cheapest tier so the default cost of a newly
    pushed task never over-penalises it.
    """
    md = metadata or {}
    if kind is TaskKind.PROBE_CAREERS_PAGE:
        variant = str(md.get("variant", "b")).lower()
        return _PROBE_CAREERS_COSTS.get(variant, 1)
    if kind is TaskKind.RESOLVE_SIGNAL_ENTITY:
        variant = str(md.get("variant", "deterministic")).lower()
        return _RESOLVE_SIGNAL_COSTS.get(variant, 0)
    return _COSTS_SIMPLE.get(kind, 1)


# --------------------------------------------------------------------------- #
# BM25-lite / token helpers.
# --------------------------------------------------------------------------- #


def _tokenise(text: str | None) -> set[str]:
    """Return a lowercased set of alphanumeric tokens in ``text``."""
    if not text:
        return set()
    return set(_TOKEN_RE.findall(text.lower()))


def bm25_lite_query_overlap(
    query_text: str,
    profile_target_titles: list[str],
    profile_core_stack: list[str],
) -> float:
    """Return ``1.0`` on sufficient overlap, ``0.5`` otherwise.

    §8 BM25-lite gate. Ignores TF/IDF entirely — just counts how many
    tokens from ``profile_target_titles`` and ``profile_core_stack``
    appear in ``query_text``. Sufficient overlap is defined as:

    * at least one token shared with any ``profile_target_titles``
      entry, **or**
    * at least two tokens shared with the union of
      ``profile_core_stack`` entries.

    No overlap halves the priority weight — the scheduler uses this to
    demote ban-list queries like ``"PHP Developer"`` when the profile
    targets ``"AI Engineer"``.
    """
    q_tokens = _tokenise(query_text)
    if not q_tokens:
        return 0.5

    title_tokens: set[str] = set()
    for title in profile_target_titles or []:
        title_tokens |= _tokenise(title)
    title_hits = len(q_tokens & title_tokens)

    stack_tokens: set[str] = set()
    for stack in profile_core_stack or []:
        stack_tokens |= _tokenise(stack)
    stack_hits = len(q_tokens & stack_tokens)

    if title_hits >= 1 or stack_hits >= 2:
        return 1.0
    return 0.5


def company_relevance_bump(
    company: Any,
    profile: dict[str, Any] | None,
) -> float:
    """Return the hiring-probability ceiling bump (0.0 or 0.1).

    §8 — if any token of ``company.name_canonical`` or ``company.domain``
    intersects ``profile.target_sectors + profile.frontier_labs``, lift
    the hiring-probability ceiling by ``+0.1``.
    """
    if profile is None:
        return 0.0
    target: set[str] = set()
    for sector in profile.get("target_sectors") or []:
        target |= _tokenise(sector)
    for lab in profile.get("frontier_labs") or []:
        target |= _tokenise(lab)
    if not target:
        return 0.0

    name = getattr(company, "name_canonical", None) or ""
    domain = getattr(company, "domain", None) or ""
    name_tokens = _tokenise(name) | _tokenise(domain)
    if name_tokens & target:
        return 0.1
    return 0.0


def posting_cadence_boost(
    posting: Any,
    profile: dict[str, Any] | None,
) -> timedelta:
    """Return the cadence override for ``verify_jobposting``.

    §8 — when the posting's ``role_title`` intersects
    ``profile.target_titles`` tokens, shorten the verify cadence to
    daily. Otherwise return ``timedelta(0)`` (no override — caller
    keeps the default from :mod:`core.agents.freshness`).
    """
    if profile is None or posting is None:
        return timedelta(0)
    targets: set[str] = set()
    for title in profile.get("target_titles") or []:
        targets |= _tokenise(title)
    if not targets:
        return timedelta(0)
    role = getattr(posting, "role_title", None) or ""
    if _tokenise(role) & targets:
        return timedelta(days=1)
    return timedelta(0)


# --------------------------------------------------------------------------- #
# §3.2 priority function.
# --------------------------------------------------------------------------- #


def _freshness_weight(metadata: dict[str, Any]) -> float:
    """Exponential decay on ``first_seen_ts`` from task metadata.

    ``metadata['first_seen_ts']`` is an optional ``datetime``. Missing
    or non-datetime values fall back to ``metadata['baseline_freshness']``
    (used by :meth:`PriorityScheduler.seed_from_plan` to keep fresh seed
    tasks above the priority floor) or ``1.0`` when no baseline is set.
    Closed / 404 postings skip the heap altogether (scheduler never
    pushes them), so this helper does not special-case status.
    """
    ts = metadata.get("first_seen_ts")
    if not isinstance(ts, datetime):
        baseline = metadata.get("baseline_freshness")
        if baseline is not None:
            try:
                return max(0.0, min(1.0, float(baseline)))
            except (TypeError, ValueError):
                return 1.0
        return 1.0
    ref = ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    age_days = max(0.0, (datetime.now(tz=UTC) - ref).total_seconds() / 86400.0)
    return math.exp(-math.log(2) * age_days / _FRESHNESS_HALF_LIFE_DAYS)


def _signal_weight(metadata: dict[str, Any]) -> float:
    """Return the driving signal's strength (0-1). Default 0.5."""
    value = metadata.get("signal_strength", 0.5)
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.5


def _company_hiring_probability(metadata: dict[str, Any]) -> float:
    """Return the target company's hiring probability (0-1). Default 0.3."""
    value = metadata.get("hiring_probability", 0.3)
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.3


def _query_yield_decay(metadata: dict[str, Any]) -> float:
    """Return ``cost_decay`` from the query (0-1). Default 1.0 (fresh)."""
    value = metadata.get("cost_decay", 1.0)
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 1.0


def _staleness_weight(metadata: dict[str, Any]) -> float:
    """Return a 0-1 score: how long since the last probe, capped at 30d."""
    ts = metadata.get("last_probed_ts")
    if ts is None:
        return 1.0
    if not isinstance(ts, datetime):
        return 1.0
    ref = ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)
    age_days = max(0.0, (datetime.now(tz=UTC) - ref).total_seconds() / 86400.0)
    return min(1.0, age_days / _STALENESS_CAP_DAYS)


def _relevance_multiplier(metadata: dict[str, Any]) -> float:
    """Return BM25-lite multiplier from metadata (default 1.0)."""
    value = metadata.get("relevance_multiplier", 1.0)
    try:
        mult = float(value)
    except (TypeError, ValueError):
        return 1.0
    # Clamp into (0, 1] — §8 never multiplies above 1.
    return max(0.0, min(1.0, mult))


def compute_priority(task: Task, config: AgentScheduler) -> float:
    """Compute the §3.2 weighted score for ``task``.

    ``w_base`` acts as a per-task affinity: every task starts above the
    priority floor on pure scheduler-provenance, and the other weighted
    terms raise/lower it from there. Without a base term, a brand-new
    task with no freshness / signal / hiring / yield / staleness
    metadata (all positive terms collapse to zero) would sink below the
    floor as soon as the cost penalty hit — the pure scenario
    :func:`PriorityScheduler.seed_from_plan` produces for every seed
    ``FIRE_QUERY``, ``POLL_ATS``, and ``CRAWL_SIGNAL_CHANNEL`` task.

    Returns a finite float, guarded against NaN / inf so the heap
    comparison stays total.
    """
    md = task.metadata or {}
    cost = estimated_cost(task.kind, md)
    score = (
        getattr(config, "w_base", 0.0)
        + config.w_freshness * _freshness_weight(md)
        + config.w_signal_strength * _signal_weight(md)
        + config.w_hiring_prob * _company_hiring_probability(md)
        + config.w_yield_decay * _query_yield_decay(md)
        + config.w_staleness * _staleness_weight(md)
        - config.w_cost * float(cost)
    )
    score *= _relevance_multiplier(md)
    if not math.isfinite(score):
        return 0.0
    return float(score)


__all__ = (
    "bm25_lite_query_overlap",
    "company_relevance_bump",
    "compute_priority",
    "estimated_cost",
    "posting_cadence_boost",
)
