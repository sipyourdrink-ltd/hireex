"""Jobs routes: list, detail, and user-action mutation.

MT-37: score columns (match_score, unified_score, etc.) live on
``job_scores`` (per-user pivot), not ``job_listings``. All SELECT
queries now LEFT JOIN job_scores on (job_id, user_id) so each user
sees their own scores, and unscored rows remain visible (NULL scores
sort to the bottom via NULLS LAST).

Column aliasing: ``job_posting_url AS url`` and
``ai_model_reasoning AS reasoning`` match the Next.js dashboard schema
(ticket 240). A composite ``salary`` string is synthesized from
``salary_min`` / ``salary_max`` / ``salary_currency``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.cache import TTLCache
from api.dependencies import DBDep
from api.deps.auth import CurrentUser, require_admin
from api.schemas import (
    BulkAcceptedResponse,
    BulkArchiveRequest,
    BulkJobActionRequest,
    FacetCount,
    JobActionFacetCounts,
    JobActionRequest,
    JobBucketCounts,
    JobDayCount,
    JobFacets,
    JobListResponse,
    JobRow,
    JobStats,
)
from core.scoring.per_user import apply_user_rerank
from domain.remoteok import POSTING_PATTERN

_POSTING_VISIBLE = (
    "(jl.source IS DISTINCT FROM 'remoteok' OR jl.job_posting_url ~ :remoteok_pattern)"
)

# Whitelist of work_type values accepted by list_jobs / stats / facets.
# The DB stores the lowercase WorkType enum value; we accept the
# uppercase form (what the web client sends) and lowercase internally.
_WORK_TYPE_WHITELIST: frozenset[str] = frozenset(
    {"REMOTE", "HYBRID", "ONSITE", "UNKNOWN"},
)

# MT-608: ``q`` substring filter cap. Long ILIKE patterns don't help
# (operators never paste a 10 KB blob) and an unbounded text field
# would amplify the seq-scan cost on ``role_title`` / ``company_title``.
_Q_MAX_LENGTH: int = 128


def _ilike_escape(term: str) -> str:
    """Neutralise ILIKE wildcards so user input matches literally.

    Postgres ILIKE treats ``%`` / ``_`` / ``\\`` as wildcards; without
    escaping, a paste like ``100%_match`` would match "any sequence
    any char match" — surfacing the wrong rows and amplifying the
    seq-scan cost into a CPU-bound DoS on long ``_``/``%`` strings.
    The wrapping ``%...%`` that makes the filter a substring search is
    added by the caller.
    """
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _parse_work_type_in(raw: str | None) -> list[str] | None:
    """Normalize and validate a comma-separated work_type filter.

    Returns ``None`` when no filter is set; otherwise a list of
    lowercase enum values ready to bind as a Postgres ``TEXT[]``.

    Raises:
        HTTPException: 400 when any token is outside the whitelist.
    """
    if raw is None or raw == "":
        return None
    tokens = [t.strip().upper() for t in raw.split(",") if t.strip()]
    if not tokens:
        return None
    invalid = [t for t in tokens if t not in _WORK_TYPE_WHITELIST]
    if invalid:
        raise HTTPException(
            status_code=400,
            detail=f"invalid work_type value(s): {','.join(invalid)}",
        )
    return [t.lower() for t in tokens]


def _parse_company_in(raw: str | None) -> list[str] | None:
    """Normalize a comma-separated company filter to lowercase tokens.

    Returns ``None`` when no filter is set. Callers match against
    ``LOWER(company_title)`` so equality stays case-insensitive without
    pulling ``ILIKE`` and its pattern semantics into the query plan.
    """
    if raw is None or raw == "":
        return None
    tokens = [t.strip().lower() for t in raw.split(",") if t.strip()]
    return tokens or None


def _parse_country_in(raw: str | None) -> list[str] | None:
    """Normalize a comma-separated country filter.

    Case-preserving (the facet endpoint returns values trimmed but
    otherwise verbatim from ``role_location``), trim-only. Empty or
    None → no filter.
    """
    if raw is None or raw == "":
        return None
    tokens = [t.strip() for t in raw.split(",") if t.strip()]
    return tokens or None


def _parse_source_in(raw: str | None) -> list[str] | None:
    """Normalize a comma-separated source filter → list of ``source_name``
    tokens matched verbatim against ``job_listings.source``.

    Case-sensitive because registered source names are already
    canonical lowercase (``greenhouse``, ``lever``, ``remoteok``,
    etc.). Trim whitespace + drop empty tokens.
    """
    if raw is None or raw == "":
        return None
    tokens = [t.strip() for t in raw.split(",") if t.strip()]
    return tokens or None


def _resolve_effective_min_score(
    explicit: float | None,
    persisted_floor: int | None,
) -> float | None:
    """Pick the effective floor for ``unified_score`` filter.

    MT-930: explicit slider value wins (per-view override). Falls back
    to the user's persisted ``users.min_unified_score`` when the slider
    is absent. ``None`` from both ⇒ no floor.
    """
    if explicit is not None:
        return float(explicit)
    if persisted_floor is not None:
        return float(persisted_floor)
    return None


def _build_job_filters(
    *,
    action: str | None,
    min_score: float | None,
    max_score: float | None,
    remote_only: bool,
    work_types: list[str] | None,
    posted_after: datetime | None,
    collected_after: datetime | None = None,
    companies_lower: list[str] | None,
    countries: list[str] | None,
    sources: list[str] | None,
    is_archived: bool | None,
    include_archived: bool,
    q: str | None = None,
    user_min_score: int | None = None,
) -> tuple[list[str], dict[str, object]]:
    """Translate normalized filter inputs into a WHERE clause + bind params.

    Returns ``(where_clauses, params)``. Callers compose the list with
    ``' AND '.join(...)``. Every user-supplied value reaches SQL only via
    the returned ``params`` mapping — the SQL fragments themselves are
    composed from string literals and fixed whitelisted tokens.

    Shared between ``list_jobs`` and ``get_job_stats`` so the two views
    cannot drift: a row that's counted by ``/jobs/stats`` is exactly the
    same set of rows returned by ``/jobs`` under the same filter values.

    MT-930: ``user_min_score`` is the persisted ``users.min_unified_score``
    floor. The explicit slider value (``min_score``) wins when both are
    set (per-view override). When ``min_score`` is ``None`` and the
    persisted floor is non-NULL, the floor lands as the effective floor
    so users see only "half-decent matches and up" out of the box.
    Rows with ``unified_score IS NULL`` (still being scored) are kept
    visible regardless of the floor — they sort to the bottom anyway.
    """
    where: list[str] = [_POSTING_VISIBLE]
    params: dict[str, object] = {"remoteok_pattern": POSTING_PATTERN}
    if action == "none":
        where.append("js.user_action IS NULL")
    elif action:
        where.append("js.user_action = :action")
        params["action"] = action
    effective_min_score = _resolve_effective_min_score(min_score, user_min_score)
    if effective_min_score is not None:
        # NULL unified_score (unscored rows) is intentionally kept visible
        # so the queue stays meaningful while scoring catches up.
        where.append(
            "(js.unified_score IS NULL OR js.unified_score >= :min_score)",
        )
        params["min_score"] = effective_min_score
    if max_score is not None:
        where.append("js.unified_score <= :max_score")
        params["max_score"] = max_score
    if remote_only:
        # COALESCE on an enum column with a bare ''literal raises
        # "invalid input value for enum worktype: ''" — Postgres tries to
        # cast the fallback back into the enum. Cast the column to text
        # first so the fallback stays plain text.
        where.append("LOWER(COALESCE(jl.work_type::text,'')) LIKE '%remote%'")
    if work_types is not None:
        # ``work_type`` is stored as a Postgres enum (``worktype``) whose
        # serialized text value is upper-case (``REMOTE``/``HYBRID``/...).
        # ``_parse_work_type_in`` normalizes the incoming filter to lower
        # case so the comparison stays case-insensitive on both sides —
        # otherwise a perfectly valid ``work_type_in=REMOTE`` would match
        # zero rows even though ``/jobs/facets`` reports thousands (the
        # facet query already LOWERs its grouping key). Ticket: 2026-04-22
        # filter-drift bughunt.
        where.append("LOWER(jl.work_type::text) = ANY(:work_types)")
        params["work_types"] = work_types
    if posted_after is not None:
        where.append("jl.posting_date >= :posted_after")
        params["posted_after"] = posted_after
    if collected_after is not None:
        where.append("jl.collection_date >= :collected_after")
        params["collected_after"] = collected_after
    if countries is not None:
        # Use the shared ``_COUNTRY_SQL`` CASE expression so a row the
        # facet endpoint buckets under "Germany" is matched the same
        # way when the user picks "Germany" in the picker.
        where.append(f"({_COUNTRY_SQL}) = ANY(:countries)")
        params["countries"] = countries
    if companies_lower is not None:
        where.append("LOWER(jl.company_title) = ANY(:companies_lower)")
        params["companies_lower"] = companies_lower
    if sources is not None:
        where.append("jl.source = ANY(:sources)")
        params["sources"] = sources
    if q:
        # Case-insensitive substring against role_title / company_title.
        # Users type into the search box once per cycle; the cost of two
        # ILIKEs beats forcing a client-side filter that can't see rows
        # outside the current page (which used to flash "No jobs match
        # your filters" the moment the user typed any character — bug
        # report 2026-04-22).
        # MT-608: escape ILIKE metacharacters so a paste like ``100%`` or
        # ``___`` matches literally instead of widening the scan to
        # every row (and torching CPU on long ``_``/``%`` strings).
        needle = _ilike_escape(q.strip())
        where.append(
            "(jl.role_title ILIKE :q_pat ESCAPE '\\' "
            "OR jl.company_title ILIKE :q_pat ESCAPE '\\')",
        )
        params["q_pat"] = f"%{needle}%"
    # MT-600: archived is now per-user. Effective state =
    # ``COALESCE(js.is_archived, FALSE) OR jl.is_archived``: jl is the
    # admin global flag (legacy + ``blacklist-company`` retroactive
    # archive), js is the caller's per-user override. Both states map
    # to the same TRUE/FALSE filter so a user can hide rows for
    # themselves without mutating the global row.
    effective_archived = "(COALESCE(js.is_archived, FALSE) OR jl.is_archived)"
    if is_archived is True:
        where.append(f"{effective_archived} = TRUE")
    elif is_archived is False or not include_archived:
        where.append(f"{effective_archived} = FALSE")
    return where, params


router = APIRouter(tags=["jobs"], prefix="/jobs")

# Module-level cache for ``GET /jobs``. 30 s TTL pairs with the web
# client's TanStack Query ``staleTime`` so dashboard refreshes during a
# rescore burst do not hammer Postgres. The cache is deliberately NOT
# wired into ``POST /jobs/{id}/action`` — that path mutates state.
_LIST_CACHE = TTLCache(ttl_seconds=30)

# Separate, shorter-TTL cache for ``GET /jobs/stats``. The payload is
# tiny (<2 KB) and the hiring-funnel widget polls on dashboard mount;
# 10 s is enough to absorb burst refreshes without showing stale counts.
_STATS_CACHE = TTLCache(ttl_seconds=10)

# ``GET /jobs/facets`` is recomputed infrequently — the facet popover
# opens on click, not on every poll. 60 s TTL pairs with a 14-day
# recency window on the underlying aggregates.
_FACETS_CACHE = TTLCache(ttl_seconds=60)


def _user_invalidate(user_id: str) -> None:
    """Drop only ``user_id``'s cached pages across list/stats/facets.

    MT-515: ``.clear()`` flushes every tenant's hot path on a single
    user's mutation — one user marking "skipped" forced every other
    tenant to re-execute the full 30 K-row sort+count on the next poll.
    Each cache entry carries an ``owner`` tag (set on
    :meth:`TTLCache.set` above) so per-tenant eviction is O(N) on the
    in-memory dict and only the mutating tenant's slice is dropped.
    """
    _LIST_CACHE.clear_for_user(user_id)
    _STATS_CACHE.clear_for_user(user_id)
    _FACETS_CACHE.clear_for_user(user_id)


# ---------------------------------------------------------------------------
# Country derivation
# ---------------------------------------------------------------------------
#
# ``role_location`` is a free-form string. The regex "trim up to
# the last comma" works for "Berlin, Germany" → "Germany" but fails for
# bare city/metro strings ("Amsterdam Area", "Brabantine City Row"), US
# state codes ("San Francisco, CA" → "CA"), and the small set of region
# handles some job boards insert for EMEA metros. Without normalization the
# /jobs/facets Country list is full of 4-row micro-buckets that the user
# can't usefully filter on.
#
# ``_COUNTRY_SQL`` is a single CASE expression shared by the facet query
# and the ``country_in`` filter in ``_build_job_filters`` so a row
# bucketed under "Germany" in the picker is matched the same way when
# the user picks "Germany". Case-insensitive match via ILIKE; the US
# state / province whitelist is UPPER-cased after the regex trim.
# ---------------------------------------------------------------------------

_COUNTRY_SQL = r"""
CASE
  WHEN UPPER(TRIM(regexp_replace(jl.role_location, '^.*,\s*', ''))) IN (
    'CA','TX','NY','WA','MA','CO','FL','IL','NJ','VA','NC','GA','PA','OR',
    'DC','AZ','UT','MN','MI','OH','TN','MD','WI','IN'
  ) THEN 'United States'
  WHEN jl.role_location ILIKE '%amsterdam%' OR jl.role_location ILIKE '%brabantine%'
    OR jl.role_location ILIKE '%randstad%' OR jl.role_location ILIKE '%eindhoven%'
    OR jl.role_location ILIKE '%utrecht%' OR jl.role_location ILIKE '%rotterdam%'
    OR jl.role_location ILIKE '%the hague%'
    THEN 'Netherlands'
  WHEN jl.role_location ILIKE '%berlin%' OR jl.role_location ILIKE '%munich%'
    OR jl.role_location ILIKE '%frankfurt%' OR jl.role_location ILIKE '%hamburg%'
    OR jl.role_location ILIKE '%cologne%' OR jl.role_location ILIKE '%köln%'
    OR jl.role_location ILIKE '%stuttgart%' OR jl.role_location ILIKE '%düsseldorf%'
    OR jl.role_location ILIKE '%dusseldorf%' OR jl.role_location ILIKE '%leipzig%'
    THEN 'Germany'
  WHEN jl.role_location ILIKE '%madrid%' OR jl.role_location ILIKE '%barcelona%'
    OR jl.role_location ILIKE '%valencia%' OR jl.role_location ILIKE '%seville%'
    OR jl.role_location ILIKE '%málaga%' OR jl.role_location ILIKE '%malaga%'
    THEN 'Spain'
  WHEN jl.role_location ILIKE '%paris%' OR jl.role_location ILIKE '%lyon%'
    OR jl.role_location ILIKE '%toulouse%' OR jl.role_location ILIKE '%marseille%'
    OR jl.role_location ILIKE '%île-de-france%' OR jl.role_location ILIKE '%ile-de-france%'
    THEN 'France'
  WHEN jl.role_location ILIKE '%london%' OR jl.role_location ILIKE '%manchester%'
    OR jl.role_location ILIKE '%edinburgh%' OR jl.role_location ILIKE '%glasgow%'
    OR jl.role_location ILIKE '%cambridge%' OR jl.role_location ILIKE '%bristol%'
    OR jl.role_location ILIKE '%england%' OR jl.role_location ILIKE '%scotland%'
    THEN 'United Kingdom'
  WHEN jl.role_location ILIKE '%odense%' OR jl.role_location ILIKE '%copenhagen%'
    OR jl.role_location ILIKE '%aarhus%' OR jl.role_location ILIKE '%kobenhavn%'
    THEN 'Denmark'
  WHEN jl.role_location ILIKE '%dublin%' OR jl.role_location ILIKE '%cork%'
    OR jl.role_location ILIKE '%galway%'
    THEN 'Ireland'
  WHEN jl.role_location ILIKE '%toronto%' OR jl.role_location ILIKE '%montreal%'
    OR jl.role_location ILIKE '%vancouver%' OR jl.role_location ILIKE '%calgary%'
    OR jl.role_location ILIKE '%ottawa%' OR jl.role_location ILIKE '%ontario%'
    OR jl.role_location ILIKE '%quebec%' OR jl.role_location ILIKE '%british columbia%'
    THEN 'Canada'
  WHEN jl.role_location ILIKE '%stockholm%' OR jl.role_location ILIKE '%gothenburg%'
    OR jl.role_location ILIKE '%göteborg%' OR jl.role_location ILIKE '%malmö%'
    OR jl.role_location ILIKE '%malmo%'
    THEN 'Sweden'
  WHEN jl.role_location ILIKE '%oslo%' OR jl.role_location ILIKE '%bergen%'
    OR jl.role_location ILIKE '%trondheim%'
    THEN 'Norway'
  WHEN jl.role_location ILIKE '%helsinki%' OR jl.role_location ILIKE '%espoo%'
    OR jl.role_location ILIKE '%tampere%'
    THEN 'Finland'
  WHEN jl.role_location ILIKE '%warsaw%' OR jl.role_location ILIKE '%kraków%'
    OR jl.role_location ILIKE '%krakow%' OR jl.role_location ILIKE '%wroclaw%'
    OR jl.role_location ILIKE '%poznań%' OR jl.role_location ILIKE '%gdansk%'
    THEN 'Poland'
  WHEN jl.role_location ILIKE '%prague%' OR jl.role_location ILIKE '%brno%'
    THEN 'Czech Republic'
  WHEN jl.role_location ILIKE '%bucharest%' OR jl.role_location ILIKE '%cluj%'
    OR jl.role_location ILIKE '%timișoara%' OR jl.role_location ILIKE '%timisoara%'
    THEN 'Romania'
  WHEN jl.role_location ILIKE '%tallinn%' OR jl.role_location ILIKE '%tartu%'
    THEN 'Estonia'
  WHEN jl.role_location ILIKE '%tel aviv%' OR jl.role_location ILIKE '%jerusalem%'
    OR jl.role_location ILIKE '%haifa%' OR jl.role_location ILIKE '%herzliya%'
    THEN 'Israel'
  WHEN jl.role_location ILIKE '%tokyo%' OR jl.role_location ILIKE '%osaka%'
    OR jl.role_location ILIKE '%kyoto%' OR jl.role_location ILIKE '%yokohama%'
    THEN 'Japan'
  WHEN jl.role_location ILIKE '%dubai%' OR jl.role_location ILIKE '%abu dhabi%'
    OR jl.role_location ILIKE '%sharjah%'
    THEN 'United Arab Emirates'
  WHEN jl.role_location ILIKE '%zurich%' OR jl.role_location ILIKE '%zürich%'
    OR jl.role_location ILIKE '%geneva%' OR jl.role_location ILIKE '%basel%'
    OR jl.role_location ILIKE '%lausanne%'
    THEN 'Switzerland'
  WHEN jl.role_location ILIKE '%reykjavik%' OR jl.role_location ILIKE '%reykjavík%'
    THEN 'Iceland'
  WHEN jl.role_location ILIKE '%luxembourg%'
    THEN 'Luxembourg'
  WHEN jl.role_location ILIKE '%sydney%' OR jl.role_location ILIKE '%melbourne%'
    OR jl.role_location ILIKE '%brisbane%' OR jl.role_location ILIKE '%perth%'
    OR jl.role_location ILIKE '%canberra%'
    THEN 'Australia'
  WHEN jl.role_location ILIKE '%auckland%' OR jl.role_location ILIKE '%wellington%'
    THEN 'New Zealand'
  WHEN jl.role_location ILIKE '%singapore%'
    THEN 'Singapore'
  ELSE COALESCE(
    NULLIF(TRIM(regexp_replace(jl.role_location, '^.*,\s*', '')), ''),
    'Unknown'
  )
