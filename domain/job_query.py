"""Allowlisted job-list query compiler and read DTOs.

Every user value reaches PostgreSQL as a bound parameter. Text search is a
literal, case-insensitive substring match: SQLAlchemy's ``icontains`` with
``autoescape`` emits ``ILIKE '%' || :param || '%' ESCAPE '/'``, so ``%`` and
``_`` in a search term are escaped instead of acting as wildcards and no user
string is ever concatenated into SQL.

The shared posting corpus is read through ``job_postings`` with the caller's
row-level-security identity; the per-user pivot is the left join to
``user_job_states`` restricted to that same user, defaulting to ``open`` and not
archived when no state row exists. Blocked companies are a per-request filter and
never mutate the corpus or another user's view.

Scoring is read from the caller's own ``job_scores`` row through the same
per-user left join used for the action pivot. A posting with no score projects a
SQL ``NULL``: it is never zero. Score filters therefore match only scored rows,
score aggregates count only non-null scores and return ``None`` when nothing is
scored, and ``adjusted``/``raw`` order by the real score descending (or ascending
when requested) with unscored rows last and posting id ascending as the
deterministic tie-break. The default sort is the adjusted fit.

``direction`` applies to ``posted``, ``adjusted``, and ``raw``; omitting it keeps
the descending default, and ``recent`` stays the unchanged collected-at order.
The adjusted/raw neighbour seek is derived from the same score expression as
``_order_by`` so list and detail neighbour ordering cannot drift apart.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import and_, column, func, not_, or_, select, table, text, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.tables.discovery import DiscoveryRunRow, RunEventRow, RunNotFound, RunPostingRow
from app.tables.jobs import (
    JobDuplicateLinkRow,
    JobicyStatusRow,
    JobPostingRow,
    PostingClosureRow,
    UserJobStateRow,
)
from app.tables.scoring import JobScoreRow
from domain.job_card import (
    Observation,
    job_fingerprint,
    listing_observations,
    observation_fingerprint,
    public_link,
    resolve,
)
from domain.jobs import JobAction, WorkType
from domain.remoteok import POSTING_PATTERN
from domain.run_state import RunStatus
from domain.sources.removed import removal_list

JobSort = Literal["recent", "posted", "adjusted", "raw"]
SortDirection = Literal["asc", "desc"]

JOB_SORTS: tuple[JobSort, ...] = ("recent", "posted", "adjusted", "raw")
JOB_DIRECTIONS: tuple[SortDirection, ...] = ("asc", "desc")
DEFAULT_SORT: JobSort = "adjusted"
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
MAX_PAGE = 10000
MAX_FACET_VALUES = 50
MAX_SEARCH_LENGTH = 200

_WHITESPACE = " \t\r\n\f\v"
_JOBS = JobPostingRow.__table__
_STATES = UserJobStateRow.__table__
_DUPLICATES = JobDuplicateLinkRow.__table__
_SCORES = JobScoreRow.__table__
_MEMBERS = RunPostingRow.__table__
_BOARDS = table("posting_boards", column("posting_id"), column("board"))


def _is_control(character: str) -> bool:
    code = ord(character)
    return code < 32 or 127 <= code <= 159


def _clean_text(value: object, name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    if any(_is_control(character) for character in value):
        raise ValueError(f"{name} must not contain control characters")
    text = unicodedata.normalize("NFKC", value).strip(_WHITESPACE)
    return text or None


def _collapsed(value: str) -> str:
    text = unicodedata.normalize("NFKC", value)
    return " ".join(text.split())


def _blocked_keys(value: object) -> tuple[str, ...]:
    """Bounded blocked-company keys approximating settings-store semantics.

    The settings store compares NFKC, whitespace-collapsed, casefolded names.
    PostgreSQL has no casefold function and its ``lower`` mapping differs for
    some code points (for example ``İ``), so each entry contributes three
    whitespace-collapsed NFKC forms: the original, its casefold key, and its
    lowercased form. The query compares both the original and lowercased stored
    company against this set. Blocking the stored spelling works for
    case-insensitive ASCII, multi-space values and exact non-ASCII spellings;
    hand-typed transliterations such as ``STRASSE`` for ``Straße`` remain a
    documented limitation because PostgreSQL has no full Unicode casefold.
    """

    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValueError("blocked companies must be a sequence of strings")
    keys: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            raise ValueError("blocked company must be a string")
        collapsed = _collapsed(entry)
        if not collapsed:
            continue
        for key in (collapsed, collapsed.casefold(), collapsed.lower()):
            if key and key not in keys:
                keys.append(key)
    return tuple(keys)


def _in_range(
    start: datetime | None, end: datetime | None, name: str
) -> tuple[datetime | None, datetime | None]:
    if start is None or end is None:
        return start, end
    try:
        inverted = start > end
    except TypeError:
        raise ValueError(f"{name} bounds must use the same timezone") from None
    if inverted:
        raise ValueError(f"{name} start must not be after its end")
    return start, end


class JobFilter(BaseModel):
    """One validated, bounded job-list query.

    ``blocked_companies`` is not a public query parameter: the route fills it
    from the caller's own settings for each request.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    q: str | None = Field(default=None, max_length=MAX_SEARCH_LENGTH)
    role: str | None = Field(default=None, max_length=MAX_SEARCH_LENGTH)
    company: str | None = Field(default=None, max_length=MAX_SEARCH_LENGTH)
    company_exact: str | None = Field(default=None, max_length=MAX_SEARCH_LENGTH)
    source: str | None = Field(default=None, max_length=64)
    work_type: WorkType | None = None
    location: str | None = Field(default=None, max_length=MAX_SEARCH_LENGTH)
    posted_from: datetime | None = None
    posted_to: datetime | None = None
    collected_from: datetime | None = None
    collected_to: datetime | None = None
    action: JobAction | None = None
    archived: bool | None = None
    closed: bool | None = None
    min_score: float | None = Field(default=None, allow_inf_nan=False)
    max_score: float | None = Field(default=None, allow_inf_nan=False)
    sort: JobSort = DEFAULT_SORT
    direction: SortDirection | None = None
    page: int = Field(default=1, ge=1, le=MAX_PAGE)
    page_size: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)
    blocked_companies: tuple[str, ...] = ()

    @field_validator("q", "role", "company", "source", "location", mode="before")
    @classmethod
    def _text(cls, value: object, info: Any) -> str | None:
        return _clean_text(value, info.field_name)

    @field_validator("company_exact", mode="before")
    @classmethod
    def _employer(cls, value: object) -> str | None:
        if value is None:
            return None
        cleaned = _clean_text(value, "company_exact")
        if not cleaned:
            raise ValueError("company_exact must name an employer")
        return _collapsed(cleaned)

    @field_validator("blocked_companies", mode="before")
    @classmethod
    def _blocked(cls, value: object) -> tuple[str, ...]:
        return _blocked_keys(value)

    @model_validator(mode="after")
    def _ordered_bounds(self) -> JobFilter:
        if self.direction is not None and self.sort == "recent":
            raise ValueError(
                "direction applies only to posted, adjusted, or raw sort"
            )
        if (
            self.min_score is not None
            and self.max_score is not None
            and self.min_score > self.max_score
        ):
            raise ValueError("min_score must not exceed max_score")
        _in_range(self.posted_from, self.posted_to, "posted date range")
        _in_range(self.collected_from, self.collected_to, "collected date range")
        return self

    def with_blocked(self, blocked_companies: Sequence[str]) -> JobFilter:
        return self.model_copy(
            update={"blocked_companies": _blocked_keys(list(blocked_companies))}
        )

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


class DuplicateInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    duplicate_of: UUID
    similarity: float


class JobItem(BaseModel):
    """One posting with the caller's pivot state and honest null score."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    url: str
    attribution: str
    source: str
    source_job_id: str | None
    title: str
    company: str
    location: str | None
    work_type: WorkType | None
    salary_min: Decimal | None
    salary_max: Decimal | None
    salary_currency: str | None
    salary_period: str | None
    keywords: list[str]
    description: str
    posted_at: datetime | None
    collected_at: datetime
    first_seen_at: datetime
    last_seen_at: datetime
    action: JobAction
    archived: bool
    score: float | None
    raw_score: float | None
    score_origin: Literal["unscored", "saved", "reused"] = "unscored"
    score_updated_at: datetime | None = None
    run_observed_at: datetime | None = None
    duplicate: DuplicateInfo | None
    closed: bool = False


RunResultState = Literal[
    "automation_disabled",
    "queued",
    "active",
    "stalled",
    "partial",
    "paused",
    "failed",
    "stopped_by_user",
    "limit_reached",
    "empty",
    "ok",
    "untracked",
]


class RunResults(BaseModel):
    id: UUID
    status: RunStatus
    state: RunResultState
    automation_enabled: bool
    membership_tracked: bool
    observed_count: int
    has_failures: bool
    heartbeat_at: datetime | None
    lease_expires_at: datetime | None


class JobPage(BaseModel):
    state: RunResultState
    scope: Literal["saved", "run"] = "saved"
    run: RunResults | None = None
    items: list[JobItem]
    total: int
    page: int
    page_size: int
    has_next: bool


class JobEvaluation(BaseModel):
    """The caller's structured scoring evaluation for one posting."""

    model_config = ConfigDict(frozen=True)

    posting_id: UUID
    score: float
    raw_score: float
    model_fit: float
    freshness: float
    criteria: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    missing_requirements: list[str]
    reasoning: str
    tailoring: str
    model: str
    provider: str
    profile_version: int
    formula_version: int = 1
    assessment: dict[str, float] = Field(default_factory=dict)
    haircut_multiplier: float | None = None
    age_multiplier: float | None = None
    tier: str | None = None
    recommendation: str | None = None
    updated_at: datetime


class JobDetail(BaseModel):
    item: JobItem
    previous_id: UUID | None
    next_id: UUID | None
    observations: list[Observation] = Field(default_factory=list)
    public_check: dict[str, Any] | None = None
    evaluation: JobEvaluation | None = None


class FacetCount(BaseModel):
    value: str | None
    count: int


