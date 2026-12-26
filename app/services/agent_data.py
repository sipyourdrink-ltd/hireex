"""Honest agent-data persistence: watched companies, signals, queries, probes, hunts.

Every write is per-user and is committed by the caller's ``session_scope``.
Signals and their consumptions are insert-only; a signal's resolution is
grounded to exactly one persisted watched company or it stays unresolved.
Queries are inserted with an enum intent before they can fire, and only a
configured web-search client may fire one. A probe is consulted only when a
model is explicitly supplied; without one the answer is an explicit
``not_configured`` and nothing is cached. Hunt results always copy an existing
posting's own source and URL.

List endpoints use keyset cursors over ``(timestamp, id)`` so a page boundary
cannot duplicate or skip a row, expose bounded facets, and export at most
``MAX_EXPORT_ROWS`` filtered rows.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.tables.agent_data import (
    COMPANY_SOURCES,
    MAX_COMPANY_NAME,
    MAX_QUERY_TEXT,
    PROBE_KINDS,
    QUERY_CHANNELS,
    QUERY_INTENTS,
    AgentProbeRow,
    AgentQueryRow,
    AgentSignalConsumptionRow,
    AgentSignalRow,
    HuntResultRow,
    WatchedCompanyRow,
)
from app.tables.discovery import DiscoveryRunRow, get_run, start_run
from app.tables.jobs import JobPostingRow
from domain.job_query import listed_conditions
from domain.run_state import RunLimits
from domain.sources.removed import removal_list
from domain.sources.signals import (
    SIGNAL_CHANNELS,
    RawSignal,
    SignalClassifier,
    classify_signal,
    normalize_company,
    signal_input_hash,
)

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 50
MAX_FACET_VALUES = 50
MAX_EXPORT_ROWS = 5000
MAX_QUERY_BATCH = 50
MAX_SIGNAL_BATCH = 50
PROBE_TTL = timedelta(days=30)

HUNT_TICK_LIMITS = RunLimits(
    max_wall_seconds=120, max_network_calls=500, max_tokens=5000
)
HUNT_SESSION_LIMITS = RunLimits(
    max_wall_seconds=3600, max_network_calls=5000, max_tokens=50000
)
MAX_SEARCH_CALLS_PER_TICK = 20
SEARCH_RESULTS_PER_CALL = 20

_WHITESPACE = re.compile(r"\s+")
_SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_RESERVED_PROBE_KEYS = frozenset({"model", "tokens", "duration_ms", "deterministic"})


class InvalidCursor(ValueError):
    def __init__(self) -> None:
        super().__init__("cursor is malformed")


class UnknownCompany(LookupError):
    def __init__(self, company_id: UUID) -> None:
        super().__init__(f"watched company {company_id} does not exist")
        self.company_id = company_id


class UnknownSignal(LookupError):
    def __init__(self, signal_id: UUID) -> None:
        super().__init__(f"signal {signal_id} does not exist")
        self.signal_id = signal_id


class UnknownQuery(LookupError):
    def __init__(self, query_id: UUID) -> None:
        super().__init__(f"query {query_id} does not exist")
        self.query_id = query_id


class UnknownPosting(LookupError):
    def __init__(self, posting_id: UUID) -> None:
        super().__init__(f"posting {posting_id} does not exist")
        self.posting_id = posting_id


class SearchClient(Protocol):
    async def search(self, query: str, *, limit: int) -> Sequence[Any]: ...


class ProbeModel(Protocol):
    async def answer(self, *, kind: str, payload: Mapping[str, Any]) -> Any: ...


class CompanyView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    name: str
    source: str | None
    slug: str | None
    created_at: datetime
    updated_at: datetime


class SignalView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    channel: str
    source_url: str
    source_text: str
    mentions: list[str]
    strength: float
    resolution: str
    company_id: UUID | None
    company_name: str | None
    classification: str
    model: str | None
    observed_at: datetime
    created_at: datetime
    consumed_at: datetime | None


class SignalFacets(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channels: dict[str, int]
    resolutions: dict[str, int]
    companies: dict[str, int]


class SignalPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[SignalView]
    next_cursor: str | None
    facets: SignalFacets


class ObserveResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    inserted: int
    duplicates: int
    signals: list[SignalView]


class ConsumptionView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signal_id: UUID
    consumed_at: datetime
    already_consumed: bool


class QueryPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    intent: str
    channel: str
    filters: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=0, ge=0, le=100)


class QueryView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    text: str
    intent: str
    channel: str
    filters: dict[str, Any]
    priority: int
    fired_at: datetime | None
    yield_count: int
    cost_decay: float
    created_at: datetime


class QueryPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[QueryView]
    next_cursor: str | None
    facets: dict[str, dict[str, int]]


class FireOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query_id: UUID
    status: str
    fired: bool
    fired_at: datetime | None
    yield_count: int
    cost_decay: float
    reason: str | None = None


class ProbeView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    kind: str
    input_hash: str
    output: dict[str, Any]
    model: str
    tokens: int | None
    duration_ms: float | None
    created_at: datetime
    expires_at: datetime


class ProbeOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    cached: bool
    probe: ProbeView | None = None
    reason: str | None = None


class ProbePage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ProbeView]
    next_cursor: str | None
    facets: dict[str, dict[str, int]]


class HuntTickLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_wall_seconds: int
    max_network_calls: int
    max_tokens: int
    max_search_calls: int


class HuntView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    status: str
    max_wall_seconds: int
    max_network_calls: int
    max_tokens: int
    tick: HuntTickLimits


class HuntResultView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    run_id: UUID
    query_id: UUID | None
    posting_id: UUID
    source: str
    attribution: str | None = None
    url: str
    created_at: datetime


class HuntResultPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[HuntResultView]
    next_cursor: str | None
    facets: dict[str, dict[str, int]]


def _now(value: datetime | None) -> datetime:
    moment = datetime.now(UTC) if value is None else value
    if not isinstance(moment, datetime):
        raise ValueError("now must be a datetime")
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return moment.astimezone(UTC)


def _limit(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("limit must be an integer")
    if not 1 <= value <= MAX_PAGE_SIZE:
        raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")
    return value


def encode_cursor(observed_at: datetime, identifier: UUID) -> str:
    payload = json.dumps(
        {"t": observed_at.astimezone(UTC).isoformat(), "i": str(identifier)},
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def decode_cursor(token: str) -> tuple[datetime, UUID]:
    if not isinstance(token, str) or not token or len(token) > 512:
        raise InvalidCursor()
    padded = token + "=" * (-len(token) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        moment = datetime.fromisoformat(payload["t"])
        identifier = UUID(payload["i"])
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise InvalidCursor() from None
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise InvalidCursor()
    return moment.astimezone(UTC), identifier


def _keyset(column: Any, identifier: Any, cursor: str | None) -> list[Any]:
    if cursor is None:
        return []
    moment, row_id = decode_cursor(cursor)
    return [or_(column < moment, and_(column == moment, identifier < row_id))]


def _bounded(q: str | None) -> str | None:
    if q is None:
        return None
    if not isinstance(q, str) or not q.strip() or len(q) > 200:
        raise ValueError("q must be non-empty and at most 200 characters")
    return q.strip()


def _pick(row: Any, name: str) -> Any:
    return row.get(name) if isinstance(row, Mapping) else getattr(row, name, None)


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        text_value = "; ".join(str(item) for item in value)
    elif isinstance(value, dict):
        text_value = json.dumps(value, sort_keys=True)
    else:
        text_value = str(value)
    if text_value.startswith(("=", "+", "-", "@", "\t", "\r")):
        text_value = "'" + text_value
    return text_value


def _render_csv(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    for row in rows:
        writer.writerow([_csv_cell(value) for value in row])
    return buffer.getvalue()


def _company_name(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("company name must be a string")
    text_value = unicodedata.normalize("NFKC", value).strip()
    if not text_value or len(text_value) > MAX_COMPANY_NAME:
        raise ValueError(f"company name must be 1 to {MAX_COMPANY_NAME} characters")
    if _CONTROL.search(text_value):
        raise ValueError("company name must not contain control characters")
    return text_value


def _company_view(row: WatchedCompanyRow) -> CompanyView:
    return CompanyView(
        id=row.id,
        name=row.name,
        source=row.source,
        slug=row.slug,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def watch_company(
    session: AsyncSession,
    user_id: UUID,
    name: str,
    *,
    source: str | None = None,
    slug: str | None = None,
    now: datetime | None = None,
) -> CompanyView:
    """Record a watched company; a board slug is only ever an explicit pair."""

    moment = _now(now)
    cleaned = _company_name(name)
    if (source is None) != (slug is None):
        raise ValueError("source and slug must be provided together")
    if source is not None:
        if source not in COMPANY_SOURCES:
            raise ValueError("unrecognized company source")
        if not isinstance(slug, str) or not _SLUG.fullmatch(slug):
            raise ValueError("company board slug is invalid")
    await session.execute(
        pg_insert(WatchedCompanyRow)
        .values(
            user_id=user_id,
            name=cleaned,
            name_key=normalize_company(cleaned),
            source=source,
            slug=slug,
            created_at=moment,
            updated_at=moment,
        )
        .on_conflict_do_nothing(index_elements=["user_id", "name_key"])
    )
    row = await session.scalar(
        select(WatchedCompanyRow).where(
            WatchedCompanyRow.user_id == user_id,
            WatchedCompanyRow.name_key == normalize_company(cleaned),
        )
    )
    if row is None:
        raise RuntimeError("watched company disappeared during insert")
    return _company_view(row)


async def list_companies(session: AsyncSession, user_id: UUID) -> list[CompanyView]:
    rows = await session.scalars(
        select(WatchedCompanyRow)
        .where(WatchedCompanyRow.user_id == user_id)
        .order_by(func.lower(WatchedCompanyRow.name), WatchedCompanyRow.id)
    )
    return [_company_view(row) for row in rows.all()]


async def unwatch_company(
    session: AsyncSession, user_id: UUID, company_id: UUID
) -> None:
    result = await session.execute(
        delete(WatchedCompanyRow).where(
            WatchedCompanyRow.id == company_id, WatchedCompanyRow.user_id == user_id
        )
    )
    if cast("CursorResult[Any]", result).rowcount == 0:
        raise UnknownCompany(company_id)


def _signal_view(
    row: AgentSignalRow,
    company_name: str | None,
    consumed_at: datetime | None = None,
) -> SignalView:
    return SignalView(
        id=row.id,
        channel=row.channel,
        source_url=row.source_url,
        source_text=row.source_text,
        mentions=list(row.mentions),
        strength=float(row.strength),
        resolution=row.resolution,
        company_id=row.company_id,
        company_name=company_name,
        classification=row.classification,
        model=row.model,
        observed_at=row.observed_at,
        created_at=row.created_at,
        consumed_at=consumed_at,
    )


async def observe_signals(
    session: AsyncSession,
    user_id: UUID,
    signals: Sequence[RawSignal],
    *,
    watched: Sequence[str] | None = None,
    classifier: SignalClassifier | None = None,
    run_id: UUID | None = None,
    now: datetime | None = None,
) -> ObserveResult:
    """Append observations, grounding resolution to persisted watched companies."""

    moment = _now(now)
    if isinstance(signals, (str, bytes)) or not isinstance(signals, Sequence):
        raise ValueError("signals must be a sequence of RawSignal")
    if len(signals) > MAX_SIGNAL_BATCH:
        raise ValueError(f"at most {MAX_SIGNAL_BATCH} signals may be observed at once")
    companies = (
        await session.scalars(
            select(WatchedCompanyRow).where(WatchedCompanyRow.user_id == user_id)
        )
    ).all()
    by_key = {row.name_key: row for row in companies}
    watched_names = [row.name for row in companies]
    if not watched_names and watched is not None:
        watched_names = [name for name in watched if isinstance(name, str) and name.strip()]
    if run_id is not None and await get_run(session, user_id, run_id) is None:
        raise ValueError("discovery run does not exist")

    inserted = 0
    duplicates = 0
    views: list[SignalView] = []
    for signal in signals:
        if not isinstance(signal, RawSignal):
            raise ValueError("signals must be a sequence of RawSignal")
        classification = await classify_signal(
            signal, watched_names, classifier=classifier
        )
        row = by_key.get(normalize_company(classification.company or ""))
        if classification.resolution == "resolved" and row is None:
            classification = type(classification)(
                "unresolved", None, "not_configured", None
            )
        identifier = await session.scalar(
            pg_insert(AgentSignalRow)
            .values(
                user_id=user_id,
                run_id=run_id,
                channel=signal.channel,
                source_url=signal.source_url,
                source_text=signal.source_text,
                mentions=list(signal.mentions),
                strength=Decimal(str(signal.strength)),
                resolution=classification.resolution,
                company_id=row.id if row is not None else None,
                classification=classification.classification,
                model=classification.model,
                details=dict(signal.metadata),
                observed_at=signal.observed_at.astimezone(UTC),
                created_at=moment,
            )
            .on_conflict_do_nothing(constraint="agent_signals_user_source_key")
            .returning(AgentSignalRow.id)
        )
        if identifier is None:
            duplicates += 1
            continue
        inserted += 1
        stored = await session.get(AgentSignalRow, identifier)
        if stored is not None:
            views.append(_signal_view(stored, row.name if row is not None else None))
    return ObserveResult(inserted=inserted, duplicates=duplicates, signals=views)


async def consume_signal(
    session: AsyncSession,
    user_id: UUID,
    signal_id: UUID,
    *,
    run_id: UUID | None = None,
    now: datetime | None = None,
) -> ConsumptionView:
    moment = _now(now)
    exists = await session.scalar(
        select(AgentSignalRow.id).where(
            AgentSignalRow.id == signal_id, AgentSignalRow.user_id == user_id
        )
    )
    if exists is None:
        raise UnknownSignal(signal_id)
    inserted = await session.scalar(
        pg_insert(AgentSignalConsumptionRow)
        .values(
            signal_id=signal_id,
            user_id=user_id,
            run_id=run_id,
            consumed_at=moment,
        )
        .on_conflict_do_nothing(index_elements=["signal_id"])
        .returning(AgentSignalConsumptionRow.consumed_at)
    )
    if inserted is not None:
        return ConsumptionView(
            signal_id=signal_id, consumed_at=inserted, already_consumed=False
        )
    existing = await session.scalar(
        select(AgentSignalConsumptionRow.consumed_at).where(
            AgentSignalConsumptionRow.signal_id == signal_id
        )
    )
    if existing is None:
        raise UnknownSignal(signal_id)
    return ConsumptionView(
        signal_id=signal_id, consumed_at=existing, already_consumed=True
    )


def _signal_filters(
    user_id: UUID,
    *,
    channel: str | None,
    resolution: str | None,
    company_id: UUID | None,
    q: str | None,
) -> list[Any]:
    conditions: list[Any] = [AgentSignalRow.user_id == user_id]
    if channel is not None:
        if channel not in (*SIGNAL_CHANNELS, "web_search"):
            raise ValueError("unrecognized signal channel")
        conditions.append(AgentSignalRow.channel == channel)
    if resolution is not None:
        if resolution not in ("resolved", "ambiguous", "unresolved"):
            raise ValueError("unrecognized signal resolution")
        conditions.append(AgentSignalRow.resolution == resolution)
    if company_id is not None:
        conditions.append(AgentSignalRow.company_id == company_id)
    search = _bounded(q)
    if search is not None:
        conditions.append(
            func.lower(AgentSignalRow.source_text).contains(search.lower(), autoescape=True)
        )
    return conditions


async def _facet_dict(
    session: AsyncSession, statement: Any
) -> dict[str, int]:
    rows = (await session.execute(statement.limit(MAX_FACET_VALUES))).all()
    return {str(key): int(count) for key, count in rows if key is not None}


async def _signal_facets(
    session: AsyncSession, conditions: Sequence[Any]
) -> SignalFacets:
    channels = await _facet_dict(
        session,
        select(AgentSignalRow.channel, func.count())
        .where(*conditions)
        .group_by(AgentSignalRow.channel)
        .order_by(func.count().desc(), AgentSignalRow.channel),
    )
    resolutions = await _facet_dict(
        session,
        select(AgentSignalRow.resolution, func.count())
        .where(*conditions)
        .group_by(AgentSignalRow.resolution)
        .order_by(func.count().desc(), AgentSignalRow.resolution),
    )
    companies = await _facet_dict(
        session,
        select(WatchedCompanyRow.name, func.count())
        .join(
            AgentSignalRow,
            and_(
                AgentSignalRow.company_id == WatchedCompanyRow.id,
                AgentSignalRow.user_id == WatchedCompanyRow.user_id,
            ),
        )
        .where(*conditions)
        .group_by(WatchedCompanyRow.name)
        .order_by(func.count().desc(), WatchedCompanyRow.name),
    )
    return SignalFacets(channels=channels, resolutions=resolutions, companies=companies)


async def _signal_rows(
    session: AsyncSession,
    conditions: Sequence[Any],
    *,
    cursor: str | None,
    limit: int,
) -> list[Any]:
    statement = (
        select(
            AgentSignalRow,
            WatchedCompanyRow.name,
            AgentSignalConsumptionRow.consumed_at,
        )
        .outerjoin(
            WatchedCompanyRow,
            and_(
                WatchedCompanyRow.id == AgentSignalRow.company_id,
                WatchedCompanyRow.user_id == AgentSignalRow.user_id,
            ),
        )
        .outerjoin(
            AgentSignalConsumptionRow,
            and_(
                AgentSignalConsumptionRow.signal_id == AgentSignalRow.id,
                AgentSignalConsumptionRow.user_id == AgentSignalRow.user_id,
            ),
        )
        .where(
            *conditions,
            *_keyset(AgentSignalRow.observed_at, AgentSignalRow.id, cursor),
        )
        .order_by(AgentSignalRow.observed_at.desc(), AgentSignalRow.id.desc())
        .limit(limit + 1)
    )
    return list((await session.execute(statement)).all())


async def list_signals(
    session: AsyncSession,
    user_id: UUID,
    *,
    channel: str | None = None,
    resolution: str | None = None,
    company_id: UUID | None = None,
    q: str | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
) -> SignalPage:
    page_size = _limit(limit)
    conditions = _signal_filters(
        user_id, channel=channel, resolution=resolution, company_id=company_id, q=q
    )
    rows = await _signal_rows(session, conditions, cursor=cursor, limit=page_size)
    items = [
        _signal_view(row, name, consumed_at)
        for row, name, consumed_at in rows[:page_size]
    ]
    next_cursor = None
    if len(rows) > page_size:
        next_cursor = encode_cursor(rows[page_size - 1][0].observed_at, rows[page_size - 1][0].id)
    facets = await _signal_facets(session, conditions)
    return SignalPage(items=items, next_cursor=next_cursor, facets=facets)


async def signals_csv(
    session: AsyncSession,
    user_id: UUID,
    *,
    channel: str | None = None,
    resolution: str | None = None,
    company_id: UUID | None = None,
    q: str | None = None,
) -> tuple[str, bool]:
    conditions = _signal_filters(
        user_id, channel=channel, resolution=resolution, company_id=company_id, q=q
    )
    rows = await _signal_rows(
        session, conditions, cursor=None, limit=MAX_EXPORT_ROWS
    )
    truncated = len(rows) > MAX_EXPORT_ROWS
    header = [
        "id",
        "channel",
        "source_url",
        "company",
        "resolution",
        "classification",
        "strength",
        "observed_at",
        "source_text",
    ]
    body = [
        [
            row.id,
            row.channel,
            row.source_url,
            name,
            row.resolution,
            row.classification,
            float(row.strength),
            row.observed_at.isoformat(),
            row.source_text,
        ]
        for row, name, _consumed_at in rows[:MAX_EXPORT_ROWS]
    ]
    return _render_csv(header, body), truncated


def _query_view(row: AgentQueryRow) -> QueryView:
    return QueryView(
        id=row.id,
        text=row.text,
        intent=row.intent,
        channel=row.channel,
        filters=dict(row.filters),
        priority=row.priority,
        fired_at=row.fired_at,
        yield_count=row.yield_count,
        cost_decay=float(row.cost_decay),
        created_at=row.created_at,
    )


def _validated_plan(plan: QueryPlan | Mapping[str, Any]) -> QueryPlan:
    parsed = plan if isinstance(plan, QueryPlan) else QueryPlan.model_validate(plan)
    text_value = parsed.text.strip()
    if not text_value or len(text_value) > MAX_QUERY_TEXT:
        raise ValueError(f"query text must be 1 to {MAX_QUERY_TEXT} characters")
    if _CONTROL.search(text_value):
        raise ValueError("query text must not contain control characters")
    if parsed.intent not in QUERY_INTENTS:
        raise ValueError("query intent must be seed, expansion_probe or recovery")
    if parsed.channel not in QUERY_CHANNELS:
        raise ValueError("query channel is not supported")
    return parsed.model_copy(update={"text": text_value})


async def plan_queries(
    session: AsyncSession,
    user_id: UUID,
    plans: Sequence[QueryPlan | Mapping[str, Any]],
    *,
    run_id: UUID | None = None,
    now: datetime | None = None,
) -> list[QueryView]:
    """Insert consistent query records; firing is a separate, later step."""

    moment = _now(now)
    if isinstance(plans, (str, bytes)) or not isinstance(plans, Sequence):
        raise ValueError("plans must be a sequence of query plans")
    if not 1 <= len(plans) <= MAX_QUERY_BATCH:
        raise ValueError(f"1 to {MAX_QUERY_BATCH} query plans are required")
    validated = [_validated_plan(plan) for plan in plans]
    if run_id is not None and await get_run(session, user_id, run_id) is None:
        raise ValueError("discovery run does not exist")
    for plan in validated:
        await session.execute(
            pg_insert(AgentQueryRow)
            .values(
                user_id=user_id,
                run_id=run_id,
                text=plan.text,
                intent=plan.intent,
                channel=plan.channel,
                filters=plan.filters,
                priority=plan.priority,
                created_at=moment,
                updated_at=moment,
            )
            .on_conflict_do_nothing(constraint="agent_queries_user_text_key")
        )
    views: list[QueryView] = []
    for plan in validated:
        row = await session.scalar(
            select(AgentQueryRow).where(
                AgentQueryRow.user_id == user_id,
                AgentQueryRow.text == plan.text,
                AgentQueryRow.intent == plan.intent,
                AgentQueryRow.channel == plan.channel,
            )
        )
        if row is None:
            raise UnknownQuery(UUID(int=0))
        views.append(_query_view(row))
    return views


def _hit_posting_id(hit: Any) -> UUID | None:
    raw = _pick(hit, "posting_id")
    if isinstance(raw, UUID):
        return raw
    if isinstance(raw, str):
        try:
            return UUID(raw)
        except ValueError:
            return None
    return None


async def fire_query(
    session: AsyncSession,
    user_id: UUID,
    query_id: UUID,
    *,
    search: SearchClient | None = None,
    run_id: UUID | None = None,
    now: datetime | None = None,
) -> FireOutcome:
    """Fire a stored query only through a configured web-search channel."""

    moment = _now(now)
    query = await session.scalar(
        select(AgentQueryRow)
        .where(AgentQueryRow.id == query_id, AgentQueryRow.user_id == user_id)
        .with_for_update()
    )
    if query is None:
        raise UnknownQuery(query_id)
    if query.fired_at is not None:
        return FireOutcome(
            query_id=query.id,
            status="already_fired",
            fired=True,
            fired_at=query.fired_at,
            yield_count=query.yield_count,
            cost_decay=float(query.cost_decay),
        )
    if query.channel != "web_search":
        return FireOutcome(
            query_id=query.id,
            status="unsupported_channel",
            fired=False,
            fired_at=None,
            yield_count=query.yield_count,
            cost_decay=float(query.cost_decay),
            reason="only a configured web-search channel can fire a query",
        )
    if search is None:
        return FireOutcome(
            query_id=query.id,
            status="not_configured",
            fired=False,
            fired_at=None,
            yield_count=query.yield_count,
            cost_decay=float(query.cost_decay),
            reason="no web-search client is configured",
        )

    hits = list(
        await search.search(query.text, limit=SEARCH_RESULTS_PER_CALL)
    )[:MAX_SEARCH_CALLS_PER_TICK]
    candidate_ids = [
        identifier
        for identifier in (_hit_posting_id(hit) for hit in hits)
        if identifier is not None
    ]
    existing: set[UUID] = set()
    if candidate_ids:
        existing = set(
            (
                await session.scalars(
                    select(JobPostingRow.id).where(
                        JobPostingRow.id.in_(candidate_ids), *listed_conditions(JobPostingRow)
                    )
                )
            ).all()
        )
    yield_count = len(existing)
    if run_id is not None:
        for posting_id in sorted(existing, key=str):
            await record_hunt_result(
                session,
                user_id,
                run_id=run_id,
                posting_id=posting_id,
                query_id=query.id,
                now=moment,
            )
    query.fired_at = moment
    query.yield_count = yield_count
    query.cost_decay = (
        Decimal("1.0")
        if yield_count > 0
        else max(Decimal("0.1"), Decimal(query.cost_decay) * Decimal("0.5"))
    )
    query.updated_at = moment
    return FireOutcome(
        query_id=query.id,
        status="fired",
        fired=True,
        fired_at=moment,
        yield_count=yield_count,
        cost_decay=float(query.cost_decay),
    )


async def list_queries(
    session: AsyncSession,
    user_id: UUID,
    *,
    intent: str | None = None,
    channel: str | None = None,
    fired: bool | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
) -> QueryPage:
    page_size = _limit(limit)
    conditions: list[Any] = [AgentQueryRow.user_id == user_id]
    if intent is not None:
        if intent not in QUERY_INTENTS:
            raise ValueError("unrecognized query intent")
        conditions.append(AgentQueryRow.intent == intent)
    if channel is not None:
        if channel not in QUERY_CHANNELS:
            raise ValueError("unrecognized query channel")
        conditions.append(AgentQueryRow.channel == channel)
    if fired is not None:
        conditions.append(
            AgentQueryRow.fired_at.is_not(None) if fired else AgentQueryRow.fired_at.is_(None)
        )
    statement = (
        select(AgentQueryRow)
        .where(*conditions, *_keyset(AgentQueryRow.created_at, AgentQueryRow.id, cursor))
        .order_by(AgentQueryRow.created_at.desc(), AgentQueryRow.id.desc())
        .limit(page_size + 1)
    )
    rows = list((await session.scalars(statement)).all())
    next_cursor = None
    if len(rows) > page_size:
        next_cursor = encode_cursor(rows[page_size - 1].created_at, rows[page_size - 1].id)
    facets = {
        "intents": await _facet_dict(
            session,
            select(AgentQueryRow.intent, func.count())
            .where(*conditions)
            .group_by(AgentQueryRow.intent)
            .order_by(func.count().desc(), AgentQueryRow.intent),
        ),
        "channels": await _facet_dict(
            session,
            select(AgentQueryRow.channel, func.count())
            .where(*conditions)
            .group_by(AgentQueryRow.channel)
            .order_by(func.count().desc(), AgentQueryRow.channel),
        ),
    }
    return QueryPage(
        items=[_query_view(row) for row in rows[:page_size]],
        next_cursor=next_cursor,
        facets=facets,
    )


async def queries_csv(
    session: AsyncSession,
    user_id: UUID,
    *,
    intent: str | None = None,
    channel: str | None = None,
) -> tuple[str, bool]:
    conditions: list[Any] = [AgentQueryRow.user_id == user_id]
    if intent is not None:
        conditions.append(AgentQueryRow.intent == intent)
    if channel is not None:
        conditions.append(AgentQueryRow.channel == channel)
    rows = list(
        (
            await session.scalars(
                select(AgentQueryRow)
                .where(*conditions)
                .order_by(AgentQueryRow.created_at.desc(), AgentQueryRow.id.desc())
                .limit(MAX_EXPORT_ROWS + 1)
            )
        ).all()
    )
    truncated = len(rows) > MAX_EXPORT_ROWS
    header = ["id", "text", "intent", "channel", "fired_at", "yield_count", "cost_decay"]
    body = [
        [
            row.id,
            row.text,
            row.intent,
            row.channel,
            row.fired_at.isoformat() if row.fired_at else "",
            row.yield_count,
            float(row.cost_decay),
        ]
        for row in rows[:MAX_EXPORT_ROWS]
    ]
    return _render_csv(header, body), truncated


def _probe_view(row: AgentProbeRow) -> ProbeView:
    return ProbeView(
        id=row.id,
        kind=row.kind,
        input_hash=row.input_hash,
        output=dict(row.output),
        model=row.model,
        tokens=row.tokens,
        duration_ms=float(row.duration_ms) if row.duration_ms is not None else None,
        created_at=row.created_at,
        expires_at=row.expires_at,
    )


def _probe_result(result: Any) -> tuple[dict[str, Any], str, int | None, float | None, bool]:
    if not isinstance(result, Mapping):
        raise ValueError("probe model returned a malformed answer")
    nested = result.get("output")
    output_source = nested if isinstance(nested, Mapping) else result
    output = {
        str(key): value
        for key, value in output_source.items()
        if not (output_source is result and key in _RESERVED_PROBE_KEYS)
    }
    model = result.get("model")
    model_name = model[:120] if isinstance(model, str) and model else "unknown"
    tokens = result.get("tokens")
    token_count = (
        tokens
        if isinstance(tokens, int) and not isinstance(tokens, bool) and tokens >= 0
        else None
    )
    duration = result.get("duration_ms")
    duration_ms = (
        float(duration)
        if isinstance(duration, (int, float))
        and not isinstance(duration, bool)
        and float(duration) >= 0
        else None
    )
    return output, model_name, token_count, duration_ms, bool(result.get("deterministic"))


async def resolve_probe(
    session: AsyncSession,
    user_id: UUID,
    *,
    kind: str,
    payload: Mapping[str, Any],
    model: ProbeModel | None = None,
    run_id: UUID | None = None,
    now: datetime | None = None,
) -> ProbeOutcome:
    """Answer a probe from a fresh cache, an explicit model, or nowhere."""

    moment = _now(now)
    if kind not in PROBE_KINDS:
        raise ValueError("unrecognized probe kind")
    if not isinstance(payload, Mapping):
        raise ValueError("probe payload must be a mapping")
    try:
        bounded_payload = json.loads(json.dumps(dict(payload), default=str, sort_keys=True))
    except (TypeError, ValueError):
        raise ValueError("probe payload must be JSON-serializable") from None
    input_hash = signal_input_hash(kind, bounded_payload)

    cached = await session.scalar(
        select(AgentProbeRow).where(
            AgentProbeRow.user_id == user_id,
            AgentProbeRow.kind == kind,
            AgentProbeRow.input_hash == input_hash,
            AgentProbeRow.expires_at > moment,
        )
    )
    if cached is not None:
        return ProbeOutcome(status="answered", cached=True, probe=_probe_view(cached))
    if model is None:
        return ProbeOutcome(
            status="not_configured",
            cached=False,
            reason="no model is configured",
        )

    try:
        answer = await model.answer(kind=kind, payload=bounded_payload)
        output, model_name, tokens, duration_ms, deterministic = _probe_result(answer)
    except Exception:
        return ProbeOutcome(
            status="error", cached=False, reason="probe model failed"
        )
    if deterministic:
        return ProbeOutcome(
            status="fallback",
            cached=False,
            reason="deterministic fallback is not a cached model answer",
        )

    expires_at = moment + PROBE_TTL
    await session.execute(
        pg_insert(AgentProbeRow)
        .values(
            user_id=user_id,
            run_id=run_id,
            kind=kind,
            input_hash=input_hash,
            output=output,
            model=model_name,
            tokens=tokens,
            duration_ms=duration_ms,
            created_at=moment,
            expires_at=expires_at,
        )
        .on_conflict_do_update(
            constraint="agent_probes_user_input_key",
            set_={
                "run_id": run_id,
                "output": output,
                "model": model_name,
                "tokens": tokens,
                "duration_ms": duration_ms,
                "created_at": moment,
                "expires_at": expires_at,
            },
        )
    )
    row = await session.scalar(
        select(AgentProbeRow).where(
            AgentProbeRow.user_id == user_id,
            AgentProbeRow.kind == kind,
            AgentProbeRow.input_hash == input_hash,
        )
    )
    if row is None:
        return ProbeOutcome(status="error", cached=False, reason="probe was not stored")
    return ProbeOutcome(status="answered", cached=False, probe=_probe_view(row))


async def list_probes(
    session: AsyncSession,
    user_id: UUID,
    *,
    kind: str | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
) -> ProbePage:
    page_size = _limit(limit)
    conditions: list[Any] = [AgentProbeRow.user_id == user_id]
    if kind is not None:
        if kind not in PROBE_KINDS:
            raise ValueError("unrecognized probe kind")
        conditions.append(AgentProbeRow.kind == kind)
    rows = list(
        (
            await session.scalars(
                select(AgentProbeRow)
                .where(*conditions, *_keyset(AgentProbeRow.created_at, AgentProbeRow.id, cursor))
                .order_by(AgentProbeRow.created_at.desc(), AgentProbeRow.id.desc())
                .limit(page_size + 1)
            )
        ).all()
    )
    next_cursor = None
    if len(rows) > page_size:
        next_cursor = encode_cursor(rows[page_size - 1].created_at, rows[page_size - 1].id)
    facets = {
        "kinds": await _facet_dict(
            session,
            select(AgentProbeRow.kind, func.count())
            .where(*conditions)
            .group_by(AgentProbeRow.kind)
            .order_by(func.count().desc(), AgentProbeRow.kind),
        )
    }
    return ProbePage(
        items=[_probe_view(row) for row in rows[:page_size]],
        next_cursor=next_cursor,
        facets=facets,
    )


async def probes_csv(
    session: AsyncSession, user_id: UUID, *, kind: str | None = None
) -> tuple[str, bool]:
    conditions: list[Any] = [AgentProbeRow.user_id == user_id]
    if kind is not None:
        conditions.append(AgentProbeRow.kind == kind)
    rows = list(
        (
            await session.scalars(
                select(AgentProbeRow)
                .where(*conditions)
                .order_by(AgentProbeRow.created_at.desc(), AgentProbeRow.id.desc())
                .limit(MAX_EXPORT_ROWS + 1)
            )
        ).all()
    )
    truncated = len(rows) > MAX_EXPORT_ROWS
    header = ["id", "kind", "input_hash", "model", "tokens", "created_at", "expires_at"]
    body = [
        [
            row.id,
            row.kind,
            row.input_hash,
            row.model,
            row.tokens,
            row.created_at.isoformat(),
            row.expires_at.isoformat(),
        ]
        for row in rows[:MAX_EXPORT_ROWS]
    ]
    return _render_csv(header, body), truncated


def _hunt_view(row: DiscoveryRunRow) -> HuntView:
    return HuntView(
        run_id=row.id,
        status=row.status,
        max_wall_seconds=row.max_wall_seconds,
        max_network_calls=row.max_network_calls,
        max_tokens=row.max_tokens,
        tick=HuntTickLimits(
            max_wall_seconds=HUNT_TICK_LIMITS.max_wall_seconds,
            max_network_calls=HUNT_TICK_LIMITS.max_network_calls,
            max_tokens=HUNT_TICK_LIMITS.max_tokens,
            max_search_calls=MAX_SEARCH_CALLS_PER_TICK,
        ),
    )


async def create_hunt(
    session: AsyncSession, user_id: UUID, *, now: datetime | None = None
) -> HuntView:
    moment = _now(now)
    run = await start_run(session, user_id, limits=HUNT_SESSION_LIMITS, now=moment)
    return _hunt_view(run)


def _hunt_result_view(row: HuntResultRow, attribution: str | None) -> HuntResultView:
    return HuntResultView(
        id=row.id,
        run_id=row.run_id,
        query_id=row.query_id,
        posting_id=row.posting_id,
        source=row.source,
        attribution=attribution,
        url=row.url,
        created_at=row.created_at,
    )


async def record_hunt_result(
    session: AsyncSession,
    user_id: UUID,
    *,
    run_id: UUID,
    posting_id: UUID,
    query_id: UUID | None = None,
    source: str | None = None,
    company_id: UUID | None = None,
    now: datetime | None = None,
) -> HuntResultView:
    """Link a hunt outcome to an existing posting's own source and URL."""

    moment = _now(now)
    if await get_run(session, user_id, run_id) is None:
        raise ValueError("discovery run does not exist")
    posting = await session.get(JobPostingRow, posting_id)
    if posting is None or removal_list().posting(posting.source, posting.company, posting.url):
        raise UnknownPosting(posting_id)
    if source is not None and source != posting.source:
        raise ValueError("hunt result source must match the posting source")
    if query_id is not None:
        owned = await session.scalar(
            select(AgentQueryRow.id).where(
                AgentQueryRow.id == query_id, AgentQueryRow.user_id == user_id
            )
        )
        if owned is None:
            raise UnknownQuery(query_id)
    if company_id is not None:
        owned_company = await session.scalar(
            select(WatchedCompanyRow.id).where(
                WatchedCompanyRow.id == company_id,
                WatchedCompanyRow.user_id == user_id,
            )
        )
        if owned_company is None:
            raise UnknownCompany(company_id)

    inserted = await session.scalar(
        pg_insert(HuntResultRow)
        .values(
            user_id=user_id,
            run_id=run_id,
            query_id=query_id,
            company_id=company_id,
            posting_id=posting.id,
            source=posting.source,
            url=posting.url,
            created_at=moment,
        )
        .on_conflict_do_nothing(constraint="hunt_results_user_posting_key")
        .returning(HuntResultRow.id)
    )
    row = None
    if inserted is not None:
        row = await session.get(HuntResultRow, inserted)
    if row is None:
        row = await session.scalar(
            select(HuntResultRow).where(
                HuntResultRow.user_id == user_id, HuntResultRow.posting_id == posting.id
            )
        )
    if row is None:
        raise UnknownPosting(posting_id)
    return _hunt_result_view(row, posting.attribution)


