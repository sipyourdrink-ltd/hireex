"""Agent-data endpoints: watched companies, signals, queries, probes, hunts.

Signals are observations written by the discovery pipeline; users may read them
and mark them consumed but cannot create or edit one. Queries must be inserted
with a valid intent before firing, and a query fires only when a web-search
client is explicitly configured. Probes call a model only when one is injected;
otherwise the answer is an explicit ``not_configured``. Hunt results reference a
real posting and copy that posting's source and URL.

Optional collaboration points live on ``app.state``:
``agent_search_client``, ``agent_probe_model``, ``signal_classifier`` and
``signal_registry_factory``. Absent values are reported, never substituted.
"""

from __future__ import annotations

import os
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.auth import identity
from app.db import session_scope
from app.demo import require_not_demo
from app.services.agent_data import (
    DEFAULT_PAGE_SIZE,
    PROBE_KINDS,
    CompanyView,
    ConsumptionView,
    FireOutcome,
    HuntResultPage,
    HuntResultView,
    HuntView,
    InvalidCursor,
    ProbeModel,
    ProbeOutcome,
    ProbePage,
    QueryPage,
    QueryPlan,
    QueryView,
    SearchClient,
    SignalPage,
    consume_signal,
    create_hunt,
    fire_query,
    hunt_results_csv,
    list_companies,
    list_hunt_results,
    list_probes,
    list_queries,
    list_signals,
    observe_signals,
    plan_queries,
    probes_csv,
    queries_csv,
    record_hunt_result,
    resolve_probe,
    signals_csv,
    unwatch_company,
    watch_company,
)
from app.tables.identity import User
from domain.sources.signals import SignalFetchRequest, SignalReport

router = APIRouter()

DEFAULT_CONTACT = "https://hireex.local"

_CSV_HEADERS = {"Cache-Control": "no-store"}


class CompanyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    source: Literal["greenhouse", "lever", "ashby"] | None = None
    slug: str | None = None


class CompanyList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[CompanyView]


class SignalConsume(BaseModel):
    model_config = ConfigDict(extra="forbid")

    signal_ids: list[UUID] = Field(min_length=1, max_length=50)


class SignalConsumeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ConsumptionView]


class SignalCollect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Literal["hn", "funding_rss"]
    query: str | None = None
    feed: str | None = None


class SignalCollectView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    observed: int
    deduplicated: int
    requests_made: int
    failures: list[dict[str, str]]
    signals: list[dict[str, Any]]


class QueryBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[QueryPlan] = Field(min_length=1, max_length=50)


class QueryList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[QueryView]