class JobFacets(BaseModel):
    total: int
    sources: list[FacetCount]
    work_types: list[FacetCount]
    locations: list[FacetCount]
    actions: list[FacetCount]
    truncated: list[str] = Field(default_factory=list)


class JobStats(BaseModel):
    total: int
    scored: int
    min_score: float | None
    max_score: float | None
    avg_score: float | None


class JobDigest(BaseModel):
    items: list[JobItem]
    total: int


def _score_expression() -> Any:
    """The caller's adjusted score; NULL when the posting is unscored."""

    return _SCORES.c.score


def _raw_score_expression() -> Any:
    """The caller's raw model-fit score; NULL when the posting is unscored."""

    return _SCORES.c.raw_score


def _action_expression() -> Any:
    return func.coalesce(_STATES.c.action, "open")


def _archived_expression() -> Any:
    return func.coalesce(_STATES.c.archived, False)


def _from_clause(user_id: UUID, run_id: UUID | None = None) -> Any:
    joined = (
        _JOBS.outerjoin(
            _STATES,
            and_(_STATES.c.posting_id == _JOBS.c.id, _STATES.c.user_id == user_id),
        )
        .outerjoin(
            _SCORES,
            and_(_SCORES.c.posting_id == _JOBS.c.id, _SCORES.c.user_id == user_id),
        )
        .outerjoin(_DUPLICATES, _DUPLICATES.c.posting_id == _JOBS.c.id)
    )
    if run_id is not None:
        joined = joined.join(
            _MEMBERS,
            and_(
                _MEMBERS.c.user_id == user_id,
                _MEMBERS.c.run_id == run_id,
                _MEMBERS.c.posting_id == _JOBS.c.id,
            ),
        )
    return joined


def removal_conditions(columns: Any) -> list[Any]:
    """Keep postings of removed employers and feeds out of reads of ``job_postings``.

    ``columns`` is the ORM class or table columns carrying ``id``, ``source``,
    ``company`` and ``url``. A copy on another board that names the removed
    board as its original counts too.
    """

    removed = removal_list()
    if not removed:
        return []
    company = func.lower(func.regexp_replace(columns.company, r"[^[:alnum:]]+", "", "g"))
    conditions: list[Any] = [
        not_(and_(columns.source == source, company.in_(keys)))
        for source, keys in removed.company_keys().items()
    ]
    feeds = sorted(source for source, slug in removed.entries if slug == "*")
    if feeds:
        conditions.append(columns.source.not_in(feeds))
    pattern = removed.url_pattern()
    if pattern is not None:
        conditions.append(not_(columns.url.regexp_match(pattern, flags="i")))
        conditions.append(
            not_(
                select(_BOARDS.c.posting_id)
                .where(
                    _BOARDS.c.posting_id == columns.id,
                    _BOARDS.c.board.in_(sorted(f"{src}:{slug}" for src, slug in removed.entries)),
                )
                .exists()
            )
        )
    return conditions


def listed_conditions(columns: Any) -> list[Any]:
    """Exclude removed listings and old Remote OK rows without a backlink."""
    return [
        *removal_conditions(columns),
        or_(columns.source != "remoteok", columns.url.regexp_match(POSTING_PATTERN)),
    ]


async def is_withheld(session: AsyncSession, posting_id: UUID) -> bool:
    """Whether a stored posting is excluded from job views."""

    listed = listed_conditions(_JOBS.c)
    found = await session.scalar(select(_JOBS.c.id).where(_JOBS.c.id == posting_id, *listed))
    return found is None


def closed_expression(posting_id: Any) -> Any:
    """An elapsed source deadline or a confirmed Jobicy closure."""

    expired = (
        select(PostingClosureRow.posting_id)
        .where(
            PostingClosureRow.posting_id == posting_id,
            PostingClosureRow.closes_at <= func.now(),
        )
        .exists()
    )
    confirmed = (
        select(JobicyStatusRow.posting_id)
        .where(
            JobicyStatusRow.posting_id == posting_id,
            JobicyStatusRow.status.in_(("closed", "recheck")),
        )
        .exists()
    )
    return or_(expired, confirmed)


