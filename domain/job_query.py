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

Scoring is not implemented yet. The score column therefore projects a SQL
``NULL``: it is never zero. Any numeric score range consequently selects rows
whose score satisfies it, which currently means none; score aggregates count
only non-null scores and return ``None`` when nothing is scored. The
``adjusted`` and ``raw`` orders share a deterministic placeholder contract --
score descending with nulls last, then posting id ascending -- so a later
scoring task can populate the score without changing pagination semantics.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import Numeric, and_, cast, func, null, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.tables.jobs import JobDuplicateLinkRow, JobPostingRow, UserJobStateRow
from domain.jobs import JobAction, WorkType

JobSort = Literal["recent", "posted", "adjusted", "raw"]

JOB_SORTS: tuple[JobSort, ...] = ("recent", "posted", "adjusted", "raw")
DEFAULT_SORT: JobSort = "recent"
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
MAX_PAGE = 10000
MAX_FACET_VALUES = 50
MAX_SEARCH_LENGTH = 200

_WHITESPACE = " \t\r\n\f\v"
_JOBS = JobPostingRow.__table__
_STATES = UserJobStateRow.__table__
_DUPLICATES = JobDuplicateLinkRow.__table__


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
    source: str | None = Field(default=None, max_length=64)
    work_type: WorkType | None = None
    location: str | None = Field(default=None, max_length=MAX_SEARCH_LENGTH)
    posted_from: datetime | None = None
    posted_to: datetime | None = None
    collected_from: datetime | None = None
    collected_to: datetime | None = None
    action: JobAction | None = None
    archived: bool | None = None
    min_score: float | None = Field(default=None, allow_inf_nan=False)
    max_score: float | None = Field(default=None, allow_inf_nan=False)
    sort: JobSort = DEFAULT_SORT
    page: int = Field(default=1, ge=1, le=MAX_PAGE)
    page_size: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)
    blocked_companies: tuple[str, ...] = ()

    @field_validator("q", "role", "company", "source", "location", mode="before")
    @classmethod
    def _text(cls, value: object, info: Any) -> str | None:
        return _clean_text(value, info.field_name)

    @field_validator("blocked_companies", mode="before")
    @classmethod
    def _blocked(cls, value: object) -> tuple[str, ...]:
        return _blocked_keys(value)

    @model_validator(mode="after")
    def _ordered_bounds(self) -> JobFilter:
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
    duplicate: DuplicateInfo | None


class JobPage(BaseModel):
    items: list[JobItem]
    total: int
    page: int
    page_size: int
    has_next: bool


class JobDetail(BaseModel):
    item: JobItem
    previous_id: UUID | None
    next_id: UUID | None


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
    """The score placeholder: a typed SQL NULL, never zero."""

    return cast(null(), Numeric(8, 4))


def _action_expression() -> Any:
    return func.coalesce(_STATES.c.action, "open")


def _archived_expression() -> Any:
    return func.coalesce(_STATES.c.archived, False)


def _from_clause(user_id: UUID) -> Any:
    return _JOBS.outerjoin(
        _STATES,
        and_(_STATES.c.posting_id == _JOBS.c.id, _STATES.c.user_id == user_id),
    ).outerjoin(_DUPLICATES, _DUPLICATES.c.posting_id == _JOBS.c.id)


def _conditions(filter: JobFilter) -> list[Any]:
    conditions: list[Any] = []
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


def _order_by(filter: JobFilter) -> list[Any]:
    if filter.sort == "recent":
        # collected_at is NOT NULL, so no NULLS LAST is needed; the plain
        # descending key stays compatible with job_postings_collected_at_idx.
        return [_JOBS.c.collected_at.desc(), _JOBS.c.id.desc()]
    if filter.sort == "posted":
        return [_JOBS.c.posted_at.desc().nullslast(), _JOBS.c.id.desc()]
    return [_score_expression().desc().nullslast(), _JOBS.c.id.asc()]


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
        _DUPLICATES.c.duplicate_of,
        _DUPLICATES.c.similarity,
    ]


def _item(row: Any) -> JobItem:
    duplicate: DuplicateInfo | None = None
    if row["duplicate_of"] is not None:
        duplicate = DuplicateInfo(
            duplicate_of=row["duplicate_of"],
            similarity=float(row["similarity"]),
        )
    score = row["score"]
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
        duplicate=duplicate,
    )