END
"""


# ---------------------------------------------------------------------------
# Freshness bonus (compute-on-read, NEVER persisted).
#
# Anchored STRICTLY on ``posting_date``. No fallback on
# ``first_seen`` / ``collection_date`` — a year-old role scraped today
# has ``first_seen=now`` and would have been gifted a full bonus under
# that fallback. Sources that don't publish a posting_date (some
# RSS rows) get bonus = 0 — honest default.
#
# Two-phase shape matched to realistic reply-rate decay. The reward
# phase rewards freshness heavily; the penalty phase kicks in after the
# two-week mark and compounds linearly, so a month-old role drops
# below a fresh one of the same stored score.
#
#   age  0 d →  +5.0   (freshest roles get the full bump)
#   age  7 d →  +2.5
#   age 14 d →  +1.25  (reward winding down; penalty not yet active)
#   age 21 d →  -2.2   (two-week penalty bites)
#   age 29 d →  -5.7   (month-old posting ranks below a fresh +5-bonus role)
#   age 34 d →  -7.0   (floor — treat as statistically dead)
#   age 60+d →  -7.0
#
# Formula (piecewise, computed in one SQL expression):
#   reward  = 5 * exp(-ln2 * days / 7)
#   penalty = max(0, (days - 14) * 0.4)
#   bonus   = clamp(-7, +5, reward - min(8, penalty))
#
# Reward half-life = 7 d (sharp), penalty slope = 0.4 pt/day starting at
# day 14, capped at 8 pt so the net floor is -7. Ceiling +5 keeps the
# bonus from dwarfing the axis scores that feed unified_score.
# ---------------------------------------------------------------------------
# MT-209: bucket the ``now()`` evaluation to the current hour so the
# planner re-uses the constant across rows and across requests inside
# the same hour. The freshness bonus rounds to ~0.005 over a full hour
# (half-life 7 d), so users see no UI difference, while:
#   * the EXP/LN/EXTRACT runs only once per query (planner CONST-folds
#     the bucketed scalar) instead of per row in the WHERE / ORDER BY,
#   * the ``_LIST_CACHE`` 30 s TTL gets one cache key per filter combo
#     for the whole hour rather than churning at every wall-clock
#     second, which lets a busy /triage refresh loop hit cache instead
#     of recomputing the sort over 30 K rows.
_AGE_DAYS_SQL = (
    "(EXTRACT(EPOCH FROM "
    "(date_trunc('hour', now() AT TIME ZONE 'UTC') - jl.posting_date)) "
    "/ 86400.0)"
)
_FRESHNESS_BONUS_SQL = (
    f"CASE WHEN jl.posting_date IS NULL THEN 0.0 "
    f"ELSE GREATEST(-7.0, LEAST(5.0, "
    f"  5.0 * EXP(-LN(2.0) * GREATEST(0.0, {_AGE_DAYS_SQL}) / 7.0) "
    f"  - LEAST(8.0, GREATEST(0.0, ({_AGE_DAYS_SQL} - 14.0) * 0.4)) "
    f")) END"
)

# ``final_score_adjusted`` = raw ``unified_score`` + freshness bonus.
# COALESCE on js.unified_score keeps the expression NULL-safe for
# unscored rows (they surface as bonus-only, matching the
# "sort by freshness-adjusted" intent for freshly-ingested rows pending
# scoring).
_FINAL_SCORE_ADJUSTED_SQL = f"(COALESCE(js.unified_score, 0) + {_FRESHNESS_BONUS_SQL})"

_SELECT_COLUMNS = f"""
    jl.id,
    jl.role_title,
    jl.company_title,
    jl.role_location,
    jl.work_type,
    CASE
        WHEN jl.salary_min IS NOT NULL AND jl.salary_max IS NOT NULL
            THEN COALESCE(jl.salary_currency, '') || ' ' ||
                 jl.salary_min::text || '-' || jl.salary_max::text
        WHEN jl.salary_min IS NOT NULL
            THEN COALESCE(jl.salary_currency, '') || ' ' || jl.salary_min::text
        WHEN jl.salary_max IS NOT NULL
            THEN COALESCE(jl.salary_currency, '') || ' ' || jl.salary_max::text
        ELSE NULL
    END AS salary,
    jl.job_posting_url AS url,
    jl.source,
    jl.posting_date,
    jl.collection_date,
    js.match_score,
    js.penalty_score,
    js.risk_score,
    js.friction_score,
    js.unified_score AS final_score,
    js.role_fit,
    js.stack_match,
    js.ai_depth,
    js.salary_potential,
    js.growth,
    js.ai_model_reasoning AS reasoning,
    js.tailoring_hint,
    -- MT-311 / MT-317 / MT-318 — drawer payload columns. Nullable on
    -- legacy rows; the drawer falls back to first-sentence(reasoning),
    -- hides the "What we matched" block, and drops the polite empty-
    -- state respectively when each is NULL.
    js.reasoning_summary,
    js.match_evidence,
    js.dealbreaker_reason,
    js.user_action,
    js.user_action_ts,
    js.user_action_reason,
    -- MT-600: surface the per-user effective archive state (per-user
    -- ``js.is_archived`` ORed with the legacy global ``jl.is_archived``)
    -- so the dashboard renders the caller's view, not the fleet's.
    (COALESCE(js.is_archived, FALSE) OR jl.is_archived) AS is_archived,
    jl.duplicate_of,
    jl.semantic_sim,
    jl.score_reused_from,
    -- MT-802: surface the URL-verification timestamp so the /today
    -- row can render the freshness chip. NULL on rows the verify
    -- flow hasn't touched yet; the UI falls back to "verifying".
    jl.last_verified_ts,
    -- Batch W (MT-931/932): surface the staleness snapshot + the
    -- bucketed country so the deterministic re-rank in
    -- :func:`core.scoring.per_user.apply_user_rerank` can run without a
    -- second SQL round-trip. Both are read-only auxiliaries — they
    -- never appear on :class:`JobRow` and never reach the wire.
    js.posting_age_days_at_score AS _posting_age_days_at_score,
    ({_COUNTRY_SQL}) AS _bucketed_country,
    LOWER(COALESCE(jl.work_type::text,'')) AS _work_type_lower,
    {_FRESHNESS_BONUS_SQL} AS freshness_bonus,
    {_FINAL_SCORE_ADJUSTED_SQL} AS final_score_adjusted