def _conditions(filter: JobFilter) -> list[Any]:
    conditions: list[Any] = listed_conditions(_JOBS.c)
    closed = closed_expression(_JOBS.c.id)
    # "Open" is the default action even for a scored job that has expired.
    # Keep that score in history without treating the listing as active.
    if filter.closed is False or (filter.closed is None and filter.action == "open"):
        conditions.append(not_(closed))
    else:
        # A closed posting stays only where the user has a record of it.
        conditions.append(
            or_(
                not_(closed),
                _STATES.c.posting_id.is_not(None),
                _SCORES.c.posting_id.is_not(None),
            )
        )
        if filter.closed is True:
            conditions.append(closed)
    if filter.q is not None:
        conditions.append(
            or_(
                _JOBS.c.title.icontains(filter.q, autoescape=True),
                _JOBS.c.company.icontains(filter.q, autoescape=True),
            )
        )
    if filter.role is not None:
        conditions.append(_JOBS.c.title.icontains(filter.role, autoescape=True))
    if filter.company is not None:
        conditions.append(_JOBS.c.company.icontains(filter.company, autoescape=True))
    if filter.company_exact is not None:
        # Whole employer label. Apply before ordering, count and LIMIT, including
        # when many unrelated job titles contain the same word.
        company = func.btrim(func.regexp_replace(_JOBS.c.company, r"[[:space:]]+", " ", "g"))
        conditions.append(func.lower(company) == func.lower(filter.company_exact))
    if filter.source is not None:
        conditions.append(_JOBS.c.source == filter.source)
    if filter.work_type is not None:
        conditions.append(_JOBS.c.work_type == filter.work_type)
    if filter.location is not None:
        conditions.append(_JOBS.c.location.icontains(filter.location, autoescape=True))
    if filter.posted_from is not None:
        conditions.append(_JOBS.c.posted_at >= filter.posted_from)
    if filter.posted_to is not None:
        conditions.append(_JOBS.c.posted_at <= filter.posted_to)
    if filter.collected_from is not None:
        conditions.append(_JOBS.c.collected_at >= filter.collected_from)
    if filter.collected_to is not None:
        conditions.append(_JOBS.c.collected_at <= filter.collected_to)
    if filter.action is not None:
        conditions.append(_action_expression() == filter.action)
    if filter.archived is not None:
        conditions.append(_archived_expression() == filter.archived)
    if filter.min_score is not None:
        conditions.append(_score_expression() >= filter.min_score)
    if filter.max_score is not None:
        conditions.append(_score_expression() <= filter.max_score)
    if filter.blocked_companies:
        normalized = func.regexp_replace(_JOBS.c.company, r"[[:space:]]+", " ", "g")
        lowered = func.regexp_replace(
            func.lower(_JOBS.c.company), r"[[:space:]]+", " ", "g"
        )
        conditions.append(
            and_(
                normalized.notin_(filter.blocked_companies),
                lowered.notin_(filter.blocked_companies),
            )
        )
    return conditions


def _direction(filter: JobFilter) -> SortDirection:
    """The requested direction, preserving the original descending default."""

    return filter.direction or "desc"


def _score_key(filter: JobFilter) -> Any:
    return _raw_score_expression() if filter.sort == "raw" else _score_expression()


def _order_by(filter: JobFilter) -> list[Any]:
    if filter.sort == "recent":
        # collected_at is NOT NULL, so no NULLS LAST is needed; the plain
        # descending key stays compatible with job_postings_collected_at_idx.
        return [_JOBS.c.collected_at.desc(), _JOBS.c.id.desc()]
    direction = _direction(filter)
    if filter.sort == "posted":
        if direction == "asc":
            return [_JOBS.c.posted_at.asc().nullslast(), _JOBS.c.id.desc()]
        return [_JOBS.c.posted_at.desc().nullslast(), _JOBS.c.id.desc()]
    score = _score_key(filter)
    if direction == "asc":
        return [score.asc().nullslast(), _JOBS.c.id.asc()]
    return [score.desc().nullslast(), _JOBS.c.id.asc()]


def _item_columns() -> list[Any]:
    return [
        _JOBS.c.id,
        _JOBS.c.url,
        _JOBS.c.attribution,
        _JOBS.c.source,
        _JOBS.c.source_job_id,
        _JOBS.c.title,
        _JOBS.c.company,
        _JOBS.c.location,
        _JOBS.c.work_type,
        _JOBS.c.salary_min,
        _JOBS.c.salary_max,
        _JOBS.c.salary_currency,
        _JOBS.c.salary_period,
        _JOBS.c.keywords,
        _JOBS.c.description,
        _JOBS.c.posted_at,
        _JOBS.c.collected_at,
        _JOBS.c.first_seen_at,
        _JOBS.c.last_seen_at,
        _action_expression().label("action"),
        _archived_expression().label("archived"),
        _score_expression().label("score"),
        _raw_score_expression().label("raw_score"),
        _SCORES.c.updated_at.label("score_updated_at"),
        _DUPLICATES.c.duplicate_of,
        _DUPLICATES.c.similarity,
        closed_expression(_JOBS.c.id).label("closed"),
    ]


def _item(row: Any) -> JobItem:
    duplicate: DuplicateInfo | None = None
    if row["duplicate_of"] is not None:
        duplicate = DuplicateInfo(
            duplicate_of=row["duplicate_of"],
            similarity=float(row["similarity"]),
        )
    score = row["score"]
    raw_score = row["raw_score"]
    score_updated = row["score_updated_at"]
    observed = row.get("observed_at")
    origin: Literal["unscored", "saved", "reused"] = "unscored"
    if score is not None:
        origin = "reused" if observed is not None and score_updated <= observed else "saved"
    return JobItem(
        id=row["id"],
        url=row["url"],
        attribution=row["attribution"],
        source=row["source"],
        source_job_id=row["source_job_id"],
        title=row["title"],
        company=row["company"],
        location=row["location"],
        work_type=row["work_type"],
        salary_min=row["salary_min"],
        salary_max=row["salary_max"],
        salary_currency=row["salary_currency"],
        salary_period=row["salary_period"],
        keywords=list(row["keywords"] or []),
        description=row["description"],
        posted_at=row["posted_at"],
        collected_at=row["collected_at"],
        first_seen_at=row["first_seen_at"],
        last_seen_at=row["last_seen_at"],
        action=row["action"],
        archived=bool(row["archived"]),
        score=None if score is None else float(score),
        raw_score=None if raw_score is None else float(raw_score),
        score_origin=origin,
        score_updated_at=score_updated,
        run_observed_at=observed,
        duplicate=duplicate,
        closed=bool(row["closed"]),
    )


