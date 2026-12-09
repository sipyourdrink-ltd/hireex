"""Explicit, bounded job collection for the caller's enabled sources.

The run derives its requests only from the caller's stored settings: enabled
source flags plus the board tokens the owner typed into Settings. Nothing is
enumerated, and a source without a board token reports an honest failure rather
than guessing one. Collection and persistence use the existing source registry
and ingest service, so the request budget, refusals and deduplication behave
exactly as they do in their own suites.
"""

from __future__ import annotations

import csv
import os
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.auth import identity
from app.services.ingest import IngestRun, IngestService
from app.settings_store import SettingsStore
from app.tables.identity import User
from domain.sources import (
    FetchRequest,
    RequestBudget,
    SourceFailureInfo,
    build_registry,
)
from domain.sources.airtable import (
    AirtableAdapter,
    parse_shared_view_url,
)

router = APIRouter()

DEFAULT_CONTACT = "https://hireex.local"


class IngestFailureView(BaseModel):
    source: str
    reason: str
    refused: bool


class IngestRunView(BaseModel):
    accepted: int
    exact_duplicates: int
    linked: int
    invalid: int
    requests_made: int
    by_source: dict[str, int]
    failures: list[IngestFailureView]


class AirtableCsvRequest(BaseModel):
    csv: str = Field(max_length=5_000_000)


def _store(request: Request) -> SettingsStore:
    store: SettingsStore = request.app.state.settings_store
    return store


def _requests_for(settings: Any) -> tuple[list[FetchRequest], list[SourceFailureInfo]]:
    requests: list[FetchRequest] = []
    failures: list[SourceFailureInfo] = []
    flags = settings.sources
    boards = settings.source_boards
    for source in (
        "greenhouse",
        "lever",
        "ashby",
        "smartrecruiters",
        "workable",
        "rippling",
    ):
        if not getattr(flags, source):
            continue
        tokens = getattr(boards, source)
        if not tokens:
            failures.append(
                SourceFailureInfo(source, "no board configured", False)
            )
        requests.extend(FetchRequest(source=source, slug=token) for token in tokens)
    if flags.remoteok:
        requests.append(FetchRequest(source="remoteok"))
    if getattr(flags, "airtable", False):
        urls = getattr(boards, "airtable", [])
        if urls:
            requests.extend(FetchRequest(source="airtable", feed=url) for url in urls)
        else:
            requests.append(FetchRequest(source="airtable"))
    return requests, failures