"""

_SORT_ALLOWED = {
    "final_score",
    "final_score_adjusted",
    "match_score",
    "role_fit",
    "stack_match",
    "ai_depth",
    "salary_potential",
    "growth",
    "posting_date",
    "collection_date",
    "id",
    "user_action_ts",
    # Extended per ticket #13 so the dashboard can sort by salary, title,
    # role, work_type, and posting date from server-side state.
    "salary_max",
    "company_title",
    "role_title",
    "role_location",
    "work_type",
}

# ``final_score`` is the API-facing alias for ``unified_score`` on the row.
_SORT_COLUMN_MAP = {
    "final_score": "js.unified_score",
    "match_score": "js.match_score",
    "role_fit": "js.role_fit",
    "stack_match": "js.stack_match",
    "ai_depth": "js.ai_depth",
    "salary_potential": "js.salary_potential",
    "growth": "js.growth",
    "user_action_ts": "js.user_action_ts",
    "posting_date": "jl.posting_date",
    "collection_date": "jl.collection_date",
    "salary_max": "jl.salary_max",
    "company_title": "jl.company_title",
    "role_title": "jl.role_title",
    "role_location": "jl.role_location",
    "work_type": "jl.work_type",
    "id": "jl.id",
}

# Sort keys that do NOT correspond to a physical column — ORDER BY
# rewrites them to the full expression. Wrapped in parens so the
# trailing ``DESC NULLS LAST`` binds to the whole expression.
_SORT_EXPR_MAP: dict[str, str] = {
    "final_score_adjusted": f"({_FINAL_SCORE_ADJUSTED_SQL})",
}

# Text-typed sort columns get wrapped in ``LOWER(...)`` so alphabetic
# ordering is case-insensitive ("adobe" sorts with "Adobe", not below
# every uppercase token as the default Postgres collation does).
_SORT_CASE_INSENSITIVE: frozenset[str] = frozenset(
    {"company_title", "role_title", "role_location", "work_type"},
)


@router.get("", response_model=JobListResponse)
async def list_jobs(
    session: Annotated[AsyncSession, DBDep],
    current_user: CurrentUser,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    sort: str = Query("-final_score"),
    action: (
        Literal[
            "applied",
            "skipped",
            "next",
            "interview",
            "offer",
            "rejected",
            "none",
        ]
        | None
    ) = None,
    min_score: float | None = Query(None, ge=0, le=100),
    max_score: float | None = Query(None, ge=0, le=100),
    remote_only: bool = False,
    work_type_in: str | None = Query(
        None,
        description=(
            "Comma-separated subset of REMOTE,HYBRID,ONSITE,UNKNOWN. "
            "Unknown values are rejected with 400."
        ),
    ),
    posted_after: datetime | None = Query(
        None,
        description=(
            "ISO-8601 lower bound on posting_date (inclusive). Stale rows "
            "older than the cutoff are excluded."
        ),
    ),
    collected_after: datetime | None = Query(
        None,
        description="ISO-8601 lower bound on collection_date (inclusive)",
    ),
    company_in: str | None = Query(
        None,
        description=(
            "Comma-separated list of company names (case-insensitive). "
            "Empty tokens are ignored; whitespace is trimmed."
        ),
    ),
    country_in: str | None = Query(
        None,
        description=(
            "Comma-separated list of country labels matched against the "
            "facet-bucketed country for each row (see /jobs/facets for "
            "the canonical value set). Case-sensitive; trimmed."
        ),
    ),
    source_in: str | None = Query(
        None,
        description=(
            "Comma-separated provider names matched against the "
            "``source`` column (e.g. ``greenhouse,lever,"
            "remoteok``). Use /sources for the canonical registered "
            "set. Case-sensitive; trimmed."
        ),
    ),
    is_archived: bool | None = Query(
        None,
        description=(
            "When True, return only archived rows. When False, return only "
            "non-archived rows. When None (default), behavior depends on "
            "``include_archived``: False hides archived (default), True "
            "returns both. Archived rows are never shown unless explicitly "
            "requested."
        ),
    ),
    include_archived: bool = Query(
        False,
        description=(
            "Escape hatch: when ``is_archived`` is None and this is True, "
            "both archived and non-archived rows are returned."
        ),
    ),
    q: str | None = Query(
        None,
        max_length=_Q_MAX_LENGTH,
        description=(
            "Free-text search: case-insensitive substring match against "
            "role_title OR company_title. Empty / whitespace-only values "
            "are treated as no filter. ILIKE wildcards (``%`` / ``_``) "
            "are escaped so the input matches literally (MT-608)."
        ),
    ),
) -> JobListResponse:
    """Paginated job listing with score/action filters and sort whitelist."""
    direction = "DESC" if sort.startswith("-") else "ASC"
    col = sort.lstrip("-")
    if col not in _SORT_ALLOWED:
        raise HTTPException(status_code=400, detail=f"cannot sort by {col}")
    # Computed-expression sort keys (e.g. ``final_score_adjusted``) resolve
    # to a full SQL expression, not a physical column name. Physical
    # columns continue to flow through ``_SORT_COLUMN_MAP``.
    try:
        sql_col = _SORT_EXPR_MAP[col] if col in _SORT_EXPR_MAP else _SORT_COLUMN_MAP[col]
    except KeyError:
        # A missing mapping must never turn the request's field into SQL.
        raise HTTPException(status_code=400, detail=f"cannot sort by {col}") from None
    work_types = _parse_work_type_in(work_type_in)
    companies_lower = _parse_company_in(company_in)
    countries = _parse_country_in(country_in)
    sources = _parse_source_in(source_in)
    q_norm = (q or "").strip() or None

    # MT-584: keep ``user_id`` as the str form for cache keys / log lines,
    # but pass ``current_user.id`` (the python ``UUID`` object) into every
    # SQL bind dict so asyncpg serialises it as a uuid on the wire.
    # Pre-fix the bind value was a python ``str`` and the planner had to
    # cast it at execution time — preventing it from picking
    # ``ix_job_scores_user_id`` cleanly on cold caches.
    user_id = str(current_user.id)
    user_uuid = current_user.id

    # Batch W (MT-930/932/963): pull the persisted preference triple off
    # the loaded ORM row. ``current_user`` is the SELECTed ``User`` so
    # this is a free read. ``getattr`` with default keeps tests that
    # build a synthetic ``User`` instance working without forcing every
    # fixture to set the new columns.
    user_min_floor: int | None = getattr(current_user, "min_unified_score", None)
    user_role_prefs = getattr(current_user, "role_preferences", None)
    user_geo_prefs = getattr(current_user, "geo_preferences", None)

    cache_key = _LIST_CACHE.key(
        {
            "user_id": user_id,
            "limit": limit,
            "offset": offset,
            "sort": sort,
            "action": action,
            "min_score": min_score,
            "max_score": max_score,
            "remote_only": remote_only,
            "work_types": work_types,
            "posted_after": posted_after.isoformat() if posted_after else None,
            "collected_after": (
                collected_after.isoformat() if collected_after else None
            ),
            "companies": companies_lower,
            "countries": countries,
            "sources": sources,
            "is_archived": is_archived,
            "include_archived": include_archived,
            "q": q_norm,
            # Batch W: include the prefs in the cache key so a settings
            # change immediately invalidates the user's slot rather than
            # serving the previous filter floor for the next 30 s.
            "user_min_floor": user_min_floor,
            "user_role_prefs": user_role_prefs,
            "user_geo_prefs": user_geo_prefs,
        },
    )
    cached_body, is_hit = _LIST_CACHE.get(cache_key)
    if is_hit and isinstance(cached_body, dict):
        return JobListResponse.model_validate({**cached_body, "cached": True})

    where, filter_params = _build_job_filters(
        action=action,
        min_score=min_score,
        max_score=max_score,
        remote_only=remote_only,
        work_types=work_types,
        posted_after=posted_after,
        collected_after=collected_after,
        companies_lower=companies_lower,
        countries=countries,
        sources=sources,
        is_archived=is_archived,
        include_archived=include_archived,
        q=q_norm,
        user_min_score=user_min_floor,
    )
    params: dict[str, object] = {
        "user_id": user_uuid,  # MT-584: UUID bind, not str.
        "limit": limit,
        "offset": offset,
        **filter_params,
    }

    where_sql = f" WHERE {' AND '.join(where)}" if where else ""

    # ``sql_col``, ``direction``, and ``where_sql`` are built from whitelisted
    # inputs (see ``_SORT_ALLOWED`` + the fixed ``where`` clauses above); all
    # user-supplied values are bound via ``params``.
    # Text columns get a LOWER() wrap so sorting stays case-insensitive.
    order_expr = f"LOWER({sql_col})" if col in _SORT_CASE_INSENSITIVE else sql_col
    # MT-952: deterministic tiebreakers. Without these, ORDER BY on a single
    # key (e.g. ``-final_score``) returns ties in heap-order, which tends to
    # surface the oldest rows first — ``/score`` was rendering 6-14 d-old
    # listings at the top while fresh roles with the same unified_score sat
    # below the fold. Adding ``posting_date DESC, id DESC`` after the user
    # key keeps the caller's primary sort intact and only resolves ties:
    # freshest posting wins, then newest insert (id is monotonic). The
    # tiebreaker is fixed-direction (always DESC) regardless of the user's
    # primary direction — when the user explicitly sorts ascending by, e.g.
    # ``posting_date``, ties are unlikely and "fresher first" is still the
    # less-surprising secondary order.
    tie_break = ""
    if col not in {"posting_date", "id"}:
        tie_break = ", jl.posting_date DESC NULLS LAST, jl.id DESC"
    elif col == "posting_date":
        tie_break = ", jl.id DESC"
    rows = await session.execute(
        text(
            f"""
            SELECT {_SELECT_COLUMNS}
              FROM job_listings jl
              LEFT JOIN job_scores js
                ON js.job_id = jl.id
               AND js.user_id = :user_id
              {where_sql}
             ORDER BY {order_expr} {direction} NULLS LAST{tie_break}
             LIMIT :limit OFFSET :offset
            """,  # noqa: S608
        ),
        params,
    )
    raw_rows = [dict(r) for r in rows.mappings()]

    # Batch W (MT-931 / MT-932 / MT-963): deterministic post-SELECT re-rank.
    # Runs over the current page only — the floor filter (MT-930) has
    # already trimmed the universe at the SQL layer, so this loop sees
    # only rows the user is allowed to see. Rerank is a pure function;
    # NO new LLM calls.
    rerank_input: list[dict[str, Any]] = [
        {
            **r,
            # Map SQL aliases onto the helper's expected keys.
            "unified_score": r.get("final_score"),
            "posting_age_days_at_score": r.get("_posting_age_days_at_score"),
            "country": r.get("_bucketed_country"),
            "is_remote": (r.get("_work_type_lower") or "") == "remote",
        }
        for r in raw_rows
    ]
    user_country_label = None
    if isinstance(user_geo_prefs, dict):
        cand = user_geo_prefs.get("country")
        if isinstance(cand, str) and cand.strip():
            user_country_label = cand.strip()

    reranked = apply_user_rerank(
        rerank_input,
        min_unified_score=user_min_floor,
        role_preferences=user_role_prefs,
        geo_preferences=user_geo_prefs,
        user_country=user_country_label,
    )

    # Strip the helper-only keys before validating against ``JobRow`` so
    # the wire shape stays byte-identical to the pre-rerank contract.
    items: list[JobRow] = []
    for r in reranked:
        clean = {
            k: v
            for k, v in r.items()
            if k
            not in {
                "_posting_age_days_at_score",
                "_bucketed_country",
                "_work_type_lower",
                "rerank_score",
                "original_unified_score",
                "country",
                "is_remote",
            }
        }
        items.append(JobRow.model_validate(clean))

    count_params = {k: v for k, v in params.items() if k not in {"limit", "offset"}}
    total_row = await session.execute(
        text(
            f"""
            SELECT COUNT(*)
              FROM job_listings jl
              LEFT JOIN job_scores js
                ON js.job_id = jl.id
               AND js.user_id = :user_id
              {where_sql}
            """,  # noqa: S608
        ),
        count_params,
    )
    total = int(total_row.scalar() or 0)
    response = JobListResponse(items=items, total=total, cached=False)
    # Store the serialized shape so cache hits skip the ORM round-trip
    # entirely on the next request. MT-515: tag with owner so a write
    # by another tenant cannot fleet-evict this entry.
    _LIST_CACHE.set(cache_key, response.model_dump(mode="json"), owner=user_id)
    return response


@router.get("/stats", response_model=JobStats)
async def get_job_stats(
    session: Annotated[AsyncSession, DBDep],
    current_user: CurrentUser,
    action: (
        Literal[
            "applied",
            "skipped",
            "next",
            "interview",
            "offer",
            "rejected",
            "none",
        ]
        | None
    ) = None,
    min_score: float | None = Query(None, ge=0, le=100),
    max_score: float | None = Query(None, ge=0, le=100),
    remote_only: bool = False,
    work_type_in: str | None = Query(None),
    posted_after: datetime | None = Query(None),
    collected_after: datetime | None = Query(None),
    company_in: str | None = Query(None),
    country_in: str | None = Query(None),
    source_in: str | None = Query(None),
    is_archived: bool | None = Query(None),
    include_archived: bool = Query(False),
) -> JobStats:
    """Aggregated counts for the hiring-funnel widget, honoring filters.

    All filter params mirror ``list_jobs`` and drive the funnel /
    by-bucket / by-day aggregates through the same ``_build_job_filters``
    helper, so a row counted here is exactly the same row that
    ``/jobs`` would return. Values stay 10 s TTL-cached; the cache key
    is hashed over the normalized filter set.
    """
    work_types = _parse_work_type_in(work_type_in)
    companies_lower = _parse_company_in(company_in)
    countries = _parse_country_in(country_in)
    sources = _parse_source_in(source_in)

    # MT-584: see ``list_jobs`` — string form for cache key, UUID for binds.
    user_id = str(current_user.id)
    user_uuid = current_user.id
    cache_key = _STATS_CACHE.key(
        {
            "route": "jobs/stats",
            "v": 2,
            "user_id": user_id,
            "action": action,
            "min_score": min_score,
            "max_score": max_score,
            "remote_only": remote_only,
            "work_types": work_types,
            "posted_after": posted_after.isoformat() if posted_after else None,
            "collected_after": (
                collected_after.isoformat() if collected_after else None
            ),
            "companies": companies_lower,
            "countries": countries,
            "sources": sources,
            "is_archived": is_archived,
            "include_archived": include_archived,
        },
    )
    cached, is_hit = _STATS_CACHE.get(cache_key)
    if is_hit and isinstance(cached, dict):
        return JobStats.model_validate({**cached, "cached": True})

    # Stats are a funnel view over the filtered universe — total, scored,
    # applied, skipped are supposed to show *progression*, not an
    # intersection with the current tab's ``action`` filter. If the Open
    # tab sets ``action=none`` and we forward that to the WHERE, then
    # ``COUNT(*) FILTER (WHERE user_action = 'applied')`` runs over rows
    # where ``user_action IS NULL`` and always returns 0 — the "Applied"
    # card stops incrementing as you mark jobs applied. Drop ``action``
    # from the WHERE; the bucket histogram and the 14-day recency series
    # also become universe-wide, which matches what the funnel widget is
    # trying to communicate.
    where, params = _build_job_filters(
        action=None,  # intentional — see comment above
        min_score=min_score,
        max_score=max_score,
        remote_only=remote_only,
        work_types=work_types,
        posted_after=posted_after,
        collected_after=collected_after,
        companies_lower=companies_lower,
        countries=countries,
        sources=sources,
        is_archived=is_archived,
        include_archived=include_archived,
        # MT-930: keep funnel counts in sync with the filtered list view
        # — without this, the "Active" card shows the unfiltered universe
        # while the table itself only shows ``unified_score >= floor``,
        # and the operator's "100 active" badge never matches the row count.
        user_min_score=getattr(current_user, "min_unified_score", None),
    )
    params["user_id"] = user_uuid  # MT-584: UUID bind.
    where_sql = f" WHERE {' AND '.join(where)}" if where else ""

    # One round-trip for the scalar funnel counts + today's momentum +
    # quality-axis averages + bucket histogram. ``where_sql`` is composed
    # of fixed fragments; every user-supplied value reaches SQL only via
    # ``params``.
    scalars = await session.execute(
        text(
            f"""
            SELECT
                -- MT-637 fix: ``total`` and ``active`` were counting
                -- the LEFT-joined ``job_listings`` universe. For a
                -- brand-new tenant with zero ``job_scores`` rows that
                -- displayed the *global corpus size* on their History
                -- panel ("ACTIVE 6,674" with SCORED 0) — neither a
                -- content leak (no titles/companies cross the tenant)
                -- nor formally wrong, but a corpus-size leak and a
                -- misleading first-run UX. Tightened to require a
                -- per-tenant ``job_scores`` row (``js.id IS NOT NULL``
                -- is the LEFT-JOIN match guard).
                COUNT(*) FILTER (WHERE js.id IS NOT NULL) AS total,
                COUNT(*) FILTER (WHERE js.unified_score IS NOT NULL) AS scored,
                -- Lifetime triage counters: what this USER has marked,
                -- regardless of which slice (posted_after, remote_only,
                -- etc.) is currently in view.
                (SELECT COUNT(*) FROM job_scores
                  WHERE user_id = :user_id
                    AND user_action = 'applied') AS applied,
                (SELECT COUNT(*) FROM job_scores
                  WHERE user_id = :user_id
                    AND user_action = 'skipped') AS skipped,
                COUNT(*) FILTER (
                    WHERE js.id IS NOT NULL
                      AND js.user_action IS NULL
                      AND NOT (
                          COALESCE(js.is_archived, FALSE) OR jl.is_archived
                      )
                ) AS active,
                COUNT(*) FILTER (
                    WHERE js.id IS NOT NULL
                      AND COALESCE(jl.first_seen, jl.collection_date)
                          >= date_trunc('day', (now() AT TIME ZONE 'UTC'))
                ) AS found_today,
                COUNT(*) FILTER (
                    WHERE js.unified_score IS NOT NULL
                      AND js.updated_at
                          >= date_trunc('day', (now() AT TIME ZONE 'UTC'))
                ) AS scored_today,
                -- Applications the operator logged today (UTC). Archived
                -- rows are excluded so the dashboard KPI matches the
                -- default /jobs view.
                (SELECT COUNT(*) FROM job_scores
                  WHERE user_id = :user_id
                    AND user_action = 'applied'
                    AND DATE(user_action_ts AT TIME ZONE 'UTC')
                        = CURRENT_DATE) AS applied_today,
                AVG(js.unified_score) FILTER (WHERE js.unified_score IS NOT NULL)
                    AS avg_unified,
                AVG(js.match_score) FILTER (WHERE js.match_score IS NOT NULL)
                    AS avg_match,
                AVG(js.role_fit) FILTER (WHERE js.role_fit IS NOT NULL)
                    AS avg_role_fit,
                COUNT(*) FILTER (WHERE js.unified_score >= 86) AS b_applied,
                COUNT(*) FILTER (
                    WHERE js.unified_score >= 70 AND js.unified_score < 86
                ) AS b_next,
                COUNT(*) FILTER (
                    WHERE js.unified_score >= 50 AND js.unified_score < 70
                ) AS b_maybe,
                COUNT(*) FILTER (WHERE js.unified_score < 50) AS b_skip
              FROM job_listings jl
              LEFT JOIN job_scores js
                ON js.job_id = jl.id
               AND js.user_id = :user_id
              {where_sql}
            """,  # noqa: S608
        ),
        params,
    )
    row = scalars.mappings().first() or {}

    # Recency: jobs per day over the last 14 days, within the same filter
    # set. ``first_seen`` is the canonical column; fall back to
    # ``collection_date`` so freshly-ingested rows (pre-dedup) still show up.
    day_where = list(where)
    day_where.append(
        "COALESCE(jl.first_seen, jl.collection_date) "
        ">= (now() AT TIME ZONE 'UTC') - INTERVAL '14 days'",
    )
    day_where_sql = f" WHERE {' AND '.join(day_where)}"
    day_rows = await session.execute(
        text(
            f"""
            SELECT
                (date_trunc('day',
                    COALESCE(jl.first_seen, jl.collection_date)))::date AS day,
                COUNT(*) AS n
              FROM job_listings jl
              LEFT JOIN job_scores js
                ON js.job_id = jl.id
               AND js.user_id = :user_id
              {day_where_sql}
             GROUP BY day
             ORDER BY day ASC
            """,  # noqa: S608
        ),
        params,
    )
    by_day = [
        JobDayCount(date=r["day"].isoformat(), count=int(r["n"]))
        for r in day_rows.mappings()
    ]

    def _avg(key: str) -> float | None:
        v = row.get(key)
        return float(v) if v is not None else None

    # Semantic-dedup telemetry. Previously read in-memory counters from
    # the API process — but the counters live in the ingest subprocess
    # memory space, so the API always saw zeros. Compute from persisted
    # state instead (see ``core.semantic.stats.get_stats_from_db``).
    dedup_hit_rate = 0.0
    tokens_saved_est = 0
    try:
        from core.semantic.stats import get_stats_from_db

        dedup = await get_stats_from_db(session)
        hr = dedup.get("hit_rate")
        ts = dedup.get("tokens_saved_est")
        if isinstance(hr, (int, float)):
            dedup_hit_rate = float(hr)
        if isinstance(ts, (int, float)):
            tokens_saved_est = int(ts)
    except (ImportError, AttributeError):
        pass

    stats = JobStats(
        total=int(row.get("total") or 0),
        scored=int(row.get("scored") or 0),
        applied=int(row.get("applied") or 0),
        skipped=int(row.get("skipped") or 0),
        active=int(row.get("active") or 0),
        found_today=int(row.get("found_today") or 0),
        scored_today=int(row.get("scored_today") or 0),
        applied_today=int(row.get("applied_today") or 0),
        avg_unified=_avg("avg_unified"),
        avg_match=_avg("avg_match"),
        avg_role_fit=_avg("avg_role_fit"),
        by_bucket=JobBucketCounts(
            applied=int(row.get("b_applied") or 0),
            next=int(row.get("b_next") or 0),
            maybe=int(row.get("b_maybe") or 0),
            skip=int(row.get("b_skip") or 0),
        ),
        by_day=by_day,
        dedup_hit_rate=dedup_hit_rate,
        tokens_saved_est=tokens_saved_est,
        cached=False,
    )
    # MT-515: per-tenant ownership tag for clear_for_user invalidation.
    _STATS_CACHE.set(cache_key, stats.model_dump(mode="json"), owner=user_id)
    return stats


@router.get("/facets", response_model=JobFacets)
async def get_job_facets(
    session: Annotated[AsyncSession, DBDep],
    current_user: CurrentUser,
    posted_after: datetime | None = Query(
        None,
        description=(
            "ISO-8601 lower bound on posting_date. Only time-range filter "
            "respected; filters like work_type/company/action are "
            "intentionally ignored so the picker shows the full choice "
            "set even while the table is narrowed to a slice."
        ),
    ),
    include_archived: bool = Query(
        False,
        description=(
            "Match ``/jobs`` default (``is_archived=FALSE``). Flip to True "
            "to include archived rows in facet counts."
        ),
    ),
) -> JobFacets:
    """Facet counts for the /jobs filter popover.

    Returns ``work_type`` as a dense map across the 4-value enum,
    ``company`` and ``country`` as top-30 by count, and ``action`` as a
    dense map across the widened user_action domain. Filters:
    ``posted_after`` and the archived default mirror ``/jobs`` so each
    facet dimension sums to roughly ``/jobs.total`` — previously the
    sums included archived rows while ``/jobs`` excluded them, so the
    picker over-reported counts by the archived-row count (~250 on a
    5k-row DB at the time of writing). 60 s TTL cache.
    """
    # MT-584: see ``list_jobs`` — string form for cache key, UUID for binds.
    user_id = str(current_user.id)
    user_uuid = current_user.id
    cache_key = _FACETS_CACHE.key(
        {
            "route": "jobs/facets",
            "v": 2,
            "user_id": user_id,
            "posted_after": posted_after.isoformat() if posted_after else None,
            "include_archived": include_archived,
        },
    )
    cached, is_hit = _FACETS_CACHE.get(cache_key)
    if is_hit and isinstance(cached, dict):
        return JobFacets.model_validate({**cached, "cached": True})

    where_clauses: list[str] = [_POSTING_VISIBLE]
    params: dict[str, object] = {"user_id": user_uuid, "remoteok_pattern": POSTING_PATTERN}
    if posted_after is not None:
        where_clauses.append("jl.posting_date >= :posted_after")
        params["posted_after"] = posted_after
    if not include_archived:
        # MT-600: ``is_archived`` is per-user; honour the caller's view.
        where_clauses.append(
            "NOT (COALESCE(js.is_archived, FALSE) OR jl.is_archived)",
        )
    where_sql = f" WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    # Shared JOIN fragment for all facet queries.
    _join = "LEFT JOIN job_scores js ON js.job_id = jl.id AND js.user_id = :user_id"

    # work_type facet. ``COALESCE`` + lower-case keeps the dense map aligned
    # with _WORK_TYPE_WHITELIST even when the DB holds mixed-case values.
    wt_rows = await session.execute(
        text(
            f"""
            SELECT LOWER(COALESCE(jl.work_type::text, 'unknown')) AS wt,
                   COUNT(*) AS n
              FROM job_listings jl
              {_join}
              {where_sql}
             GROUP BY wt
            """,  # noqa: S608
        ),
        params,
    )
    work_type_map: dict[str, int] = {k.lower(): 0 for k in _WORK_TYPE_WHITELIST}
    for r in wt_rows.mappings():
        wt = (r["wt"] or "unknown").lower()
        # Roll any unexpected stored values into 'unknown' to keep the
        # response shape stable; the facet popover renders a fixed list.
        if wt not in work_type_map:
            wt = "unknown"
        work_type_map[wt] += int(r["n"])

    # Top-30 companies by count.
    company_rows = await session.execute(
        text(
            f"""
            SELECT jl.company_title AS name, COUNT(*) AS n
              FROM job_listings jl
              {_join}
              {where_sql}
             GROUP BY jl.company_title
             ORDER BY n DESC, name ASC
             LIMIT 30
            """,  # noqa: S608
        ),
        params,
    )
    company = [
        FacetCount(name=str(r["name"]), count=int(r["n"]))
        for r in company_rows.mappings()
    ]

    # Top-30 countries: use the shared ``_COUNTRY_SQL`` normalizer so
    # sub-region strings (US state codes, "Amsterdam Area", "Berlin
    # Metropolitan Area", etc.) collapse into the parent country.
    country_rows = await session.execute(
        text(
            f"""
            SELECT ({_COUNTRY_SQL}) AS name,
                   COUNT(*) AS n
              FROM job_listings jl
              {_join}
              {where_sql}
             GROUP BY name
             ORDER BY n DESC, name ASC
             LIMIT 30
            """,  # noqa: S608
        ),
        params,
    )
    country = [
        FacetCount(name=str(r["name"]), count=int(r["n"]))
        for r in country_rows.mappings()
    ]

    # Source facet — no cap, one bucket per registered provider that
    # has at least one row in the filtered universe.
    _src_clauses = [*where_clauses, "jl.source IS NOT NULL"]
    _src_where = f" WHERE {' AND '.join(_src_clauses)}"
    source_rows = await session.execute(
        text(
            f"""
            SELECT jl.source AS name, COUNT(*) AS n
              FROM job_listings jl
              {_join}
              {_src_where}
             GROUP BY jl.source
             ORDER BY n DESC, name ASC
            """,  # noqa: S608
        ),
        params,
    )
    source = [
        FacetCount(name=str(r["name"]), count=int(r["n"]))
        for r in source_rows.mappings()
    ]

    # Action facet. ``user_action IS NULL`` rolls into the ``none`` bucket.
    action_rows = await session.execute(
        text(
            f"""
            SELECT COALESCE(js.user_action, 'none') AS action, COUNT(*) AS n
              FROM job_listings jl
              {_join}
              {where_sql}
             GROUP BY action
            """,  # noqa: S608
        ),
        params,
    )
    action_counts = JobActionFacetCounts()
    for r in action_rows.mappings():
        key = str(r["action"])
        if hasattr(action_counts, key):
            setattr(action_counts, key, int(r["n"]))

    facets = JobFacets(
        work_type=work_type_map,
        company=company,
        country=country,
        source=source,
        action=action_counts,
        cached=False,
    )
    # MT-515: per-tenant ownership tag for clear_for_user invalidation.
    _FACETS_CACHE.set(cache_key, facets.model_dump(mode="json"), owner=user_id)
    return facets


@router.get("/digest", response_model=JobListResponse)
async def get_digest(
    session: Annotated[AsyncSession, DBDep],
    current_user: CurrentUser,
    limit: int = Query(10, ge=1, le=50),
    hours: int = Query(24, ge=1, le=168),
    min_score: float = Query(70.0, ge=0.0, le=100.0),
) -> JobListResponse:
    """Top-K new high-scoring jobs from the last ``hours`` window.

    Default: top-10 with the freshness-adjusted score >= 70 from the last
    24 hours. Filter and sort run on ``final_score_adjusted`` (raw
    ``unified_score`` plus the freshness overlay defined above), not on
    ``unified_score`` itself, so a stale role that the LLM happened to
    score 92 on day 0 cannot keep crowding fresh roles out of /today
    weeks later. Unscored or already-actioned rows are skipped.
    """
    # Staleness fix (2026-04-30): /today's digest must order + filter on
    # the freshness-adjusted score, not the raw ``unified_score``. The raw
    # column is age-blind — see ``core.scoring.formulas.calculate_unified_score``
    # — so an 8-13 d-old role keeps its 87-92 unified_score forever and
    # outranks fresher roles in the digest. The ``_FINAL_SCORE_ADJUSTED_SQL``
    # overlay (defined above) is the same expression already feeding the
    # ``/jobs`` toolbar's "Final score" sort and the JD card; using it
    # here makes /today's ordering match what the operator already sees
    # on /jobs after toggling the adjusted-score view.
    rows = await session.execute(
        text(
            f"""
            SELECT {_SELECT_COLUMNS}
              FROM job_listings jl
              LEFT JOIN job_scores js
                ON js.job_id = jl.id
               AND js.user_id = :user_id
             WHERE js.unified_score IS NOT NULL
               AND {_POSTING_VISIBLE}
               AND {_FINAL_SCORE_ADJUSTED_SQL} >= :min_score
               AND js.user_action IS NULL
               AND COALESCE(jl.first_seen, jl.collection_date)
                   >= (now() AT TIME ZONE 'UTC') - make_interval(hours => :hours)
             ORDER BY {_FINAL_SCORE_ADJUSTED_SQL} DESC NULLS LAST
             LIMIT :limit
            """,  # noqa: S608 — ``_SELECT_COLUMNS`` is a module constant.
        ),
        {
            "user_id": current_user.id,  # MT-584: UUID bind, not str.
            "hours": hours,
            "remoteok_pattern": POSTING_PATTERN,
            "limit": limit,
            "min_score": min_score,
        },
    )
    items = [JobRow.model_validate(dict(r)) for r in rows.mappings()]
    return JobListResponse(items=items, total=len(items), cached=False)


# ---------------------------------------------------------------------------
# Bulk mutations
# ---------------------------------------------------------------------------
#
# Declared BEFORE the ``/{job_id}/...`` routes so ``/jobs/bulk/archive`` is
# matched as a literal path and not shoved into the ``{job_id}`` converter
# (which 422s on "bulk" — this is exactly the failure the web client's
# ``bulkArchive`` fallback was papering over, see ``web/src/lib/api.ts:311``).
# ---------------------------------------------------------------------------


@router.post("/bulk/archive", response_model=BulkAcceptedResponse)
async def bulk_archive(
    payload: BulkArchiveRequest,
    session: Annotated[AsyncSession, DBDep],
    current_user: CurrentUser,
) -> BulkAcceptedResponse:
    """Archive ``payload.ids`` in a single UPSERT into ``job_scores``.

    MT-600: ``is_archived`` is a per-user property, not a property of the
    global ``job_listings`` row — flipping the global column would let
    one user hide rows for the entire fleet. We mirror the per-user
    ``user_action`` write path: each (user_id, job_id) pair gets its
    own ``job_scores`` row with ``is_archived=TRUE``. Re-archiving an
    already-archived (user, job) is a silent no-op — ``accepted``
    counts only newly-flipped rows so the web client's fallback path
    in ``web/src/lib/api.ts`` stays numerically equivalent.
    """
    # MT-600: the listings filter is intentional — silently dropping ids
    # the caller cannot see (deleted / mismatched) keeps the audit clean
    # and avoids a per-(user, job) row pointing at a non-existent listing.
    valid_rows = await session.execute(
        text("SELECT id FROM job_listings WHERE id = ANY(:ids)"),
        {"ids": payload.ids},
    )
    valid_ids = [int(r["id"]) for r in valid_rows.mappings()]
    if not valid_ids:
        return BulkAcceptedResponse(accepted=0)
    result = await session.execute(
        text(
            """
            INSERT INTO job_scores (
                user_id, job_id, is_archived, created_at, updated_at
            )
            SELECT :user_id, jid, TRUE,
                   (now() AT TIME ZONE 'UTC'),
                   (now() AT TIME ZONE 'UTC')
              FROM UNNEST(CAST(:ids AS INT[])) AS t(jid)
            ON CONFLICT (user_id, job_id) DO UPDATE
                SET is_archived = TRUE,
                    updated_at = (now() AT TIME ZONE 'UTC')
              WHERE job_scores.is_archived IS DISTINCT FROM TRUE
            """,
        ),
        {"user_id": current_user.id, "ids": valid_ids},  # MT-584: UUID bind.
    )
    await session.commit()
    # MT-515: only the actor's cached pages went stale; ``.clear()``
    # used to flush every tenant's hot path so one user's
    # bulk-archive forced every other tenant to re-execute the full
    # 30 K-row sort+count on the next poll.
    _user_invalidate(str(current_user.id))
    return BulkAcceptedResponse(accepted=int(result.rowcount or 0))


@router.post("/bulk/action", response_model=BulkAcceptedResponse)
async def bulk_action(
    payload: BulkJobActionRequest,
    session: Annotated[AsyncSession, DBDep],
    current_user: CurrentUser,
) -> BulkAcceptedResponse:
    """Set per-user ``user_action`` on ``payload.ids``; ``{accepted: N}``.

    MT-600: writes go to the ``job_scores`` per-(user, job) pivot, NOT
    to the global ``job_listings`` row — otherwise one tenant marking
    "applied" would stamp the same value for every other user.
    """
    valid_rows = await session.execute(
        text("SELECT id FROM job_listings WHERE id = ANY(:ids)"),
        {"ids": payload.ids},
    )
    valid_ids = [int(r["id"]) for r in valid_rows.mappings()]
    if not valid_ids:
        return BulkAcceptedResponse(accepted=0)
    now = datetime.now(UTC)
    result = await session.execute(
        text(
            """
            INSERT INTO job_scores (
                user_id, job_id,
                user_action, user_action_ts, user_action_reason,
                created_at, updated_at
            )
            SELECT :user_id, jid, :action, :ts, :reason,
                   (now() AT TIME ZONE 'UTC'),
                   (now() AT TIME ZONE 'UTC')
              FROM UNNEST(CAST(:ids AS INT[])) AS t(jid)
            ON CONFLICT (user_id, job_id) DO UPDATE
                SET user_action = EXCLUDED.user_action,
                    user_action_ts = EXCLUDED.user_action_ts,
                    user_action_reason = EXCLUDED.user_action_reason,
                    updated_at = (now() AT TIME ZONE 'UTC')
            """,
        ),
        {
            "user_id": current_user.id,  # MT-584: UUID bind, not str.
            "ids": valid_ids,
            "action": payload.action,
            "ts": now,
            "reason": payload.reason,
        },
    )
    await session.commit()
    # MT-515: only the actor's cached pages went stale.
    _user_invalidate(str(current_user.id))
    return BulkAcceptedResponse(accepted=int(result.rowcount or 0))


@router.get("/{job_id}", response_model=JobRow)
async def get_job(
    job_id: int,
    session: Annotated[AsyncSession, DBDep],
    current_user: CurrentUser,
) -> JobRow:
    """Return a single row or 404."""
    r = await session.execute(
        text(
            f"""
            SELECT {_SELECT_COLUMNS}
              FROM job_listings jl
              LEFT JOIN job_scores js
                ON js.job_id = jl.id
               AND js.user_id = :user_id
             WHERE jl.id = :id
               AND {_POSTING_VISIBLE}
            """,  # noqa: S608
        ),
        {"id": job_id, "user_id": current_user.id, "remoteok_pattern": POSTING_PATTERN},
    )
    row = r.mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")
    return JobRow.model_validate(dict(row))


@router.post("/{job_id}/action")
async def mark_action(
    job_id: int,
    payload: JobActionRequest,
    session: Annotated[AsyncSession, DBDep],
    current_user: CurrentUser,
) -> dict[str, str]:
    """Write per-user ``user_action`` + timestamp + reason to ``job_scores``.

    MT-600: writes go to the per-(user, job) ``job_scores`` row, NOT
    the shared ``job_listings`` row — the legacy global write let one
    user stamp every other tenant's row and hid jobs fleet-wide via
    ``flows/verify_jobs``.
    """
    # Existence check on the listing first so the legacy 404 contract
    # holds. The per-user job_scores row may not exist yet (an unscored
    # job has no pivot until rescore lands a row), so the UPSERT below
    # creates it on first action.
    listing = await session.execute(
        text("SELECT 1 FROM job_listings WHERE id = :id"),
        {"id": job_id},
    )
    if listing.scalar() is None:
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")
    now = datetime.now(UTC)
    await session.execute(
        text(
            """
            INSERT INTO job_scores (
                user_id, job_id,
                user_action, user_action_ts, user_action_reason,
                created_at, updated_at
            )
            VALUES (
                :user_id, :id, :action, :ts, :reason,
                (now() AT TIME ZONE 'UTC'),
                (now() AT TIME ZONE 'UTC')
            )
            ON CONFLICT (user_id, job_id) DO UPDATE
                SET user_action = EXCLUDED.user_action,
                    user_action_ts = EXCLUDED.user_action_ts,
                    user_action_reason = EXCLUDED.user_action_reason,
                    updated_at = (now() AT TIME ZONE 'UTC')
            """,
        ),
        {
            "user_id": current_user.id,  # MT-584: UUID bind, not str.
            "id": job_id,
            "action": payload.action,
            "ts": now,
            "reason": payload.reason,
        },
    )
    await session.commit()
    # Any cached /jobs or /jobs/stats response for THIS tenant is now
    # stale — the row we just mutated may have moved buckets (e.g. a
    # freshly-applied job drops off the action=none list, the Applied
    # stat-card ticks up). MT-515: invalidate only the actor's slice;
    # ``.clear()`` used to nuke every tenant's hot path on a single
    # mark_action call.
    _user_invalidate(str(current_user.id))
    return {"status": "ok"}


async def _set_archived(
    job_id: int,
    session: AsyncSession,
    user_id: UUID | str,
    *,
    archived: bool,
) -> dict[str, str]:
    """Flip per-user ``is_archived`` for ``(user_id, job_id)``; 404 when no listing.

    MT-600: ``is_archived`` is a per-user property — flipping it on
    ``job_listings`` would hide the row for every tenant. We UPSERT
    into ``job_scores`` instead so the caller only mutates their own
    view. Shared helper so ``/archive`` and ``/unarchive`` stay
    identical apart from the literal flag. Invalidates both list- and
    stats-caches since the default list excludes archived rows.

    MT-584: ``user_id`` is now ``UUID | str`` — callers pass the python
    UUID so the bind value is shipped as ``uuid`` and the planner picks
    ``ix_job_scores_user_id`` directly. Cache invalidation still keys
    on the str form for backward compat with the existing cache shape.
    """
    listing = await session.execute(
        text("SELECT 1 FROM job_listings WHERE id = :id"),
        {"id": job_id},
    )
    if listing.scalar() is None:
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")
    await session.execute(
        text(
            """
            INSERT INTO job_scores (
                user_id, job_id, is_archived, created_at, updated_at
            )
            VALUES (
                :user_id, :id, :archived,
                (now() AT TIME ZONE 'UTC'),
                (now() AT TIME ZONE 'UTC')
            )
            ON CONFLICT (user_id, job_id) DO UPDATE
                SET is_archived = EXCLUDED.is_archived,
                    updated_at = (now() AT TIME ZONE 'UTC')
            """,
        ),
        {"user_id": user_id, "id": job_id, "archived": archived},
    )
    await session.commit()
    # MT-515: only the actor's cached pages went stale.
    _user_invalidate(str(user_id))
    return {"status": "ok", "is_archived": "true" if archived else "false"}


@router.post("/{job_id}/archive")
async def archive_job(
    job_id: int,
    session: Annotated[AsyncSession, DBDep],
    current_user: CurrentUser,
) -> dict[str, str]:
    """Flip per-user ``is_archived=TRUE`` for ``(caller, job_id)``."""
    return await _set_archived(
        job_id,
        session,
        current_user.id,
        archived=True,  # MT-584: UUID bind.
    )


@router.post("/{job_id}/unarchive")
async def unarchive_job(
    job_id: int,
    session: Annotated[AsyncSession, DBDep],
    current_user: CurrentUser,
) -> dict[str, str]:
    """Flip per-user ``is_archived=FALSE`` for ``(caller, job_id)``."""
    return await _set_archived(
        job_id,
        session,
        current_user.id,
        archived=False,  # MT-584: UUID bind.
    )


@router.post("/{job_id}/blacklist-company")
async def blacklist_company_from_job(
    job_id: int,
    session: Annotated[AsyncSession, DBDep],
    admin: CurrentUser,
    _admin_gate: Annotated[Any, Depends(require_admin)],
) -> dict[str, object]:
    """Add the job's company to the blacklist and archive matches per-user.

    MT-585: prior shape did a corpus-wide ``UPDATE job_listings SET
    is_archived = TRUE`` which leaked the calling admin's intent into
    every other tenant's view (``job_listings`` is the shared corpus
    and is intentionally NOT in the user-scoped RLS list — see
    ``2026_04_25_0013_rls_policies.py``). Now the retroactive archive
    UPSERTS into ``job_scores`` scoped to the calling admin's user_id;
    other tenants keep seeing the company until their own admin
    blacklists it (or, eventually, the per-user blacklist surface
    lands and fans out).

    MT-600 + MT-585: kept admin-gated — the ``settings.toml`` write
    via :meth:`Stoplists.add_company` is process-global by design (no
    per-tenant settings yet), so a non-admin caller could otherwise
    poison the corpus for the entire fleet on the next ingest cycle.

    MT-585 transaction shape: ``Stoplists.add_company`` (TOML write),
    the per-user archive UPSERT, and the ``admin_audit`` row all live
    inside one explicit ``lock_scope`` block so a failure on any leg
    rolls back the others. Pre-fix the TOML write happened AFTER the
    SQL UPDATE — a partial success left rows archived but the
    blacklist not persisted; the next ingest re-imported the company.
    """
    from core.admin.audit import write_audit  # local: avoid cycle
    from core.db.engine import lock_scope  # local: keep deps flat
    from core.filters.stoplists import Stoplists  # local: flat deps

    # Resolve the company name from the target row.
    row = await session.execute(
        text("SELECT company_title FROM job_listings WHERE id = :id"),
        {"id": job_id},
    )
    record = row.mappings().first()
    if record is None:
        raise HTTPException(status_code=404, detail="job not found")
    company = (record.get("company_title") or "").strip()
    if not company:
        raise HTTPException(
            status_code=400,
            detail="row has no company_title; cannot blacklist",
        )

    # MT-585: bracket TOML + UPSERT + audit in one txn. ``lock_scope``
    # keeps the boundary explicit even under engine AUTOCOMMIT (pgbouncer
    # pooler) so a failure on the audit row rolls back the archive.
    async with lock_scope(session):
        # MT-585: per-user archive — UPSERT into ``job_scores`` scoped
        # to the caller's user_id. The list/stats/facets queries already
        # OR ``COALESCE(js.is_archived, FALSE)`` with ``jl.is_archived``,
        # so the rows disappear from THIS admin's Open queue without
        # mutating any other tenant's view.
        archive_res = await session.execute(
            text(
                """
                INSERT INTO job_scores (
                    user_id, job_id, is_archived,
                    user_action, user_action_ts,
                    created_at, updated_at
                )
                SELECT :uid, jl.id, TRUE,
                       'skipped', (now() AT TIME ZONE 'UTC'),
                       (now() AT TIME ZONE 'UTC'),
                       (now() AT TIME ZONE 'UTC')
                  FROM job_listings jl
                 WHERE LOWER(TRIM(jl.company_title)) =
                       LOWER(TRIM(:c))
                ON CONFLICT (user_id, job_id) DO UPDATE
                    SET is_archived = TRUE,
                        user_action = COALESCE(
                            job_scores.user_action, EXCLUDED.user_action),
                        user_action_ts = COALESCE(
                            job_scores.user_action_ts,
                            EXCLUDED.user_action_ts),
                        updated_at = (now() AT TIME ZONE 'UTC')
                """,
            ),
            {"uid": str(admin.id), "c": company},
        )
        affected = int(archive_res.rowcount or 0)

        # Append to settings.toml (no-op if already present). Inside
        # the txn so an audit-row failure rolls back everything; the
        # TOML side is best-effort idempotent (re-running the route
        # is safe).
        added = Stoplists.add_company(company)

        # Audit trail (MT-585 acceptance). ``required=True`` so a
        # failed insert raises and rolls back the archive UPSERT.
        await write_audit(
            session,
            actor_user_id=str(admin.id),
            actor_email=getattr(admin, "email", None),
            action="blacklist_company",
            target=company,
            payload={
                "affected_rows": affected,
                "added_to_global_blacklist": bool(added),
                "trigger_job_id": int(job_id),
            },
            required=True,
        )

    # MT-515: only the actor's cached pages went stale. The blacklist
    # itself is process-global (settings.toml), but the retroactive
    # archive UPSERT is per-(admin, job) — no other tenant's pages
    # changed, so flushing them was an unnecessary fleet-wide eviction.
    _user_invalidate(str(admin.id))
    return {
        "status": "ok",
        "company": company,
        "added_to_blacklist": added,
        "archived_rows": affected,
    }