def _list_statement(user_id: UUID, filter: JobFilter, run_id: UUID | None = None) -> Any:
    conditions = _conditions(filter)
    return (
        select(*_item_columns())
        .select_from(_from_clause(user_id, run_id))
        .where(*conditions)
        .order_by(*_order_by(filter))
    )


def _count_statement(
    user_id: UUID, filter: JobFilter, extra: Sequence[Any] = (), *, run_id: UUID | None = None
) -> Any:
    return (
        select(func.count())
        .select_from(_from_clause(user_id, run_id))
        .where(*_conditions(filter), *extra)
    )


def _run_results(row: Any, automation_enabled: bool) -> RunResults:
    run = row[DiscoveryRunRow]
    count = row["observed_count"]
    failures = row["has_failures"] or run.status == "failed"
    state = run.status
    if run.status == "queued" and not automation_enabled:
        state = "automation_disabled"
    elif (
        run.status == "active"
        and run.lease_expires_at
        and run.lease_expires_at <= datetime.now(UTC)
    ):
        state = "stalled"
    elif not run.membership_tracked and run.status == "completed":
        state = "untracked"
    elif run.status == "completed" and failures:
        state = "partial" if count else "failed"
    elif run.status == "completed":
        state = "ok" if count else "empty"
    elif (count or failures) and run.status in {
        "active",
        "paused",
        "stopped_by_user",
        "limit_reached",
    }:
        state = "partial"
    return RunResults(
        id=run.id,
        status=run.status,
        state=state,
        automation_enabled=automation_enabled,
        membership_tracked=run.membership_tracked,
        observed_count=count,
        has_failures=failures,
        heartbeat_at=run.heartbeat_at,
        lease_expires_at=run.lease_expires_at,
    )


async def _run_jobs(
    session: AsyncSession, user_id: UUID, filter: JobFilter, run_id: UUID, automation_enabled: bool
) -> JobPage:
    # One MVCC snapshot for run status, evidence, count and page, including empty pages.
    page = (
        _list_statement(user_id, filter, run_id)
        .add_columns(
            _MEMBERS.c.observed_at,
            func.row_number().over(order_by=_order_by(filter)).label("position"),
        )
        .limit(filter.page_size)
        .offset(filter.offset)
        .subquery()
    )
    observed = (
        select(func.count())
        .select_from(_MEMBERS)
        .where(_MEMBERS.c.user_id == user_id, _MEMBERS.c.run_id == run_id)
    )
    failures = (
        select(RunEventRow.id)
        .where(
            RunEventRow.user_id == user_id,
            RunEventRow.run_id == run_id,
            or_(
                func.jsonb_array_length(RunEventRow.details["failures"]) > 0,
                RunEventRow.details["invalid"].as_integer() > 0,
            ),
        )
        .exists()
    )
    statement = (
        select(
            DiscoveryRunRow,
            page,
            observed.scalar_subquery().label("observed_count"),
            failures.label("has_failures"),
            _count_statement(user_id, filter, run_id=run_id).scalar_subquery().label("total"),
        )
        .select_from(DiscoveryRunRow)
        .outerjoin(page, true())
        .where(DiscoveryRunRow.user_id == user_id, DiscoveryRunRow.id == run_id)
        .order_by(page.c.position)
    )
    rows = (await session.execute(statement)).mappings().all()
    if not rows:
        raise RunNotFound(run_id)
    total = rows[0]["total"]
    run = _run_results(rows[0], automation_enabled)
    return JobPage(
        state=run.state,
        scope="run",
        run=run,
        items=[_item(row) for row in rows if row["id"] is not None],
        total=total,
        page=filter.page,
        page_size=filter.page_size,
        has_next=filter.page * filter.page_size < total,
    )


async def query_execution_matches(
    session: AsyncSession,
    *,
    user_id: UUID,
    filter: JobFilter,
    posting_ids: tuple[UUID, ...],
) -> list[JobItem]:
    """Read a bounded page of jobs actually observed by the execution."""
    if not posting_ids:
        return []
    statement = (
        _list_statement(user_id, filter)
        .where(_JOBS.c.id.in_(posting_ids), not_(closed_expression(_JOBS.c.id)))
        .limit(filter.page_size)
    )
    rows = (await session.execute(statement)).mappings().all()
    return [_item(row) for row in rows]


