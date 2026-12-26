"""Read-only pipeline statistics for the caller.

Every number is derived from the tables the pipeline already writes:

* ``job_postings`` — what was collected, from which source, and when the corpus
  last observed it;
* ``user_job_states`` — the caller's per-posting action and archive flag, with
  the same ``open``/not-archived defaults the job list applies;
* ``job_scores`` — the caller's real model receipts (model, provider, tokens,
  cost, latency);
* ``discovery_runs`` — the caller's recent bounded runs and their recorded
  usage.

There is no ingest-run table, so ingest history is reported as observations:
``first_seen_at`` counts postings that appeared on a day and ``last_seen_at``
counts postings the sources still returned that day. Nothing is estimated and
an empty dataset yields zeros and nulls, never placeholder figures. The job and
ingest sections are scoped to postings collected inside the window; the score
section is scoped to scores written inside the window, so a fresh rescore of an
older posting still appears.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import identity
from app.db import session_scope
from app.tables.discovery import DiscoveryRunRow
from app.tables.identity import User
from app.tables.jobs import JobPostingRow, UserJobStateRow
from app.tables.scoring import JobScoreRow
from domain.job_query import closed_expression, listed_conditions

router = APIRouter()

StatsWindow = Literal["7d", "30d", "90d", "all"]

WINDOW_DAYS: dict[str, int | None] = {"7d": 7, "30d": 30, "90d": 90, "all": None}
DAY_BUCKETS = 14
RECEIPT_LIMIT = 20
RUN_LIMIT = 10

_JOBS = JobPostingRow.__table__
_STATES = UserJobStateRow.__table__
_SCORES = JobScoreRow.__table__
_RUNS = DiscoveryRunRow.__table__


class SourceCount(BaseModel):
    source: str
    count: int
    last_collected_at: datetime | None


class ActionCount(BaseModel):
    action: str
    count: int


class DayActivity(BaseModel):
    day: date
    first_seen: int
    last_seen: int


class ScoreReceipt(BaseModel):
    job_id: UUID
    closed: bool
    title: str
    company: str
    source: str
    url: str
    score: float
    model: str
    provider: str
    total_tokens: int | None
    cost_usd: float | None
    latency_ms: float | None
    scored_at: datetime


class ModelCost(BaseModel):
    model: str
    provider: str
    count: int
    total_tokens: int
    cost_usd: float | None


class JobsSection(BaseModel):
    total: int
    archived: int
    by_source: list[SourceCount]
    by_action: list[ActionCount]


class ScoresSection(BaseModel):
    scored: int
    unscored_collected: int
    average: float | None
    minimum: float | None
    maximum: float | None
    total_tokens: int
    total_cost_usd: float | None
    by_model: list[ModelCost]
    receipts: list[ScoreReceipt]


class IngestSection(BaseModel):
    newest_collected_at: datetime | None
    by_day: list[DayActivity]


class DiscoveryRunSummary(BaseModel):
    id: UUID
    status: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    network_calls: int
    tokens_used: int


class StatsView(BaseModel):
    window: StatsWindow
    window_start: datetime | None
    generated_at: datetime
    jobs: JobsSection
    scores: ScoresSection
    ingest: IngestSection
    discovery_runs: list[DiscoveryRunSummary]


def _since(window: StatsWindow, now: datetime) -> datetime | None:
    days = WINDOW_DAYS[window]
    return None if days is None else now - timedelta(days=days)


def _collected_conditions(since: datetime | None) -> list[Any]:
    window = [] if since is None else [_JOBS.c.collected_at >= since]
    return [*listed_conditions(_JOBS.c), *window]


def _score_conditions(since: datetime | None) -> list[Any]:
    return [] if since is None else [_SCORES.c.updated_at >= since]


def _float(value: Decimal | float | None) -> float | None:
    return None if value is None else float(value)


async def _jobs_section(
    session: AsyncSession, *, user_id: UUID, since: datetime | None
) -> JobsSection:
    conditions = _collected_conditions(since)
    total = int(
        (
            await session.execute(
                select(func.count()).select_from(_JOBS).where(*conditions)
            )
        ).scalar_one()
    )

    actions = func.coalesce(_STATES.c.action, "open")
    action_rows = (
        await session.execute(
            select(actions.label("action"), func.count().label("count"))
            .select_from(
                _JOBS.outerjoin(
                    _STATES,
                    and_(
                        _STATES.c.posting_id == _JOBS.c.id,
                        _STATES.c.user_id == user_id,
                    ),
                )
            )
            # An expired job still contributes to the historic source total.
            .where(*conditions, or_(actions != "open", ~closed_expression(_JOBS.c.id)))
            .group_by(actions)
            .order_by(func.count().desc(), actions)
        )
    ).all()
    archived_expr = func.coalesce(_STATES.c.archived, False)
    archived = int(
        (
            await session.execute(
                select(func.count())
                .select_from(
                    _JOBS.outerjoin(
                        _STATES,
                        and_(
                            _STATES.c.posting_id == _JOBS.c.id,
                            _STATES.c.user_id == user_id,
                        ),
                    )
                )
                .where(*conditions, archived_expr == True)  # noqa: E712
            )
        ).scalar_one()
    )

    source_rows = (
        await session.execute(
            select(
                _JOBS.c.source,
                func.count().label("count"),
                func.max(_JOBS.c.collected_at).label("last_collected_at"),
            )
            .where(*conditions)
            .group_by(_JOBS.c.source)
            .order_by(func.count().desc(), _JOBS.c.source)
        )
    ).all()

    return JobsSection(
        total=total,
        archived=archived,
        by_source=[
            SourceCount(
                source=str(row.source),
                count=int(row._mapping["count"]),
                last_collected_at=row.last_collected_at,
            )
            for row in source_rows
        ],
        by_action=[
            ActionCount(
                action=str(row.action), count=int(row._mapping["count"])
            )
            for row in action_rows
        ],
    )


async def _scores_section(
    session: AsyncSession,
    *,
    user_id: UUID,
    since: datetime | None,
    collected_since: datetime | None,
) -> ScoresSection:
    joined = _SCORES.join(_JOBS, and_(_JOBS.c.id == _SCORES.c.posting_id))
    conditions = [_SCORES.c.user_id == user_id, *_score_conditions(since)]
    listed = listed_conditions(_JOBS.c)

    scored, average, minimum, maximum, tokens, cost = (
        await session.execute(
            select(
                func.count(),
                func.avg(_SCORES.c.score),
                func.min(_SCORES.c.score),
                func.max(_SCORES.c.score),
                func.coalesce(func.sum(_SCORES.c.total_tokens), 0),
                func.sum(_SCORES.c.cost_usd),
            ).select_from(_SCORES).where(*conditions)
        )
    ).one()

    unscored = int(
        (
            await session.execute(
                select(func.count())
                .select_from(
                    _JOBS.outerjoin(
                        _SCORES,
                        and_(
                            _SCORES.c.posting_id == _JOBS.c.id,
                            _SCORES.c.user_id == user_id,
                        ),
                    )
                )
                .where(
                    *_collected_conditions(collected_since),
                    _SCORES.c.posting_id.is_(None),
                )
            )
        ).scalar_one()
    )

    model_rows = (
        await session.execute(
            select(
                _SCORES.c.model,
                _SCORES.c.provider,
                func.count().label("count"),
                func.coalesce(func.sum(_SCORES.c.total_tokens), 0).label("tokens"),
                func.sum(_SCORES.c.cost_usd).label("cost"),
            )
            .where(*conditions)
            .group_by(_SCORES.c.model, _SCORES.c.provider)
            .order_by(func.count().desc(), _SCORES.c.model)
        )
    ).all()

    receipt_rows = (
        await session.execute(
            select(
                _JOBS.c.id,
                _JOBS.c.title,
                _JOBS.c.company,
                _JOBS.c.source,
                _JOBS.c.url,
                closed_expression(_JOBS.c.id).label("closed"),
                _SCORES.c.score,
                _SCORES.c.model,
                _SCORES.c.provider,
                _SCORES.c.total_tokens,
                _SCORES.c.cost_usd,
                _SCORES.c.latency_ms,
                _SCORES.c.updated_at,
            )
            .select_from(joined)
            .where(*conditions, *listed)
            .order_by(_SCORES.c.updated_at.desc(), _JOBS.c.id)
            .limit(RECEIPT_LIMIT)
        )
    ).all()

    return ScoresSection(
        scored=int(scored),
        unscored_collected=unscored,
        average=_float(average),
        minimum=_float(minimum),
        maximum=_float(maximum),
        total_tokens=int(tokens),
        total_cost_usd=_float(cost),
        by_model=[
            ModelCost(
                model=str(row.model),
                provider=str(row.provider),
                count=int(row._mapping["count"]),
                total_tokens=int(row.tokens),
                cost_usd=_float(row.cost),
            )
            for row in model_rows
        ],
        receipts=[
            ScoreReceipt(
                job_id=row.id,
                closed=bool(row.closed),
                title=row.title,
                company=row.company,
                source=row.source,
                url=row.url,
                score=float(row.score),
                model=row.model,
                provider=row.provider,
                total_tokens=row.total_tokens,
                cost_usd=_float(row.cost_usd),
                latency_ms=_float(row.latency_ms),
                scored_at=row.updated_at,
            )
            for row in receipt_rows
        ],
    )


async def _ingest_section(
    session: AsyncSession, *, since: datetime | None, now: datetime
) -> IngestSection:
    listed = listed_conditions(_JOBS.c)
    newest = await session.scalar(select(func.max(_JOBS.c.collected_at)).where(*listed))

    window_start = since if since is not None else now - timedelta(days=DAY_BUCKETS)
    day = func.date(_JOBS.c.first_seen_at).label("day")
    first_rows = (
        await session.execute(
            select(day, func.count().label("count"))
            .where(_JOBS.c.first_seen_at >= window_start, *listed)
            .group_by(day)
        )
    ).all()
    last_day = func.date(_JOBS.c.last_seen_at).label("day")
    last_rows = (
        await session.execute(
            select(last_day, func.count().label("count"))
            .where(_JOBS.c.last_seen_at >= window_start, *listed)
            .group_by(last_day)
        )
    ).all()

    first = {row.day: int(row._mapping["count"]) for row in first_rows}
    last = {row.day: int(row._mapping["count"]) for row in last_rows}
    merged = [
        DayActivity(day=day, first_seen=first.get(day, 0), last_seen=last.get(day, 0))
        for day in sorted(set(first) | set(last))
    ]
    return IngestSection(newest_collected_at=newest, by_day=merged)


async def _runs(
    session: AsyncSession, *, user_id: UUID, since: datetime | None
) -> list[DiscoveryRunSummary]:
    conditions = [_RUNS.c.user_id == user_id]
    if since is not None:
        conditions.append(_RUNS.c.created_at >= since)
    finished = case(
        (_RUNS.c.completed_at.is_not(None), _RUNS.c.completed_at),
        (_RUNS.c.stopped_at.is_not(None), _RUNS.c.stopped_at),
        else_=None,
    )
    rows = (
        await session.execute(
            select(
                _RUNS.c.id,
                _RUNS.c.status,
                _RUNS.c.created_at,
                _RUNS.c.started_at,
                finished.label("finished_at"),
                _RUNS.c.network_calls,
                _RUNS.c.tokens_used,
            )
            .where(*conditions)
            .order_by(_RUNS.c.created_at.desc(), _RUNS.c.id)
            .limit(RUN_LIMIT)
        )
    ).all()
    return [
        DiscoveryRunSummary(
            id=row.id,
            status=str(row.status),
            created_at=row.created_at,
            started_at=row.started_at,
            finished_at=row.finished_at,
            network_calls=int(row.network_calls),
            tokens_used=int(row.tokens_used),
        )
        for row in rows
    ]


@router.get("/api/stats", response_model=StatsView)
async def pipeline_stats(
    request: Request,
    response: Response,
    window: Annotated[StatsWindow, Query()] = "30d",
    user: User = Depends(identity),
) -> StatsView:
    response.headers["Cache-Control"] = "no-store"
    now = datetime.now(UTC)
    since = _since(window, now)
    async with session_scope(user_id=user.id) as session:
        jobs = await _jobs_section(session, user_id=user.id, since=since)
        scores = await _scores_section(
            session, user_id=user.id, since=since, collected_since=since
        )
        ingest = await _ingest_section(session, since=since, now=now)
        runs = await _runs(session, user_id=user.id, since=since)
    return StatsView(
        window=window,
        window_start=since,
        generated_at=now,
        jobs=jobs,
        scores=scores,
        ingest=ingest,
        discovery_runs=runs,
    )


__all__ = ["router", "StatsView", "WINDOW_DAYS"]
