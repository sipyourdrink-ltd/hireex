"""Pydantic request/response schemas for the HireEx API.

The ``JobRow`` schema composes the LLM-output fields defined in
``core.scoring.schemas.JobScore`` (axis values) with row-identity fields
from ``core.db.models.JobListing``. Scoring-axis field definitions are
reused rather than redeclared so drift between the two files is
structurally prevented.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------


class JobRow(BaseModel):
    """Row shape returned by ``GET /jobs`` and ``GET /jobs/{id}``.

    Fields track the ``job_listings`` columns that the Next.js dashboard
    (ticket 240) renders. ``final_score`` is the column the UI sorts on;
    at the SQL level it is aliased from ``unified_score`` (see
    ``core.scoring.formulas.apply_scoring_formula``).
    """

    # identity / meta
    id: int
    role_title: str
    company_title: str
    role_location: str | None = None
    work_type: str | None = None
    salary: str | None = None
    url: str | None = None
    source: str | None = None
    posting_date: datetime | None = None
    # Ingest-time observation timestamp. Fallback anchor for the freshness
    # bonus when the source row does not carry a ``posting_date``
    # (JobSpy / RSS adapters typically omit it).
    collection_date: datetime | None = None

    # legacy 1-99 axes (populated by T220 scorer)
    match_score: int | None = None
    penalty_score: int | None = None
    risk_score: int | None = None
    friction_score: int | None = None
    final_score: float | None = None

    # Compute-on-read freshness layer (2026-04-23). ``freshness_bonus`` is
    # a 0-5 pt decay-curve computed at SELECT time from
    # COALESCE(posting_date, first_seen, collection_date) with a 30-day
    # half-life — never persisted. ``final_score_adjusted`` is
    # ``COALESCE(unified_score, 0) + freshness_bonus``. The raw
    # ``unified_score`` column stays untouched so scorer output is never
    # corrupted; the UI opts into the adjusted sort explicitly.
    freshness_bonus: float | None = None
    final_score_adjusted: float | None = None

    # v2 0-10 axes (T200 migration). Columns are DOUBLE PRECISION on the DB
    # side after the 2026-04-22 float-axes migration; scorer emits decimals
    # (e.g. 9.5), so the schema must accept floats. Keeping as ``int`` caused
    # Pydantic to reject every scored row with ``int_from_float``.
    role_fit: float | None = None
    stack_match: float | None = None
    ai_depth: float | None = None
    salary_potential: float | None = None
    growth: float | None = None

    # LLM narrative
    reasoning: str | None = None
    tailoring_hint: str | None = None

    # MT-311 — one-sentence summary keyed to the strongest match signal.
    # The score drawer renders this in attributed agent voice; legacy
    # rows fall back to the first sentence of ``reasoning``.
    reasoning_summary: str | None = None

    # MT-318 — structured CV ↔ JD evidence pairs. Persisted as JSONB on
    # ``job_scores``; surfaced verbatim so the drawer can render the
    # "What we matched" block without an extra round-trip. Three lists:
    # ``matched`` (résumé ↔ JD), ``missing`` (JD asks, résumé doesn't
    # list), ``bonus`` (résumé exceeds JD ask). Null on legacy rows;
    # the drawer hides the block when ``matched`` is empty.
    match_evidence: dict[str, Any] | None = None

    # MT-317 — closed-enum tag explaining why the platform pre-filtered
    # this row. The drawer swaps in the polite "Filtered for you, not
    # by you." empty-state when set; null on every non-rejected row.
    dealbreaker_reason: (
        Literal[
            "visa",
            "location",
            "comp_floor",
            "il_only",
            "other",
        ]
        | None
    ) = None

    # user action tracking (T200 migration, widened in M1 2026-04-22)
    user_action: (
        Literal["applied", "skipped", "next", "interview", "offer", "rejected"] | None
    ) = None
    user_action_ts: datetime | None = None
    user_action_reason: str | None = None

    # Soft-delete flag (M2 2026-04-22 #60). False for legacy rows that
    # predate the migration — the column is NOT NULL default FALSE at the
    # DB layer so reads always bind a concrete bool.
    is_archived: bool = False

    # Semantic-dedup linkage (T-411). ``duplicate_of`` points at the
    # canonical row when the ingest-time near-duplicate detector fired;
    # ``semantic_sim`` is the cosine similarity (0..1) against that row;
    # ``score_reused_from`` records the row whose LLM score was copied
    # into this listing. All three are None for rows that predate the
    # 2026-04-22 migration and for newly-ingested unique rows.
    duplicate_of: int | None = None
    semantic_sim: float | None = None
    score_reused_from: int | None = None

    # MT-802 — when the URL-verification flow last confirmed the
    # posting is still live. Drives the /today freshness chip ("verified
    # Nh ago" / "may be closed"). NULL on legacy rows that haven't yet
    # been swept by ``flows.verify_jobs.verify_jobs``; the chip falls
    # back to "verifying" in that case. UI implementation lives in
    # MT-801 — the API only surfaces the data here.
    last_verified_ts: datetime | None = None


class JobListResponse(BaseModel):
    items: list[JobRow]
    total: int
    cached: bool = False


class JobActionRequest(BaseModel):
    """Body for ``POST /jobs/{id}/action``.

    MT-607: ``reason`` is bounded at 500 characters so a prompt-injection
    payload smuggled through the action surface cannot bloat the
    ``user_action_reason`` column or sneak unbounded text into a
    downstream scoring prompt. Matches the cap on
    ``api/routes/admin/users._AdminAuditOnly.note``.
    """

    action: Literal[
        "applied",
        "skipped",
        "next",
        "interview",
        "offer",
        "rejected",
    ]
    reason: str | None = Field(default=None, max_length=500)


class BulkJobActionRequest(BaseModel):
    """Body for ``POST /jobs/bulk/action``: same shape as the single-row
    variant but with ``ids`` replacing the path parameter. Capped at 500
    so a fat-fingered "select all" can't blow up the WHERE IN clause.

    MT-607: ``reason`` shares the 500-char cap with the single-row
    variant — multiplied by 500 rows the legacy unbounded path could
    write hundreds of megabytes of TOAST per request.
    """

    ids: list[int] = Field(..., min_length=1, max_length=500)
    action: Literal[
        "applied",
        "skipped",
        "next",
        "interview",
        "offer",
        "rejected",
    ]
    reason: str | None = Field(default=None, max_length=500)


class BulkArchiveRequest(BaseModel):
    """Body for ``POST /jobs/bulk/archive``: just an id list, same 500 cap."""

    ids: list[int] = Field(..., min_length=1, max_length=500)


class BulkAcceptedResponse(BaseModel):
    """Shared response shape for bulk mutations — mirrors ``RescoreResponse``
    and the shape the web client expects (``{accepted: N}``)."""

    accepted: int


class JobBucketCounts(BaseModel):
    """Counts bucketed by ``unified_score``. See ``score-bucket-chart`` for colors."""

    applied: int = 0  # >= 86
    next: int = 0  # 70..85
    maybe: int = 0  # 50..69
    skip: int = 0  # < 50


class JobDayCount(BaseModel):
    date: str  # ISO date (YYYY-MM-DD)
    count: int


class JobStats(BaseModel):
    """Aggregated job counts for the hiring-funnel widget (``GET /jobs/stats``).

    Counts honor the same non-action filter set as ``list_jobs``
    (min_score, remote_only, work_types, posted_after, companies,
    is_archived). The ``action`` filter is intentionally dropped so
    funnel counts show progression, not intersection with the current
    tab. ``by_day`` is the last 14 days of ``first_seen`` (falling back
    to ``collection_date`` when absent).
    """

    total: int
    scored: int
    applied: int
    skipped: int
    # v2 extended metrics (2026-04-22): "dashboard strip" of 10 cards.
    active: int = 0  # open triage queue: user_action IS NULL, not archived
    found_today: int = 0  # ingested since date_trunc('day', now())
    scored_today: int = 0  # got a unified_score during today (UTC)
    # applied today (UTC), excluding archived — see /jobs/stats SQL.
    applied_today: int = 0
    avg_unified: float | None = None  # mean unified_score, 0-100
    avg_match: float | None = None  # mean match_score, 0-100
    avg_role_fit: float | None = None  # mean role_fit axis, 0-10
    by_bucket: JobBucketCounts
    by_day: list[JobDayCount]
    # Semantic-dedup telemetry (T-414). ``dedup_hit_rate`` is the
    # fraction of ingest-time semantic lookups that reused an existing
    # score (0..1); ``tokens_saved_est`` is the cumulative count of
    # prompt+completion tokens skipped by score-reuse. Both are 0 when
    # the semantic-dedup pipeline is disabled or has never fired.
    dedup_hit_rate: float = 0.0
    tokens_saved_est: int = 0
    cached: bool = False


class FacetCount(BaseModel):
    """Single facet bucket with a display name and a row count."""

    name: str
    count: int


class JobActionFacetCounts(BaseModel):
    """Per-action counts for the facet popover. Zero for missing states.

    Must mirror the widened ``user_action`` domain on :class:`JobRow` —
    ``rejected`` was added in M1 2026-04-22 and was missing here, so the
    facet popover silently dropped those rows and totals failed to sum to
    ``jobs.total`` when rejected rows were present.
    """

    applied: int = 0
    skipped: int = 0
    next: int = 0
    interview: int = 0
    offer: int = 0
    rejected: int = 0
    none: int = 0


class JobFacets(BaseModel):
    """Cheap facet counts for the /jobs filter popover.

    ``work_type`` is a dense map (every enum value including zeros so the
    UI can render a stable checkbox list). ``company`` and ``country``
    are top-30 by count. ``action`` is a dense map matching the widened
    user_action domain. Only ``posted_after`` filters the aggregates so
    facet counts stay independent of the table's current filter set.
    """

    work_type: dict[str, int]
    company: list[FacetCount]
    country: list[FacetCount]
    source: list[FacetCount] = []
    action: JobActionFacetCounts
    cached: bool = False


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------


class SettingsPayload(BaseModel):
    """Writable user settings mirrored in ``config/user_settings.json``.

    ``backend`` is a ``Literal`` today; the CLI-agent backend exists as a
    stub in ``core/llm/backends/cli_agent.py`` but is not selectable in v1.

    Optional fields (``openrouter_api_key``, ``linkedin_username``,
    ``linkedin_password``, ``prefilter_model``) let a fresh install be
    fully configured from the web UI — no ``.env`` edit required.
    When set, they override any equivalent environment variable.
    """

    backend: Literal["openrouter"] = "openrouter"
    model_default: str
    model_fallback: str
    base_url: str
    prefilter_model: str | None = None
    openrouter_api_key: str | None = None
    linkedin_username: str | None = None
    linkedin_password: str | None = None
    # Optional Tavily key — when set, the discovery agent uses Tavily
    # for web-search (fire_query channel=web), HTML extraction
    # (extraction-cascade Path D fallback), and domain crawl / sitemap
    # map on careers pages. None (default) = the agent runs without
    # any web enrichment; LinkedIn + ATS paths still work unchanged.
    tavily_api_key: str | None = None
    # Per-provider on/off map. Keys = ``source_name`` of registered
    # adapters. Missing keys fall back to the registry defaults.
    source_enabled: dict[str, bool] | None = None
    # Semantic-dedup tuning (T-414). ``None`` means "inherit the code
    # defaults" (0.95 / 0.85 in ``core/semantic``) — saving the sliders
    # writes concrete floats that override the defaults.
    dedup_cosine_threshold: float | None = None
    dedup_similar_threshold: float | None = None
    # Auto-pipeline toggle — when True, the api supervisor periodically
    # starts ingest + score cycles; when False (default), the operator
    # explicitly clicks Start on /ingest and /score. ``None`` means
    # "fall back to the HIREEX_AUTO_PIPELINE env var" (itself default
    # False). See ``api/supervisor.is_enabled``.
    auto_pipeline: bool | None = None


# ---------------------------------------------------------------------------
# prompts
# ---------------------------------------------------------------------------


class PromptPayload(BaseModel):
    content: str = Field(..., min_length=1)


# ---------------------------------------------------------------------------
# rescore
# ---------------------------------------------------------------------------


class RescoreRequest(BaseModel):
    ids: list[int] = Field(..., min_length=1, max_length=200)
    model_override: str | None = None


class RescoreResponse(BaseModel):
    accepted: int
    flow_run_id: str | None = None


# ---------------------------------------------------------------------------
# agent (A-16)
# ---------------------------------------------------------------------------
#
# Response shapes for the ``/agent/*`` routes. The pure-domain DTOs
# (:class:`core.agents.schemas.CompanyDTO` / ``SignalDTO`` / ``JobPostingDTO``
# / ``QueryDTO`` / ``ProbeDTO``) are reused verbatim as item payloads — only
# the list-wrappers and the coordinator-process-state types land here so the
# API surface stays thin and the DTO definitions do not drift.


class AgentTickReport(BaseModel):
    """Pydantic mirror of :class:`core.agents.coordinator.TickReport`.

    The coordinator returns a ``@dataclass(slots=True)`` — which FastAPI
    cannot serialise directly. This model is the HTTP-facing shape; the
    ``last_tick_report`` field on :class:`AgentStatus` uses it.
    """

    tick_id: str
    started_at: datetime
    ended_at: datetime
    tasks_completed: int = 0
    new_postings: int = 0
    verified_postings: int = 0
    closed_postings: int = 0
    signals_consumed: int = 0
    tokens_spent: int = 0
    http_calls: int = 0
    stopped_reason: str = "normal"


class AgentStatus(BaseModel):
    """Process-state snapshot returned by ``GET /agent/status``.

    MT-954: ``last_activity_at`` is the wall-clock UTC timestamp of the
    most recent ``agent_runs`` row for the calling user (any registry,
    any status). The user-facing ``AgentRunVisualizer`` uses it to
    decide whether to keep cycling the casino-loop tiles or honesty-
    collapse to a "last activity" line — gate sits at 24 h. The field
    is APPEND-ONLY for the existing schema: older clients ignore it,
    newer clients fall back to ``last_tick_ts`` when ``None``.
    """

    running: bool
    paused: bool = False
    mode: Literal["daemon", "session"] | None = None
    run_id: str | None = None
    started_at: datetime | None = None
    last_tick_ts: datetime | None = None
    last_tick_report: AgentTickReport | None = None
    priority_queue_length: int = 0
    companies_tracked: int = 0
    companies_dormant: int = 0
    last_activity_at: datetime | None = None


class CompanyListResponse(BaseModel):
    """Paginated list wrapper for ``GET /agent/companies``."""

    items: list[dict]  # CompanyDTO payloads serialised via model_dump(mode="json")
    total: int


class CompanyDetailResponse(BaseModel):
    """``GET /agent/companies/{id}`` — the company plus recent postings."""

    company: dict
    recent_postings: list[dict]


class SignalListResponse(BaseModel):
    items: list[dict]
    total: int


class QueryListResponse(BaseModel):
    """Paginated list wrapper for ``GET /agent/queries``.

    ``next_cursor`` is the ``(fired_ts, id)`` tuple serialised as an
    opaque URL-safe token; the UI feeds it back via ``?cursor=``. ``None``
    when the page is the last one. Optional to keep the legacy
    ``{items, total}`` shape backwards-compatible with older clients.
    """

    items: list[dict]
    total: int
    next_cursor: str | None = None


class ProbeListResponse(BaseModel):
    """Paginated list wrapper for ``GET /agent/probes``.

    ``next_cursor`` follows the same ``(ts, id)`` encoding as queries.
    """

    items: list[dict]
    total: int
    next_cursor: str | None = None


class JobPostingListResponse(BaseModel):
    items: list[dict]
    total: int


class AgentFacetsResponse(BaseModel):
    """Distinct-value buckets for the filter-row dropdowns.

    ``GET /agent/queries/facets`` populates ``channels`` + ``intents``;
    ``GET /agent/probes/facets`` populates ``kinds`` + ``models`` +
    ``verdicts``. Every list is capped at 100 entries — enough to cover
    the enum-bounded channels and the handful of model IDs we ever see
    while preventing a runaway SELECT DISTINCT from walking a million
    rows. Missing/empty lists are returned as ``[]``, never ``null``.
    """

    channels: list[str] = Field(default_factory=list)
    intents: list[str] = Field(default_factory=list)
    kinds: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)
    verdicts: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# stats aggregate (T-504)
# ---------------------------------------------------------------------------
#
# Composite response for ``GET /stats/aggregate`` — powers the homepage
# narrative block + the seven-chart ``/stats`` page. Each sub-model is a
# direct one-to-one projection of a SQL aggregate (``CASE WHEN`` / ``GROUP
# BY`` / ``width_bucket``); keeping the shape flat and concrete means the
# frontend can pass each block straight into a Recharts series without an
# intermediate adapter.


class StatsHeadline(BaseModel):
    """Today's headline counters for the narrative block.

    ``delta_vs_yesterday`` is ``worth_today - worth_yesterday`` where
    "worth" is rows scored today with ``unified_score >= threshold`` (70).
    """

    worth_today: int
    delta_vs_yesterday: int
    scored_today: int
    threshold: int = 70


class StatsWeekSummary(BaseModel):
    """Last-7-day reviewed / applied / conversion (applied ÷ reviewed)."""

    reviewed: int
    applied: int
    conversion: float  # 0.0 .. 1.0, 4 dp


class ScoreBin(BaseModel):
    """Single 10-wide histogram bucket: ``bin="0-9"``, ``count=3``."""

    bin: str
    count: int


class TierOverTimePoint(BaseModel):
    """One day of stacked tier counts for the daily-bars chart."""

    date: str  # ISO date
    applied: int
    next: int
    maybe: int
    skip: int


class FunnelStep(BaseModel):
    """One step of the ``Fetched → … → Offer`` funnel."""

    step: str
    count: int


class ConversionPoint(BaseModel):
    """One day of applied-to-scored ratio for the conversion-trend line."""

    date: str
    scored: int
    applied: int
    conversion: float | None = None


class HeatmapCell(BaseModel):
    """Single cell of the 7 x 24 day-of-week x hour-of-day arrivals grid."""

    dow: int  # 0..6 (Sunday = 0, Postgres EXTRACT(dow) convention)
    hour: int  # 0..23
    count: int


class AxisDistribution(BaseModel):
    """One 0-10 bucket of an axis distribution (role_fit, stack_match, ...)."""

    bucket: int  # 0..10
    count: int


class CostPoint(BaseModel):
    """One day of scoring cost in USD — empty list when telemetry absent."""

    date: str
    usd: float


class StatsAggregateResponse(BaseModel):
    """Composite response for ``GET /stats/aggregate?window=...``.

    Surface:
      * ``window`` + ``range_from`` / ``range_to`` so the UI can render a
        date-range indicator without re-deriving it client-side.
      * ``headline`` + ``week`` — homepage narrative block. Always today /
        last-7-day anchored regardless of ``window``.
      * ``score_hist`` — ten 10-wide bins for the score-distribution chart.
      * ``tier_over_time`` — daily tier mix for the 30-day stacked area.
      * ``funnel`` — seven-step funnel counts.
      * ``conversion_trend`` — daily applied-to-scored ratio, 30 days.
      * ``hour_heatmap`` — sparse list of ``{dow, hour, count}`` cells.
      * ``axis_distributions`` — per-axis {0..10} histograms, one per axis.
      * ``cost_trend`` — daily USD spend; ``[]`` when telemetry not wired.
    """

    window: str
    generated_at: str
    range_from: str | None = None
    range_to: str
    headline: StatsHeadline
    week: StatsWeekSummary
    score_hist: list[ScoreBin]
    tier_over_time: list[TierOverTimePoint]
    funnel: list[FunnelStep]
    conversion_trend: list[ConversionPoint]
    hour_heatmap: list[HeatmapCell]
    axis_distributions: dict[str, list[AxisDistribution]]
    cost_trend: list[CostPoint]
    cached: bool = False