async def _credits(session: AsyncSession, rows: Sequence[HuntResultRow]) -> dict[UUID, str]:
    """Each result's source credit, read from the posting it points at."""

    found = await session.execute(
        select(JobPostingRow.id, JobPostingRow.attribution).where(
            JobPostingRow.id.in_({row.posting_id for row in rows})
        )
    )
    return {posting_id: attribution for posting_id, attribution in found if attribution}


def _listed_hunt_results() -> list[Any]:
    """Hide results whose posting belongs to a removed employer."""

    listed = listed_conditions(JobPostingRow)
    if not listed:
        return []
    return [HuntResultRow.posting_id.in_(select(JobPostingRow.id).where(*listed))]


async def list_hunt_results(
    session: AsyncSession,
    user_id: UUID,
    *,
    run_id: UUID | None = None,
    query_id: UUID | None = None,
    source: str | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_PAGE_SIZE,
) -> HuntResultPage:
    page_size = _limit(limit)
    conditions: list[Any] = [HuntResultRow.user_id == user_id, *_listed_hunt_results()]
    if run_id is not None:
        conditions.append(HuntResultRow.run_id == run_id)
    if query_id is not None:
        conditions.append(HuntResultRow.query_id == query_id)
    if source is not None:
        conditions.append(HuntResultRow.source == source)
    rows = list(
        (
            await session.scalars(
                select(HuntResultRow)
                .where(*conditions, *_keyset(HuntResultRow.created_at, HuntResultRow.id, cursor))
                .order_by(HuntResultRow.created_at.desc(), HuntResultRow.id.desc())
                .limit(page_size + 1)
            )
        ).all()
    )
    next_cursor = None
    if len(rows) > page_size:
        next_cursor = encode_cursor(rows[page_size - 1].created_at, rows[page_size - 1].id)
    facets = {
        "sources": await _facet_dict(
            session,
            select(HuntResultRow.source, func.count())
            .where(*conditions)
            .group_by(HuntResultRow.source)
            .order_by(func.count().desc(), HuntResultRow.source),
        )
    }
    credits = await _credits(session, rows[:page_size])
    return HuntResultPage(
        items=[_hunt_result_view(row, credits.get(row.posting_id)) for row in rows[:page_size]],
        next_cursor=next_cursor,
        facets=facets,
    )


