"""Read job pointers through the existing source lifecycle and ingest path."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select

from app.db import session_scope
from app.services.ingest import IngestRun, IngestService
from app.services.scoring import posting_text_hash
from app.services.source_sync import PostgresSourceSync
from app.settings_store import SettingsStore, SourceFlags
from app.tables.jobs import JobPostingRow
from domain.job_card import approved_original_url, public_link
from domain.job_query import closed_expression, listed_conditions
from domain.packs.format import JobEntry, PackError
from domain.sources import (
    FetchRequest,
    RawPosting,
    SourceFailure,
    SourceRefused,
    SourceRegistry,
    build_registry,
)
from domain.sources.base import MAX_SLUG_LENGTH, source_contact
from domain.sources.registry import get_adapter
from domain.sources.removed import removal_list

# A pointer may select a board in its shipped adapter. The adapter constructs
# the API URL. The signed file never supplies the network destination.
_BOARD_PATHS = {
    "greenhouse": re.compile(r"/([^/]+)/jobs/[^/]+/?"),
    "lever": re.compile(r"/([^/]+)/[^/]+/?"),
    "ashby": re.compile(r"/([^/]+)/[^/]+/?"),
    "workable": re.compile(r"/([^/]+)/j/[^/]+/?"),
    "smartrecruiters": re.compile(r"/([^/]+)/[^/]+/?"),
    "rippling": re.compile(r"/([^/]+)/jobs/[^/]+/?"),
}


@dataclass
class JobImportCounts:
    accepted_jobs: int = 0
    refused_jobs: int = 0
    expired_jobs: int = 0
    failed_jobs: int = 0
    source_off_jobs: int = 0


def _canonical(url: str) -> str | None:
    try:
        return public_link(url)
    except ValueError:
        return None


def job_request(entry: JobEntry) -> FetchRequest | None:
    adapter = get_adapter(entry.adapter)
    if adapter is None or not adapter.available or _canonical(entry.url) != entry.url:
        return None
    if removal_list().posting(entry.adapter, entry.company, entry.url):
        return None
    url = urlsplit(entry.url)
    if entry.adapter == "remoteok":
        return (
            FetchRequest("remoteok")
            if url.hostname == "remoteok.com" and re.fullmatch(r"/remote-jobs/[^/]+/?", url.path)
            else None
        )
    route = _BOARD_PATHS.get(entry.adapter)
    if route is None or approved_original_url(entry.url, adapter=entry.adapter) is None:
        return None
    match = route.fullmatch(url.path)
    slug = match[1] if match is not None else None
    if entry.adapter == "workable" and slug is None and re.fullmatch(r"/j/[^/]+/?", url.path):
        # Workable exposes the board as the company label and omits it from these URLs.
        # This hint only selects the fixed Workable endpoint. The response must match the URL.
        slug = entry.company
    if slug is None or adapter.slug_pattern is None:
        return None
    if len(slug) > MAX_SLUG_LENGTH or re.fullmatch(adapter.slug_pattern, slug) is None:
        return None
    # The shipped Greenhouse adapter reads the global endpoint.
    if entry.adapter == "greenhouse" and url.hostname == "job-boards.eu.greenhouse.io":
        return None
    region = "eu" if entry.adapter == "lever" and url.hostname == "jobs.eu.lever.co" else None
    return FetchRequest(source=entry.adapter, slug=slug, region=region)


def _job_entry(row: JobPostingRow) -> JobEntry | None:
    url = _canonical(row.url)
    if url is None:
        return None
    try:
        entry = JobEntry.model_validate(
            {
                "kind": "job",
                "url": url,
                "adapter": row.source,
                "company": row.company,
                "title": row.title,
                "location": row.location,
                "remote": row.work_type == "remote",
                "first_seen": row.first_seen_at.astimezone(UTC).date().isoformat(),
                "last_seen": row.last_seen_at.astimezone(UTC).date().isoformat(),
                "content_hash": posting_text_hash(row),
                "attribution": row.attribution or row.source,
            }
        )
    except ValidationError:
        return None
    return entry if job_request(entry) is not None else None


async def export_jobs(user: UUID, ids: list[UUID]) -> list[dict[str, Any]]:
    if not ids:
        return []
    async with session_scope(user_id=user) as session:
        rows = await session.scalars(
            select(JobPostingRow)
            .where(
                JobPostingRow.id.in_(ids),
                ~closed_expression(JobPostingRow.id),
                *listed_conditions(JobPostingRow),
            )
            .order_by(JobPostingRow.url, JobPostingRow.id)
        )
        entries = [_job_entry(row) for row in rows]
    if len(entries) != len(set(ids)) or any(entry is None for entry in entries):
        raise PackError("A selected job is unavailable for export from a supported public origin.")
    return [entry.model_dump() for entry in entries if entry is not None]


def _registry() -> SourceRegistry:
    return build_registry(
        source_contact(),
        sync_policy=PostgresSourceSync(),
    )


def switched_on(entries: list[JobEntry], sources: SourceFlags) -> tuple[list[JobEntry], int]:
    """Split off pointers to sources the user has off; they are never requested."""
    flags = sources.model_dump()
    allowed = [entry for entry in entries if flags.get(entry.adapter)]
    return allowed, len(entries) - len(allowed)


async def import_jobs(
    store: SettingsStore,
    user: UUID,
    entries: list[JobEntry],
    *,
    registry_factory: Callable[[], SourceRegistry] = _registry,
) -> JobImportCounts:
    allowed, source_off = switched_on(entries, (await store.get(user)).sources)
    fetched, counts = await fetch_job_postings(allowed, registry_factory=registry_factory)
    counts.source_off_jobs = source_off
    if fetched:
        outcome = await IngestService(store).ingest(user, fetched, IngestRun(datetime.now(UTC)))
        counts.accepted_jobs = outcome.accepted
        counts.failed_jobs += outcome.invalid
    return counts


async def fetch_job_postings(
    entries: list[JobEntry],
    *,
    registry_factory: Callable[[], SourceRegistry] = _registry,
) -> tuple[list[RawPosting], JobImportCounts]:
    expected: dict[FetchRequest, set[str]] = defaultdict(set)
    for entry in entries:
        request = job_request(entry)
        if request is not None:
            expected[request].add(entry.url)

    counts = JobImportCounts()
    if not expected:
        return [], counts
    fetched: list[RawPosting] = []
    async with registry_factory() as registry:
        for request, targets in expected.items():
            try:
                async with aclosing(registry.stream(request)) as postings:
                    async for posting in postings:
                        canonical = _canonical(posting.url)
                        if canonical is not None and canonical in targets:
                            if posting.closes_at and posting.closes_at <= datetime.now(UTC):
                                counts.expired_jobs += 1
                            else:
                                fetched.append(posting)
                            targets.remove(canonical)
                        if not targets:
                            break
            except SourceRefused:
                counts.refused_jobs += len(targets)
            except SourceFailure:
                # A board failure, including 404/410, is not a per-job status.
                counts.failed_jobs += len(targets)
            else:
                # Board responses can omit unlisted, malformed or older rows.
                # Absence cannot establish that a direct job link has expired.
                counts.failed_jobs += len(targets)

    return fetched, counts
