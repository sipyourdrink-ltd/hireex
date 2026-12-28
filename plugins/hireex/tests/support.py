"""Synthetic source data; all results still pass through the real application."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select

from app.db import session_scope
from app.tables.jobs import JobPostingRow
from app.tables.scoring import JobScoreRow
from domain.sources import FetchRequest, RawPosting, RequestBudget

FIXTURE = Path(__file__).parent / "fixtures" / "search.json"
NOW = datetime(2026, 12, 9, 10, tzinfo=UTC)


def document() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())


class FixtureRegistry:
    """Only the source boundary is synthetic; ingest and persistence are real."""

    def __init__(self) -> None:
        self.budget = RequestBudget(max_requests=10)
        self.requests: list[FetchRequest] = []

    async def __aenter__(self) -> FixtureRegistry:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def stream(self, request: FetchRequest) -> Any:
        assert request.source == "remoteok"
        self.requests.append(request)
        self.budget.used += 1
        for item in document()["postings"]:
            yield RawPosting(
                source="remoteok",
                source_job_id=item["source_job_id"],
                url="https://remoteok.com/remote-jobs/" + item["source_job_id"],
                title=item["title"],
                company=item["company"],
                location="Remote",
                work_type="remote",
                salary_min=Decimal("100000"),
                salary_max=Decimal("130000"),
                salary_currency="USD",
                salary_period="year",
                keywords=("Python", "PostgreSQL"),
                description="Synthetic application posting, never a live job-board request.",
                attribution="Synthetic source fixture",
                posted_at=NOW,
                collected_at=NOW,
            )


async def posting_ids() -> dict[str, UUID]:
    async with session_scope() as session:
        rows = (await session.scalars(select(JobPostingRow))).all()
    return {row.source_job_id: row.id for row in rows}


async def score(user_id: UUID, posting_id: UUID, value: float) -> None:
    async with session_scope(user_id=user_id) as session:
        session.add(
            JobScoreRow(
                user_id=user_id,
                posting_id=posting_id,
                score=Decimal(str(value)),
                raw_score=Decimal(str(value)),
                model_fit=Decimal(str(value)),
                freshness=Decimal("100"),
                criteria=[],
                evidence=[],
                missing_requirements=[],
                reasoning="Synthetic persisted score; no model was called.",
                tailoring="",
                model="fixture-local",
                requested_model="fixture-local",
                provider="local",
                profile_version=1,
            )
        )


async def fixture_scores(owner_id: UUID) -> dict[str, UUID]:
    ids = await posting_ids()
    for item in document()["postings"]:
        if item["score"] is not None:
            await score(owner_id, ids[item["source_job_id"]], item["score"])
    return ids