def _list_statement(user_id: UUID, filter: JobFilter) -> Any:
    conditions = _conditions(filter)
    return (
        select(*_item_columns())
        .select_from(_from_clause(user_id))
        .where(*conditions)
        .order_by(*_order_by(filter))
    )


def _count_statement(user_id: UUID, filter: JobFilter, extra: Sequence[Any] = ()) -> Any:
    return (
        select(func.count())
        .select_from(_from_clause(user_id))
        .where(*_conditions(filter), *extra)
    )


async def query_jobs(session: AsyncSession, *, user_id: UUID, filter: JobFilter) -> JobPage:
    total = int((await session.execute(_count_statement(user_id, filter))).scalar_one())
    rows = (
        await session.execute(
            _list_statement(user_id, filter)
            .limit(filter.page_size)
            .offset(filter.offset)
        )
    ).mappings().all()
    return JobPage(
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
    id-descending order, its predecessor is the smallest (posted_at, id).
    """

    return (
        select(_JOBS.c.id)
        .select_from(_from_clause(user_id))
        .where(*_conditions(filter), _JOBS.c.posted_at.is_not(None))
        .order_by(_JOBS.c.posted_at.asc(), _JOBS.c.id.asc())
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
        if moment is not None:
            if previous:
                seek = or_(
                    _JOBS.c.posted_at > moment,
                    and_(_JOBS.c.posted_at == moment, _JOBS.c.id > target_id),
                )
                order = [_JOBS.c.posted_at.asc(), _JOBS.c.id.asc()]
            else:
                seek = or_(
                    _JOBS.c.posted_at < moment,
                    and_(_JOBS.c.posted_at == moment, _JOBS.c.id < target_id),
                    _JOBS.c.posted_at.is_(None),
                )
                order = [
                    _JOBS.c.posted_at.is_(None).asc(),
                    _JOBS.c.posted_at.desc().nullslast(),
                    _JOBS.c.id.desc(),
                ]
        elif previous:
            seek = and_(_JOBS.c.posted_at.is_(None), _JOBS.c.id > target_id)
            order = [_JOBS.c.id.asc()]
        else:
            seek = and_(_JOBS.c.posted_at.is_(None), _JOBS.c.id < target_id)
            order = [_JOBS.c.id.desc()]
    elif previous:
        seek = and_(_score_expression().is_(None), _JOBS.c.id < target_id)
        order = [_JOBS.c.id.desc()]
    else:
        seek = and_(_score_expression().is_(None), _JOBS.c.id > target_id)
        order = [_JOBS.c.id.asc()]

    return (
        select(_JOBS.c.id)
        .select_from(_from_clause(user_id))
        .where(*conditions, seek)
        .order_by(*order)
        .limit(1)
    )


async def query_job_detail(
    session: AsyncSession, *, user_id: UUID, filter: JobFilter, job_id: UUID
) -> JobDetail | None:
    row = (
        await session.execute(_detail_target_statement(user_id, filter, job_id))
    ).mappings().one_or_none()
    if row is None:
        return None

    previous_id = (
        await session.execute(_neighbor_statement(user_id, filter, row, "previous"))
    ).scalar_one_or_none()
    if previous_id is None and filter.sort == "posted" and row["posted_at"] is None:
        previous_id = (
            await session.execute(
                _posted_previous_fallback_statement(user_id, filter)
            )
        ).scalar_one_or_none()
    next_id = (
        await session.execute(_neighbor_statement(user_id, filter, row, "next"))
    ).scalar_one_or_none()

    return JobDetail(item=_item(row), previous_id=previous_id, next_id=next_id)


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
    open_only = [_action_expression() == "open", _archived_expression() == False]  # noqa: E712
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
    "JOB_SORTS",
    "MAX_FACET_VALUES",
    "MAX_PAGE",
    "MAX_PAGE_SIZE",
    "FacetCount",
    "JobDetail",
    "JobDigest",
    "JobFacets",
    "JobFilter",
    "JobItem",
    "JobPage",
    "JobStats",
    "JobSort",
    "DuplicateInfo",
    "query_digest",
    "query_facets",
    "query_job_detail",
    "query_jobs",
    "query_stats",
]