class ProbeResolve(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: str
    payload: dict[str, Any] = Field(default_factory=dict)


class HuntResultCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    posting_id: UUID
    query_id: UUID | None = None
    source: str | None = None
    company_id: UUID | None = None


def _model(request: Request) -> ProbeModel | None:
    candidate = getattr(request.app.state, "agent_probe_model", None)
    return candidate if candidate is not None else None


def _search(request: Request) -> SearchClient | None:
    candidate = getattr(request.app.state, "agent_search_client", None)
    return candidate if candidate is not None else None


def _classifier(request: Request) -> Any:
    return getattr(request.app.state, "signal_classifier", None)


def _http_error(error: Exception) -> HTTPException:
    if isinstance(error, InvalidCursor):
        return HTTPException(status_code=400, detail=str(error), headers=dict(_CSV_HEADERS))
    if isinstance(error, LookupError):
        return HTTPException(status_code=404, detail=str(error), headers=dict(_CSV_HEADERS))
    if isinstance(error, ValueError):
        return HTTPException(status_code=400, detail=str(error), headers=dict(_CSV_HEADERS))
    raise error


def _csv_response(content: str, filename: str, truncated: bool) -> Response:
    headers = {
        "Cache-Control": "no-store",
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Export-Truncated": "true" if truncated else "false",
    }
    return Response(content=content, media_type="text/csv; charset=utf-8", headers=headers)


@router.post("/api/agent/companies", response_model=CompanyView)
async def create_company(
    body: CompanyCreate,
    request: Request,
    user: User = Depends(identity),
) -> CompanyView:
    require_not_demo(request)
    try:
        async with session_scope(user_id=user.id) as session:
            return await watch_company(
                session,
                user.id,
                body.name,
                source=body.source,
                slug=body.slug,
            )
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error


@router.get("/api/agent/companies", response_model=CompanyList)
async def companies(user: User = Depends(identity)) -> CompanyList:
    async with session_scope(user_id=user.id) as session:
        return CompanyList(items=await list_companies(session, user.id))


@router.delete("/api/agent/companies/{company_id}", status_code=204)
async def delete_company(
    company_id: UUID, request: Request, user: User = Depends(identity)
) -> Response:
    require_not_demo(request)
    try:
        async with session_scope(user_id=user.id) as session:
            await unwatch_company(session, user.id, company_id)
    except LookupError as error:
        raise _http_error(error) from error
    return Response(status_code=204, headers=dict(_CSV_HEADERS))


@router.post("/api/agent/signals/collect", response_model=SignalCollectView)
async def collect_signals(
    body: SignalCollect,
    request: Request,
    user: User = Depends(identity),
) -> SignalCollectView:
    require_not_demo(request)
    factory = getattr(request.app.state, "signal_registry_factory", None)
    async with session_scope(user_id=user.id) as session:
        companies = await list_companies(session, user.id)
        if factory is None:
            return SignalCollectView(
                status="not_configured",
                observed=0,
                deduplicated=0,
                requests_made=0,
                failures=[],
                signals=[],
            )
        contact = os.environ.get("HIREEX_CONTACT", DEFAULT_CONTACT)
        registry = factory(contact, [company.name for company in companies])
        try:
            report: SignalReport = await registry.collect(
                [
                    SignalFetchRequest(
                        channel=body.channel, query=body.query, feed=body.feed
                    )
                ]
            )
        finally:
            await registry.aclose()
        observed = await observe_signals(
            session,
            user.id,
            report.signals,
            watched=[company.name for company in companies],
            classifier=_classifier(request),
        )
    return SignalCollectView(
        status="collected" if report.signals else "empty",
        observed=observed.inserted,
        deduplicated=observed.duplicates,
        requests_made=report.requests_made,
        failures=[
            {"channel": failure.channel, "reason": failure.reason}
            for failure in report.failures
        ],
        signals=[
            {
                "id": str(signal.id),
                "channel": signal.channel,
                "resolution": signal.resolution,
                "company_id": str(signal.company_id) if signal.company_id else None,
            }
            for signal in observed.signals
        ],
    )


@router.get("/api/agent/signals/export.csv")
async def export_signals(
    user: User = Depends(identity),
    channel: str | None = None,
    resolution: str | None = None,
    company_id: UUID | None = None,
    q: str | None = None,
) -> Response:
    try:
        async with session_scope(user_id=user.id) as session:
            content, truncated = await signals_csv(
                session,
                user.id,
                channel=channel,
                resolution=resolution,
                company_id=company_id,
                q=q,
            )
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error
    return _csv_response(content, "signals.csv", truncated)


@router.get("/api/agent/signals", response_model=SignalPage)
async def signals(
    response: Response,
    user: User = Depends(identity),
    channel: str | None = None,
    resolution: str | None = None,
    company_id: UUID | None = None,
    q: str | None = None,
    cursor: str | None = None,
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=50),
) -> SignalPage:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with session_scope(user_id=user.id) as session:
            return await list_signals(
                session,
                user.id,
                channel=channel,
                resolution=resolution,
                company_id=company_id,
                q=q,
                cursor=cursor,
                limit=limit,
            )
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error


@router.post("/api/agent/signals/consume", response_model=SignalConsumeResult)
async def consume_signals(
    body: SignalConsume, request: Request, user: User = Depends(identity)
) -> SignalConsumeResult:
    require_not_demo(request)
    try:
        async with session_scope(user_id=user.id) as session:
            items = [
                await consume_signal(session, user.id, signal_id)
                for signal_id in body.signal_ids
            ]
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error
    return SignalConsumeResult(items=items)


@router.post("/api/agent/queries", response_model=QueryList)
async def create_queries(
    body: QueryBatch | QueryPlan, request: Request, user: User = Depends(identity)
) -> QueryList:
    require_not_demo(request)
    plans = body.items if isinstance(body, QueryBatch) else [body]
    try:
        async with session_scope(user_id=user.id) as session:
            items = await plan_queries(session, user.id, plans)
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error
    return QueryList(items=items)