async def query_jobs(
    session: AsyncSession,
    *,
    user_id: UUID,
    filter: JobFilter,
    run_id: UUID | None = None,
    automation_enabled: bool = False,
) -> JobPage:
    if run_id is not None:
        return await _run_jobs(session, user_id, filter, run_id, automation_enabled)
    total = int((await session.execute(_count_statement(user_id, filter))).scalar_one())
    rows = (
        await session.execute(
            _list_statement(user_id, filter)
            .limit(filter.page_size)
            .offset(filter.offset)
        )
    ).mappings().all()
    return JobPage(
        state="ok" if rows else "empty",
        items=[_item(row) for row in rows],
        total=total,
        page=filter.page,
        page_size=filter.page_size,
        has_next=filter.page * filter.page_size < total,
    )


def _detail_target_statement(user_id: UUID, filter: JobFilter, job_id: UUID) -> Any:
    """The target row itself, under the same filter as the list and detail."""

    return (
        select(*_item_columns())
        .select_from(_from_clause(user_id))
        .where(*_conditions(filter), _JOBS.c.id == job_id)
    )


def _posted_previous_fallback_statement(user_id: UUID, filter: JobFilter) -> Any:
    """The last non-null posted row before a null-posted target.

    Nulls sort last, so when a null-posted target has no earlier null row in
    id-descending order, its predecessor is the final non-null row in the
    selected posted direction: the smallest ``posted_at`` with the smallest id
    for descending, or the largest ``posted_at`` with the smallest id for
    ascending.
    """

    if _direction(filter) == "asc":
        order = [_JOBS.c.posted_at.desc(), _JOBS.c.id.asc()]
    else:
        order = [_JOBS.c.posted_at.asc(), _JOBS.c.id.asc()]
    return (
        select(_JOBS.c.id)
        .select_from(_from_clause(user_id))
        .where(*_conditions(filter), _JOBS.c.posted_at.is_not(None))
        .order_by(*order)
        .limit(1)
    )


def _score_previous_fallback_statement(user_id: UUID, filter: JobFilter) -> Any:
    """The last scored row before an unscored target when no unscored predecessor exists."""

    key = _score_key(filter)
    if _direction(filter) == "asc":
        order = [key.desc(), _JOBS.c.id.desc()]
    else:
        order = [key.asc(), _JOBS.c.id.desc()]
    return (
        select(_JOBS.c.id)
        .select_from(_from_clause(user_id))
        .where(*_conditions(filter), key.is_not(None))
        .order_by(*order)
        .limit(1)
    )


def _neighbor_statement(
    user_id: UUID, filter: JobFilter, target: Any, direction: str
) -> Any:
    """A single LIMIT 1 seek to the row directly before or after ``target``."""

    conditions = _conditions(filter)
    target_id = target["id"]
    previous = direction == "previous"

    if filter.sort == "recent":
        moment = target["collected_at"]
        if previous:
            seek = or_(
                _JOBS.c.collected_at > moment,
                and_(_JOBS.c.collected_at == moment, _JOBS.c.id > target_id),
            )
            order = [_JOBS.c.collected_at.asc(), _JOBS.c.id.asc()]
        else:
            seek = or_(
                _JOBS.c.collected_at < moment,
                and_(_JOBS.c.collected_at == moment, _JOBS.c.id < target_id),
            )
            order = [_JOBS.c.collected_at.desc(), _JOBS.c.id.desc()]
    elif filter.sort == "posted":
        moment = target["posted_at"]
        posted_at = _JOBS.c.posted_at
        if moment is not None:
            if previous:
                if _direction(filter) == "asc":
                    # Ascending: earlier rows are smaller moments; within an
                    # equal moment the id-descending tie means larger ids.
                    seek = or_(
                        posted_at < moment,
                        and_(posted_at == moment, _JOBS.c.id > target_id),
                    )
                    order = [posted_at.desc(), _JOBS.c.id.asc()]
                else:
                    seek = or_(
                        posted_at > moment,
                        and_(posted_at == moment, _JOBS.c.id > target_id),
                    )
                    order = [posted_at.asc(), _JOBS.c.id.asc()]
            elif _direction(filter) == "asc":
                # Ascending: later rows are larger moments, then nulls last.
                seek = or_(
                    posted_at > moment,
                    and_(posted_at == moment, _JOBS.c.id < target_id),
                    posted_at.is_(None),
                )
                order = [posted_at.asc().nullslast(), _JOBS.c.id.desc()]
            else:
                seek = or_(
                    posted_at < moment,
                    and_(posted_at == moment, _JOBS.c.id < target_id),
                    posted_at.is_(None),
                )
                order = [posted_at.desc().nullslast(), _JOBS.c.id.desc()]
        elif previous:
            seek = and_(posted_at.is_(None), _JOBS.c.id > target_id)
            order = [_JOBS.c.id.asc()]
        else:
            seek = and_(posted_at.is_(None), _JOBS.c.id < target_id)
            order = [_JOBS.c.id.desc()]
    else:
        key = _score_key(filter)
        moment = target["raw_score" if filter.sort == "raw" else "score"]
        ascending = _direction(filter) == "asc"
        if moment is not None:
            if previous:
                if ascending:
                    seek = or_(
                        key < moment,
                        and_(key == moment, _JOBS.c.id < target_id),
                    )
                    order = [key.desc(), _JOBS.c.id.desc()]
                else:
                    seek = or_(
                        key > moment,
                        and_(key == moment, _JOBS.c.id < target_id),
                    )
                    order = [key.asc(), _JOBS.c.id.desc()]
            elif ascending:
                seek = or_(
                    key > moment,
                    and_(key == moment, _JOBS.c.id > target_id),
                    key.is_(None),
                )
                order = [key.asc().nullslast(), _JOBS.c.id.asc()]
            else:
                seek = or_(
                    key < moment,
                    and_(key == moment, _JOBS.c.id > target_id),
                    key.is_(None),
                )
                order = [key.desc().nullslast(), _JOBS.c.id.asc()]
        elif previous:
            seek = and_(key.is_(None), _JOBS.c.id < target_id)
            order = [_JOBS.c.id.desc()]
        else:
            seek = and_(key.is_(None), _JOBS.c.id > target_id)
            order = [_JOBS.c.id.asc()]

    return (
        select(_JOBS.c.id)
        .select_from(_from_clause(user_id))
        .where(*conditions, seek)
        .order_by(*order)
        .limit(1)
    )