async def hunt_results_csv(
    session: AsyncSession,
    user_id: UUID,
    *,
    run_id: UUID | None = None,
    source: str | None = None,
) -> tuple[str, bool]:
    conditions: list[Any] = [HuntResultRow.user_id == user_id, *_listed_hunt_results()]
    if run_id is not None:
        conditions.append(HuntResultRow.run_id == run_id)
    if source is not None:
        conditions.append(HuntResultRow.source == source)
    rows = list(
        (
            await session.scalars(
                select(HuntResultRow)
                .where(*conditions)
                .order_by(HuntResultRow.created_at.desc(), HuntResultRow.id.desc())
                .limit(MAX_EXPORT_ROWS + 1)
            )
        ).all()
    )
    truncated = len(rows) > MAX_EXPORT_ROWS
    credits = await _credits(session, rows[:MAX_EXPORT_ROWS])
    header = [
        "id", "run_id", "query_id", "posting_id", "source", "attribution", "url", "created_at"
    ]
    body = [
        [
            row.id,
            row.run_id,
            row.query_id,
            row.posting_id,
            row.source,
            credits.get(row.posting_id),
            row.url,
            row.created_at.isoformat(),
        ]
        for row in rows[:MAX_EXPORT_ROWS]
    ]
    return _render_csv(header, body), truncated