@router.get("/api/agent/queries/export.csv")
async def export_queries(
    user: User = Depends(identity),
    intent: str | None = None,
    channel: str | None = None,
) -> Response:
    try:
        async with session_scope(user_id=user.id) as session:
            content, truncated = await queries_csv(
                session, user.id, intent=intent, channel=channel
            )
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error
    return _csv_response(content, "queries.csv", truncated)


@router.get("/api/agent/queries", response_model=QueryPage)
async def queries(
    response: Response,
    user: User = Depends(identity),
    intent: str | None = None,
    channel: str | None = None,
    fired: bool | None = None,
    cursor: str | None = None,
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=50),
) -> QueryPage:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with session_scope(user_id=user.id) as session:
            return await list_queries(
                session,
                user.id,
                intent=intent,
                channel=channel,
                fired=fired,
                cursor=cursor,
                limit=limit,
            )
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error


@router.post("/api/agent/queries/{query_id}/fire", response_model=FireOutcome)
async def fire(
    query_id: UUID, request: Request, user: User = Depends(identity)
) -> FireOutcome:
    require_not_demo(request)
    try:
        async with session_scope(user_id=user.id) as session:
            return await fire_query(
                session, user.id, query_id, search=_search(request)
            )
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error


@router.post("/api/agent/probes/resolve", response_model=ProbeOutcome)
async def resolve(
    body: ProbeResolve, request: Request, user: User = Depends(identity)
) -> ProbeOutcome:
    require_not_demo(request)
    if body.kind not in PROBE_KINDS:
        raise HTTPException(status_code=400, detail="unrecognized probe kind")
    try:
        async with session_scope(user_id=user.id) as session:
            return await resolve_probe(
                session,
                user.id,
                kind=body.kind,
                payload=body.payload,
                model=_model(request),
            )
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error


@router.get("/api/agent/probes/export.csv")
async def export_probes(
    user: User = Depends(identity), kind: str | None = None
) -> Response:
    try:
        async with session_scope(user_id=user.id) as session:
            content, truncated = await probes_csv(session, user.id, kind=kind)
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error
    return _csv_response(content, "probes.csv", truncated)


@router.get("/api/agent/probes", response_model=ProbePage)
async def probes(
    response: Response,
    user: User = Depends(identity),
    kind: str | None = None,
    cursor: str | None = None,
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=50),
) -> ProbePage:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with session_scope(user_id=user.id) as session:
            return await list_probes(
                session, user.id, kind=kind, cursor=cursor, limit=limit
            )
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error


@router.post("/api/agent/hunts", response_model=HuntView)
async def start_hunt(request: Request, user: User = Depends(identity)) -> HuntView:
    require_not_demo(request)
    async with session_scope(user_id=user.id) as session:
        return await create_hunt(session, user.id)


@router.post("/api/agent/hunts/{run_id}/results", response_model=HuntResultView)
async def add_hunt_result(
    run_id: UUID, body: HuntResultCreate, request: Request, user: User = Depends(identity)
) -> HuntResultView:
    require_not_demo(request)
    try:
        async with session_scope(user_id=user.id) as session:
            return await record_hunt_result(
                session,
                user.id,
                run_id=run_id,
                posting_id=body.posting_id,
                query_id=body.query_id,
                source=body.source,
                company_id=body.company_id,
            )
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error


@router.get("/api/agent/hunts/{run_id}/results/export.csv")
async def export_hunt_results(
    run_id: UUID, user: User = Depends(identity), source: str | None = None
) -> Response:
    try:
        async with session_scope(user_id=user.id) as session:
            content, truncated = await hunt_results_csv(
                session, user.id, run_id=run_id, source=source
            )
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error
    return _csv_response(content, "hunt-results.csv", truncated)


@router.get("/api/agent/hunts/{run_id}/results", response_model=HuntResultPage)
async def hunt_results(
    run_id: UUID,
    response: Response,
    user: User = Depends(identity),
    cursor: str | None = None,
    limit: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=50),
) -> HuntResultPage:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with session_scope(user_id=user.id) as session:
            return await list_hunt_results(
                session, user.id, run_id=run_id, cursor=cursor, limit=limit
            )
    except (ValueError, LookupError) as error:
        raise _http_error(error) from error


__all__ = ["router"]