async def _evaluation(session: AsyncSession, user_id: UUID, job_id: UUID) -> JobEvaluation | None:
    row = (
        await session.execute(
            select(
                _SCORES.c.posting_id,
                _SCORES.c.score,
                _SCORES.c.raw_score,
                _SCORES.c.model_fit,
                _SCORES.c.freshness,
                _SCORES.c.criteria,
                _SCORES.c.evidence,
                _SCORES.c.missing_requirements,
                _SCORES.c.reasoning,
                _SCORES.c.tailoring,
                _SCORES.c.model,
                _SCORES.c.provider,
                _SCORES.c.profile_version,
                _SCORES.c.updated_at,
                _SCORES.c.formula_version,
                _SCORES.c.assessment,
                _SCORES.c.haircut_multiplier,
                _SCORES.c.age_multiplier,
                _SCORES.c.tier,
                _SCORES.c.recommendation,
            ).where(_SCORES.c.user_id == user_id, _SCORES.c.posting_id == job_id)
        )
    ).mappings().one_or_none()
    if row is None:
        return None
    return JobEvaluation(
        posting_id=row["posting_id"],
        score=float(row["score"]),
        raw_score=float(row["raw_score"]),
        model_fit=float(row["model_fit"]),
        freshness=float(row["freshness"]),
        criteria=list(row["criteria"] or []),
        evidence=list(row["evidence"] or []),
        missing_requirements=list(row["missing_requirements"] or []),
        reasoning=row["reasoning"],
        tailoring=row["tailoring"],
        model=row["model"],
        provider=row["provider"],
        profile_version=int(row["profile_version"]),
        updated_at=row["updated_at"],
        formula_version=row["formula_version"],
        assessment=row["assessment"] or {},
        haircut_multiplier=row["haircut_multiplier"],
        age_multiplier=row["age_multiplier"],
        tier=row["tier"],
        recommendation=row["recommendation"],
    )


async def query_job_detail(
    session: AsyncSession,
    *,
    user_id: UUID,
    filter: JobFilter,
    job_id: UUID,
    claim_fingerprint: str | None = None,
) -> JobDetail | None:
    row = (
        await session.execute(_detail_target_statement(user_id, filter, job_id))
    ).mappings().one_or_none()
    if row is None:
        return None

    previous_id = (
        await session.execute(_neighbor_statement(user_id, filter, row, "previous"))
    ).scalar_one_or_none()
    moment = row["raw_score" if filter.sort == "raw" else "score"]
    if previous_id is None and filter.sort == "posted" and row["posted_at"] is None:
        previous_id = (
            await session.execute(
                _posted_previous_fallback_statement(user_id, filter)
            )
        ).scalar_one_or_none()
    elif (
        previous_id is None
        and filter.sort in {"adjusted", "raw"}
        and moment is None
    ):
        previous_id = (
            await session.execute(
                _score_previous_fallback_statement(user_id, filter)
            )
        ).scalar_one_or_none()
    next_id = (
        await session.execute(_neighbor_statement(user_id, filter, row, "next"))
    ).scalar_one_or_none()

    item = _item(row)
    try:
        canonical: str | None = public_link(item.url)
    except ValueError:
        canonical = None
    related = (await session.scalars(
        text("SELECT DISTINCT canonical_url FROM posting_observations "
             "WHERE user_id = :owner AND posting_id = :job LIMIT 2"),
        {"owner": user_id, "job": job_id},
    )).all()
    if len(related) == 1:
        canonical = str(related[0])
    # Match only an exact source posting ID or canonical job URL. A similar title
    # alone cannot establish that a mirror refers to the same role.
    # Keep every claim tied at the latest time for its field and source.
    # A busy feed must never crowd the original employer out of the result.
    as_of = datetime.now(UTC)
    job_key = job_fingerprint(canonical) if claim_fingerprint and canonical else None
    history = await session.stream(
        text("""
            SELECT observation, (observed_at <= :as_of AND pos = 1) AS latest FROM (
                SELECT observation, observed_at, digest, posting_id,
                       dense_rank() OVER (
                           PARTITION BY observation->>'field', observation->>'source',
                                        (observed_at <= :as_of)
                           ORDER BY observed_at DESC
                       ) AS pos
                FROM posting_observations
                WHERE user_id = :owner AND (observed_at <= :as_of OR :lookup_history)
                  AND (posting_id = :job OR canonical_url = :canonical)
            ) AS claims
            WHERE pos = 1 OR :lookup_history
            ORDER BY observed_at DESC, digest, posting_id
        """),
        {
            "owner": user_id, "job": job_id, "canonical": canonical, "as_of": as_of,
            "lookup_history": job_key is not None,
        },
    )
    observations: list[Observation] = []
    async for raw, latest in history:
        observation = Observation.model_validate(raw)
        if latest or (
            job_key is not None
            and observation_fingerprint(job_key, observation) == claim_fingerprint
        ):
            observations.append(observation)
    try:
        card = resolve(
            canonical or item.url, observations or listing_observations(item), at=as_of,
            claim_fingerprint=claim_fingerprint,
        )
    except (ValueError, OverflowError):
        card = None  # Legacy postings may use an unshareable URL.
    return JobDetail(
        item=item,
        public_check=card,
        previous_id=previous_id,
        next_id=next_id,
        observations=observations,
        evaluation=await _evaluation(session, user_id, job_id),
    )