# Keep the enum constants importable from this module for routes and tests.
__all__ = [
    "DEFAULT_PAGE_SIZE",
    "HUNT_SESSION_LIMITS",
    "HUNT_TICK_LIMITS",
    "MAX_EXPORT_ROWS",
    "MAX_PAGE_SIZE",
    "MAX_SEARCH_CALLS_PER_TICK",
    "PROBE_KINDS",
    "PROBE_TTL",
    "QUERY_CHANNELS",
    "QUERY_INTENTS",
    "CompanyView",
    "ConsumptionView",
    "FireOutcome",
    "HuntResultPage",
    "HuntResultView",
    "HuntView",
    "InvalidCursor",
    "ObserveResult",
    "ProbeModel",
    "ProbeOutcome",
    "ProbePage",
    "ProbeView",
    "QueryPage",
    "QueryPlan",
    "QueryView",
    "SearchClient",
    "SignalFacets",
    "SignalPage",
    "SignalView",
    "UnknownCompany",
    "UnknownPosting",
    "UnknownQuery",
    "UnknownSignal",
    "consume_signal",
    "create_hunt",
    "decode_cursor",
    "encode_cursor",
    "fire_query",
    "hunt_results_csv",
    "list_companies",
    "list_hunt_results",
    "list_probes",
    "list_queries",
    "list_signals",
    "observe_signals",
    "plan_queries",
    "probes_csv",
    "queries_csv",
    "record_hunt_result",
    "resolve_probe",
    "signals_csv",
    "unwatch_company",
    "watch_company",
]
