"""Read-only job list, detail, facets, stats, and digest endpoints.

Every route resolves the caller first, then applies the caller's own settings for
blocked companies for this request only. Queries run in a transaction stamped
with that caller's identity, so per-user action and archive pivots are subject to
row-level security. Invalid sort, direction, work type, action, range, or page
values are answered with a controlled ``400`` through the shared filter
dependency; malformed query parameter types rejected by FastAPI parsing remain
``422``; an unknown job id is ``404``. ``direction`` is accepted only with the
``posted``, ``adjusted``, or ``raw`` sort. Facet groups are bounded and report
truncation rather than silently dropping values.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import ValidationError

from app.auth import identity
from app.db import session_scope
from app.requirement_evidence import EvidenceContext, EvidenceStore
from app.tables.discovery import RunNotFound
from app.tables.identity import User
from domain.claim_identity import CLAIM_PATTERN
from domain.job_query import (
    DEFAULT_SORT,
    JobDetail,
    JobDigest,
    JobFacets,
    JobFilter,
    JobPage,
    JobStats,
    query_digest,
    query_facets,
    query_job_detail,
    query_jobs,
    query_stats,
)

router = APIRouter()


def _invalid_query(error: ValidationError) -> HTTPException:
    details = "; ".join(
        f"{'.'.join(str(part) for part in item['loc']) or 'query'}: {item['msg']}"
        for item in error.errors(include_url=False)
    )
    return HTTPException(status_code=400, detail=details or "invalid job query")


def job_filter(
    q: str | None = None,
    role: str | None = None,
    company: str | None = None,
    company_exact: str | None = None,
    source: str | None = None,
    work_type: str | None = None,
    location: str | None = None,
    posted_from: datetime | None = None,
    posted_to: datetime | None = None,
    collected_from: datetime | None = None,
    collected_to: datetime | None = None,
    action: str | None = None,
    archived: bool | None = None,
    closed: bool | None = None,
    min_score: float | None = None,
    max_score: float | None = None,
    sort: str = DEFAULT_SORT,
    direction: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> JobFilter:
    try:
        return JobFilter.model_validate(
            {
                "q": q,
                "role": role,
                "company": company,
                "company_exact": company_exact,
                "source": source,
                "work_type": work_type,
                "location": location,
                "posted_from": posted_from,
                "posted_to": posted_to,
                "collected_from": collected_from,
                "collected_to": collected_to,
                "action": action,
                "archived": archived,
                "closed": closed,
                "min_score": min_score,
                "max_score": max_score,
                "sort": sort,
                "direction": direction,
                "page": page,
                "page_size": page_size,
            }
        )
    except ValidationError as error:
        raise _invalid_query(error) from error


async def _effective_filter(request: Request, user: User, filter: JobFilter) -> JobFilter:
    settings = await request.app.state.settings_store.get(user.id)
    return filter.with_blocked(settings.blocked_companies)


@router.get("/api/jobs/facets", response_model=JobFacets)
async def jobs_facets(
    request: Request,
    response: Response,
    user: User = Depends(identity),
    filter: JobFilter = Depends(job_filter),
) -> JobFacets:
    response.headers["Cache-Control"] = "no-store"
    effective = await _effective_filter(request, user, filter)
    async with session_scope(user_id=user.id) as session:
        return await query_facets(session, user_id=user.id, filter=effective)


@router.get("/api/jobs/stats", response_model=JobStats)
async def jobs_stats(
    request: Request,
    response: Response,
    user: User = Depends(identity),
    filter: JobFilter = Depends(job_filter),
) -> JobStats:
    response.headers["Cache-Control"] = "no-store"
    effective = await _effective_filter(request, user, filter)
    async with session_scope(user_id=user.id) as session:
        return await query_stats(session, user_id=user.id, filter=effective)


@router.get("/api/jobs/digest", response_model=JobDigest)
async def jobs_digest(
    request: Request,
    response: Response,
    user: User = Depends(identity),
    filter: JobFilter = Depends(job_filter),
    limit: int = Query(default=10, ge=1, le=50),
) -> JobDigest:
    response.headers["Cache-Control"] = "no-store"
    effective = await _effective_filter(request, user, filter)
    async with session_scope(user_id=user.id) as session:
        return await query_digest(session, user_id=user.id, filter=effective, limit=limit)


@router.get("/api/jobs", response_model=JobPage)
async def jobs_list(
    request: Request,
    response: Response,
    run_id: UUID | None = None,
    user: User = Depends(identity),
    filter: JobFilter = Depends(job_filter),
) -> JobPage:
    response.headers["Cache-Control"] = "no-store"
    settings = await request.app.state.settings_store.get(user.id)
    effective = filter.with_blocked(settings.blocked_companies)
    async with session_scope(user_id=user.id) as session:
        try:
            return await query_jobs(
                session,
                user_id=user.id,
                filter=effective,
                run_id=run_id,
                automation_enabled=settings.auto_pipeline,
            )
        except RunNotFound:
            raise HTTPException(status_code=404, detail="run_not_found") from None


async def visible_job_detail(
    job_id: UUID,
    request: Request,
    response: Response,
    user: User = Depends(identity),
    filter: JobFilter = Depends(job_filter),
    claim_fingerprint: str | None = Query(default=None, pattern=CLAIM_PATTERN),
) -> JobDetail:
    response.headers["Cache-Control"] = "no-store"
    effective = await _effective_filter(request, user, filter)
    async with session_scope(user_id=user.id) as session:
        detail = await query_job_detail(
            session, user_id=user.id, filter=effective, job_id=job_id,
            claim_fingerprint=claim_fingerprint,
        )
    if detail is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return detail


@router.get("/api/jobs/{job_id}", response_model=JobDetail)
async def jobs_detail(
    request: Request,
    detail: JobDetail = Depends(visible_job_detail),
    user: User = Depends(identity),
) -> JobDetail:
    if detail.evaluation is None:
        return detail
    profiles = request.app.state.profile_store
    snapshot = await profiles.get(user.id)
    store = EvidenceStore(profiles.data_dir, user.id, detail.item.id)
    context = EvidenceContext.from_detail(detail, snapshot.profile, snapshot.version)
    return context.with_criterion_evidence(detail, store.read())