def _facet_entries(rows: Sequence[Any]) -> list[FacetCount]:
    entries = [FacetCount(value=row[0], count=int(row[1])) for row in rows]
    entries.sort(key=lambda entry: (-entry.count, entry.value is None, entry.value or ""))
    return entries


async def query_facets(
    session: AsyncSession, *, user_id: UUID, filter: JobFilter
) -> JobFacets:
    conditions = _conditions(filter)
    from_clause = _from_clause(user_id)

    async def grouped(expression: Any) -> tuple[list[FacetCount], bool]:
        count = func.count()
        statement = (
            select(expression, count)
            .select_from(from_clause)
            .where(*conditions)
            .group_by(expression)
            .order_by(count.desc(), expression.asc().nullslast())
            .limit(MAX_FACET_VALUES + 1)
        )
        rows = (await session.execute(statement)).all()
        return (
            _facet_entries(rows[:MAX_FACET_VALUES]),
            len(rows) > MAX_FACET_VALUES,
        )

    total = int(
        (await session.execute(_count_statement(user_id, filter))).scalar_one()
    )
    sources, sources_truncated = await grouped(_JOBS.c.source)
    work_types, work_types_truncated = await grouped(_JOBS.c.work_type)
    locations, locations_truncated = await grouped(_JOBS.c.location)
    actions, actions_truncated = await grouped(_action_expression())
    truncated = [
        name
        for name, flag in (
            ("sources", sources_truncated),
            ("work_types", work_types_truncated),
            ("locations", locations_truncated),
            ("actions", actions_truncated),
        )
        if flag
    ]
    return JobFacets(
        total=total,
        sources=sources,
        work_types=work_types,
        locations=locations,
        actions=actions,
        truncated=truncated,
    )


async def query_stats(session: AsyncSession, *, user_id: UUID, filter: JobFilter) -> JobStats:
    score = _score_expression()
    statement = (
        select(
            func.count(),
            func.count(score),
            func.min(score),
            func.max(score),
            func.avg(score),
        )
        .select_from(_from_clause(user_id))
        .where(*_conditions(filter))
    )
    total, scored, minimum, maximum, average = (
        await session.execute(statement)
    ).one()
    return JobStats(
        total=int(total),
        scored=int(scored),
        min_score=None if minimum is None else float(minimum),
        max_score=None if maximum is None else float(maximum),
        avg_score=None if average is None else float(average),
    )


async def query_digest(
    session: AsyncSession, *, user_id: UUID, filter: JobFilter, limit: int = 10
) -> JobDigest:
    open_only = [
        _action_expression() == "open",
        not_(_archived_expression()),
        not_(closed_expression(_JOBS.c.id)),
    ]
    total = int(
        (await session.execute(_count_statement(user_id, filter, open_only))).scalar_one()
    )
    rows = (
        await session.execute(
            _list_statement(user_id, filter).where(*open_only).limit(limit)
        )
    ).mappings().all()
    return JobDigest(items=[_item(row) for row in rows], total=total)


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "DEFAULT_SORT",
    "JOB_DIRECTIONS",
    "JOB_SORTS",
    "MAX_FACET_VALUES",
    "MAX_PAGE",
    "MAX_PAGE_SIZE",
    "FacetCount",
    "JobDetail",
    "JobDigest",
    "JobEvaluation",
    "JobFacets",
    "JobFilter",
    "JobItem",
    "JobPage",
    "JobStats",
    "JobSort",
    "SortDirection",
    "DuplicateInfo",
    "query_digest",
    "query_facets",
    "query_job_detail",
    "query_jobs",
    "query_stats",
]