@router.post("/api/ingest/run", response_model=IngestRunView)
async def run_ingest(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> IngestRunView:
    response.headers["Cache-Control"] = "no-store"
    store = _store(request)
    settings = await store.get(user.id)
    requests, skipped = _requests_for(settings)

    report = None
    if requests:
        contact = os.environ.get("HIREEX_CONTACT", DEFAULT_CONTACT)
        async with build_registry(contact, budget=RequestBudget(max_requests=60)) as registry:
            report = await registry.collect(requests)

    postings = report.postings if report is not None else ()
    observed_at = datetime.now(UTC)
    failures = tuple(skipped) + (report.failures if report is not None else ())
    result = await IngestService(settings=store).ingest(
        user.id,
        postings,
        IngestRun(observed_at=observed_at, failures=failures),
    )

    by_source: dict[str, int] = {}
    for posting in postings:
        by_source[posting.source] = by_source.get(posting.source, 0) + 1

    failure_views: list[IngestFailureView] = [
        IngestFailureView(source=item.source, reason=item.reason, refused=item.refused)
        for item in failures
    ]
    seen = {(item.source, item.reason) for item in failures}
    failure_views.extend(
        IngestFailureView(source=item.source, reason=item.reason, refused=False)
        for item in result.failures
        if (item.source, item.reason) not in seen
    )

    return IngestRunView(
        accepted=result.accepted,
        exact_duplicates=result.exact_duplicates,
        linked=result.linked,
        invalid=result.invalid,
        requests_made=report.requests_made if report is not None else 0,
        by_source=by_source,
        failures=failure_views,
    )


@router.post("/api/ingest/airtable-csv", response_model=IngestRunView)
async def ingest_airtable_csv(
    request: Request,
    response: Response,
    payload: AirtableCsvRequest,
    user: User = Depends(identity),
) -> IngestRunView:
    """Ingest a CSV the owner downloaded from a public Airtable shared view.

    The paste is parsed locally with strict CSV rules; no API key, network
    request or registry run is involved. Persistence and deduplication go
    through the same ingest service as ``/api/ingest/run``.
    """

    response.headers["Cache-Control"] = "no-store"
    text = payload.csv.strip()
    if not text:
        raise HTTPException(status_code=422, detail="csv must not be empty")

    if _looks_like_airtable_url(text):
        return await _ingest_airtable_url(request, user, text)

    try:
        postings = tuple(AirtableAdapter.from_csv(payload.csv))
    except (csv.Error, TypeError) as error:
        raise HTTPException(status_code=422, detail="csv is malformed") from error

    if not postings:
        detail = (
            "csv contains no valid postings (rows need a job title "
            "and an http(s) posting url)"
        )
        raise HTTPException(status_code=422, detail=detail)

    store = _store(request)
    observed_at = datetime.now(UTC)
    result = await IngestService(settings=store).ingest(
        user.id,
        postings,
        IngestRun(observed_at=observed_at),
    )

    by_source: dict[str, int] = {}
    for posting in postings:
        by_source[posting.source] = by_source.get(posting.source, 0) + 1

    failure_views = [
        IngestFailureView(source=item.source, reason=item.reason, refused=False)
        for item in result.failures
    ]
    return IngestRunView(
        accepted=result.accepted,
        exact_duplicates=result.exact_duplicates,
        linked=result.linked,
        invalid=result.invalid,
        requests_made=0,
        by_source=by_source,
        failures=failure_views,
    )


def _looks_like_airtable_url(text: str) -> bool:
    return text.lower().startswith("https://airtable.com/") or text.lower().startswith(
        "http://airtable.com/"
    )


async def _ingest_airtable_url(request: Request, user: User, text: str) -> IngestRunView:
    try:
        parse_shared_view_url(text)
    except ValueError as error:
        raise HTTPException(
            status_code=422, detail="airtable shared view url is invalid"
        ) from error

    # Anonymous live import is not shipped: robots.txt disallows the
    # /app*/shr* shared-view page and the signed endpoint needs its policy.
    # The keyed REST path is the only live route, and the registry surfaces
    # the honest AIRTABLE_API_KEY failure instead of a false success.
    contact = os.environ.get("HIREEX_CONTACT", DEFAULT_CONTACT)
    async with build_registry(contact, budget=RequestBudget(max_requests=60)) as registry:
        report = await registry.collect([FetchRequest(source="airtable", feed=text)])

    if report.failures and not report.postings:
        detail = report.failures[0].reason
        raise HTTPException(
            status_code=502,
            detail=f"airtable shared view import failed: {detail}",
        )

    if not report.postings:
        raise HTTPException(
            status_code=502,
            detail="airtable shared view import returned no postings",
        )

    store = _store(request)
    observed_at = datetime.now(UTC)
    result = await IngestService(settings=store).ingest(
        user.id,
        report.postings,
        IngestRun(observed_at=observed_at, failures=tuple(report.failures)),
    )

    by_source: dict[str, int] = {}
    for posting in report.postings:
        by_source[posting.source] = by_source.get(posting.source, 0) + 1

    failure_views: list[IngestFailureView] = [
        IngestFailureView(source=item.source, reason=item.reason, refused=item.refused)
        for item in report.failures
    ]
    seen = {(item.source, item.reason) for item in report.failures}
    failure_views.extend(
        IngestFailureView(source=item.source, reason=item.reason, refused=False)
        for item in result.failures
        if (item.source, item.reason) not in seen
    )

    return IngestRunView(
        accepted=result.accepted,
        exact_duplicates=result.exact_duplicates,
        linked=result.linked,
        invalid=result.invalid,
        requests_made=report.requests_made,
        by_source=by_source,
        failures=failure_views,
    )
