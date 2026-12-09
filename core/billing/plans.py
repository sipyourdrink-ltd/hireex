"""Plan slugs, the ``DEFAULT_PLANS`` table, and ordering helpers (MT-08, MT-40).

Single source of truth for HireEx tier definitions. Plan slugs are
``free`` / ``plus`` / ``pro`` (per amendment 2026-04-25-b — the older
``standard`` / ``premium`` slugs from earlier drafts map to ``plus`` /
``pro``). ``DEFAULT_PLANS`` carries the cap / quota values per tier.
Plan prices default to ``0``: a self-hosted deployment sets its own
prices through the admin pricing tab (``pricing_config`` rows), and
nothing is charged unless a billing provider is configured
(``HIREEX_BILLING__PROVIDER``).

Numbers are wired through to :mod:`core.billing.features` (cap rows)
and :mod:`api.deps.plans` (``require_plan``); see also
``web/src/lib/plan.ts`` (`usePlan` hook on the client).

MT-40 adds two async accessors:

* :func:`get_plan` — returns the effective ``PlanEntry`` for one slug,
  merging any ``pricing_config`` DB row on top of ``DEFAULT_PLANS``.
  Falls back to ``DEFAULT_PLANS`` if the DB is unreachable or the table
  is empty. Process-local TTL cache (60 s) avoids per-request queries.
* :func:`get_all_plans` — returns the effective plan dict for every slug.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
import logging
import time
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


class Plan(StrEnum):
    """Plan slug enum — wire-equal to the strings stored in ``users.plan``."""

    FREE = "free"
    PLUS = "plus"
    PRO = "pro"


# Strict tier ordering: index in this tuple is the rank used by ``at_least``.
PLAN_ORDER: Final[tuple[Plan, ...]] = (Plan.FREE, Plan.PLUS, Plan.PRO)


def at_least(actual: Plan | str, required: Plan | str) -> bool:
    """Return ``True`` when ``actual`` is at or above ``required``.

    Accepts either ``Plan`` or the raw slug string so callers reading
    ``users.plan`` (a plain ``str``) don't have to coerce.

    Args:
        actual:   The user's current plan slug.
        required: The minimum required plan slug for the gated feature.

    Returns:
        ``True`` iff ``actual`` is the same tier as ``required`` or a
        higher one.
    """
    a = Plan(actual) if not isinstance(actual, Plan) else actual
    r = Plan(required) if not isinstance(required, Plan) else required
    return PLAN_ORDER.index(a) >= PLAN_ORDER.index(r)


# ``advanced_edit`` is one of: ``False`` (view-only), ``"partial"``
# (queries + sources only — Plus tier), or ``True`` (full edit, Pro).
AdvancedEdit = bool | Literal["partial"]


@dataclass(frozen=True, slots=True)
class PlanEntry:
    """One row of the ``DEFAULT_PLANS`` table.

    Price and per-day cap fields. ``price_cents`` is operator-set and
    defaults to ``0`` on every tier.
    """

    price_cents: int
    queries_max: int | None
    runs_per_day: int
    ranked_jobs_per_day: int | None
    agents: bool
    advanced_edit: AdvancedEdit
    retention_days: int
    # MT-25 Lever 6: Free tier freshness delay in hours.
    # Free users see only jobs posted ≥ this many hours ago; Plus/Pro see
    # postings instantly. 0 means no delay (Plus/Pro default).
    posting_freshness_delay_hours: int = 0


# THE constants table — per ticket amendment 2026-04-25-b. The schema and
# values here MUST match the table at ticket §"Plan constants table".
DEFAULT_PLANS: Final[dict[str, PlanEntry]] = {
    "free": PlanEntry(
        price_cents=0,
        queries_max=1,
        runs_per_day=1,
        ranked_jobs_per_day=3,
        agents=False,
        advanced_edit=False,
        retention_days=7,
        posting_freshness_delay_hours=24,
    ),
    "plus": PlanEntry(
        price_cents=0,  # operator-set
        queries_max=3,
        runs_per_day=2,
        ranked_jobs_per_day=30,
        agents=False,
        advanced_edit="partial",
        retention_days=30,
        posting_freshness_delay_hours=0,
    ),
    "pro": PlanEntry(
        price_cents=0,  # operator-set
        queries_max=None,
        runs_per_day=4,
        ranked_jobs_per_day=None,
        agents=True,
        advanced_edit=True,
        retention_days=180,
        posting_freshness_delay_hours=0,
    ),
}


# ---------------------------------------------------------------------------
# DB-backed plan accessor — MT-40
# ---------------------------------------------------------------------------

_CACHE_TTL: Final[int] = 60  # seconds
_cache: dict[str, PlanEntry] = {}
_cache_ts: float = 0.0


def _parse_advanced_edit(raw: str) -> AdvancedEdit:
    if raw == "true":
        return True
    if raw == "partial":
        return "partial"
    return False


async def _load_from_db(session: AsyncSession) -> dict[str, PlanEntry]:
    """Fetch all ``pricing_config`` rows and merge over DEFAULT_PLANS.

    Returns the full effective plan dict. Falls back silently to
    ``DEFAULT_PLANS`` if the table is absent or empty.
    """
    from sqlalchemy import text

    try:
        result = await session.execute(
            text(
                "SELECT slug, price_cents, queries_max, runs_per_day, "
                "ranked_jobs_per_day, agents, advanced_edit, "
                "retention_days "
                "FROM pricing_config",
            ),
        )
        rows = result.mappings().all()
    except Exception:
        logger.warning("plans.get_plan: pricing_config unreadable; using defaults")
        return dict(DEFAULT_PLANS)

    if not rows:
        return dict(DEFAULT_PLANS)

    merged: dict[str, PlanEntry] = dict(DEFAULT_PLANS)
    for row in rows:
        slug = row["slug"]
        base = DEFAULT_PLANS.get(slug, DEFAULT_PLANS["free"])
        merged[slug] = replace(
            base,
            price_cents=row["price_cents"],
            queries_max=row["queries_max"],
            runs_per_day=row["runs_per_day"],
            ranked_jobs_per_day=row["ranked_jobs_per_day"],
            agents=bool(row["agents"]),
            advanced_edit=_parse_advanced_edit(row["advanced_edit"]),
            retention_days=row["retention_days"],
        )
    return merged


async def get_plan(slug: str, session: AsyncSession) -> PlanEntry:
    """Return the effective ``PlanEntry`` for ``slug``, DB overrides applied.

    Uses a process-local 60 s TTL cache so call-sites don't pay a DB
    round-trip on every request. Falls back to ``DEFAULT_PLANS`` if the
    ``pricing_config`` table is empty or unreachable.

    Args:
        slug: Plan slug (``'free'``, ``'plus'``, ``'pro'``).
        session: Per-request ``AsyncSession`` used to populate the cache
            on a miss; the session is NOT committed here.

    Returns:
        Effective ``PlanEntry`` — never ``None``; falls back to the
        ``'free'`` default if the slug is entirely unknown.
    """
    global _cache, _cache_ts  # noqa: PLW0603
    now = time.monotonic()
    if not _cache or now - _cache_ts > _CACHE_TTL:
        _cache = await _load_from_db(session)
        _cache_ts = now
    return _cache.get(slug, DEFAULT_PLANS.get(slug, DEFAULT_PLANS["free"]))


async def get_all_plans(session: AsyncSession) -> dict[str, PlanEntry]:
    """Return the effective plan dict for every slug (DB overrides applied).

    Same TTL cache as :func:`get_plan`.

    Args:
        session: Per-request ``AsyncSession`` used to populate the cache.

    Returns:
        Dict mapping plan slug → effective ``PlanEntry``.
    """
    global _cache, _cache_ts  # noqa: PLW0603
    now = time.monotonic()
    if not _cache or now - _cache_ts > _CACHE_TTL:
        _cache = await _load_from_db(session)
        _cache_ts = now
    return dict(_cache)


def invalidate_plan_cache() -> None:
    """Drop the in-process plan cache so the next call re-reads from DB.

    Called by the ``PUT /admin/plans/{slug}`` route after a successful
    DB write so operators see changes on the next request without waiting
    for the 60 s TTL.
    """
    global _cache, _cache_ts  # noqa: PLW0603
    _cache = {}
    _cache_ts = 0.0


__all__ = [
    "DEFAULT_PLANS",
    "PLAN_ORDER",
    "Plan",
    "PlanEntry",
    "at_least",
    "get_all_plans",
    "get_plan",
    "invalidate_plan_cache",
]
