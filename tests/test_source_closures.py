"""A posting past its source's deadline leaves the open list, not the user's record."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text

from app.db import session_scope
from app.routes.stats import _jobs_section, _scores_section
from app.services.actions import record_note
from app.services.ingest import IngestRun, IngestService
from app.services.notifications import NotificationService
from app.services.pack_jobs import export_jobs
from app.services.scoring import UnknownScoreJob, score_posting, select_token_ids
from app.settings_store import SettingsStore
from app.tables.scoring import JobScoreRow
from domain.job_query import (
    JobFilter,
    query_digest,
    query_execution_matches,
    query_job_detail,
    query_jobs,
    query_stats,
)
from domain.packs.format import PackError
from domain.profile import CandidateProfile
from domain.sources import FetchRequest, RawPosting, build_registry
from domain.undo import SelectionToken, encode_selection_token
from test_discovery import _new_user
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database
from test_scoring import CountingClient, _own_key_settings

NOW = datetime.now(UTC)


async def _jobicy(expiry: str | None, identifier: int = 1) -> list[RawPosting]:
    row = {
        "id": identifier,
        "url": f"https://jobicy.com/jobs/{identifier}-synthetic-role",
        "jobTitle": f"Synthetic Engineer {identifier}",
        "companyName": "Example Lab",
        "jobDescription": "<p>Build synthetic services.</p>",
    }
    if expiry is not None:
        row["expiryDate"] = expiry

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        body = {"success": True, "jobs": [row], "hasMore": False, "nextCursor": None}
        return httpx.Response(200, json=body)

    class Unthrottled:
        async def claim(self, *_: object) -> None:
            return None

        async def resting_until(self, _: str) -> None:
            return None

    async with build_registry(
        "ops@example.org",
        transport=httpx.MockTransport(reply),
        clock=lambda: NOW.replace(minute=1),
        min_interval=0.001,
        sync_policy=Unthrottled(),  # type: ignore[arg-type]
    ) as registry:
        return [posting async for posting in registry.stream(FetchRequest("jobicy"))]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-30T10:00:00Z", datetime(2026, 12, 30, 10, tzinfo=UTC)),
        ("2026-12-30 10:00:00", datetime(2026, 12, 30, 10, tzinfo=UTC)),
        ("2026-12-30", datetime(2026, 12, 31, tzinfo=UTC)),
        ("soon", None),
        (None, None),
    ],
)
async def test_jobicy_reads_its_expiry_date(value: str | None, expected: datetime | None) -> None:
    (posting,) = await _jobicy(value)
    assert posting.closes_at == expected


async def test_a_passed_deadline_hides_the_posting_but_keeps_the_users_record(
    discovery_database: str, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path)
    user = await _new_user()
    service = IngestService(store)

    async def ingest(postings: list[RawPosting]) -> None:
        await service.ingest(user, postings, IngestRun(NOW))

    async def listed() -> dict[str, bool]:
        async with session_scope(user_id=user) as session:
            page = await query_jobs(session, user_id=user, filter=JobFilter())
        return {item.title: item.closed for item in page.items}

    later = (NOW + timedelta(days=3)).isoformat()
    past = (NOW - timedelta(days=1)).isoformat()
    await ingest([*await _jobicy(later, 1), *await _jobicy(later, 2)])
    assert await listed() == {"Synthetic Engineer 1": False, "Synthetic Engineer 2": False}
    async with session_scope(user_id=user) as session:
        ids: dict[str, UUID] = {
            title: posting
            for posting, title in await session.execute(text("SELECT id, title FROM job_postings"))
        }
        await record_note(
            session, user_id=user, posting_id=ids["Synthetic Engineer 2"], note="kept"
        )

    await ingest([*await _jobicy(past, 1), *await _jobicy(past, 2)])
    assert await listed() == {"Synthetic Engineer 2": True}
    async with session_scope(user_id=user) as session:
        assert await query_job_detail(
            session, user_id=user, filter=JobFilter(), job_id=ids["Synthetic Engineer 1"]
        ) is None
        note = await session.scalar(text("SELECT note FROM user_job_states"))
    assert note == "kept"
    with pytest.raises(PackError):
        await export_jobs(user, [ids["Synthetic Engineer 2"]])

    # The source extended the deadline.
    await ingest([*await _jobicy(later, 1)])
    assert await listed() == {"Synthetic Engineer 1": False, "Synthetic Engineer 2": True}


async def test_closed_posting_keeps_a_score_without_requiring_a_saved_action(
    discovery_database: str, tmp_path: Path
) -> None:
    owner, other = await _new_user(), await _new_user()
    service = IngestService(SettingsStore(tmp_path))
    result = await service.ingest(owner, await _jobicy(None), IngestRun(NOW))
    posting = result.postings[0].posting_id
    async with session_scope(user_id=owner) as session:
        session.add(
            JobScoreRow(
                user_id=owner,
                posting_id=posting,
                score=Decimal("70"),
                raw_score=Decimal("70"),
                model_fit=Decimal("70"),
                freshness=Decimal("100"),
                criteria=[],
                evidence=[],
                missing_requirements=[],
                reasoning="Synthetic review",
                tailoring="",
                model="fixture",
                requested_model="fixture",
                provider="local",
                profile_version=1,
                updated_at=NOW,
            )
        )
    expired = await _jobicy((NOW - timedelta(days=1)).isoformat())
    await service.ingest(owner, expired, IngestRun(NOW))
    for user in (owner, other):
        async with session_scope(user_id=user) as session:
            page = await query_jobs(session, user_id=user, filter=JobFilter())
            detail = await query_job_detail(
                session, user_id=user, filter=JobFilter(), job_id=posting
            )
            active = JobFilter(action="open")
            assert (await query_jobs(session, user_id=user, filter=active)).total == 0
            assert (await query_stats(session, user_id=user, filter=active)).total == 0
            digest = await query_digest(session, user_id=user, filter=JobFilter())
            assert not digest.items and digest.total == 0
            assert not await query_execution_matches(
                session, user_id=user, filter=JobFilter(), posting_ids=(posting,)
            )
            history = await query_jobs(
                session, user_id=user, filter=JobFilter(action="open", closed=True)
            )
            assert history.total == int(user == owner)
            if user == owner:
                assert [item.closed for item in page.items] == [True]
                assert detail is not None
            else:
                assert not page.items
                assert detail is None

    # A scored but expired job cannot displace a live job on a one-row page.
    live = await service.ingest(owner, await _jobicy(None, 2), IngestRun(NOW))
    active_id = live.postings[0].posting_id
    async with session_scope(user_id=owner) as session:
        active = JobFilter(action="open", page_size=1, sort="adjusted")
        page = await query_jobs(session, user_id=owner, filter=active)
        assert page.total == 1 and [row.id for row in page.items] == [active_id]
        digest = await query_digest(session, user_id=owner, filter=JobFilter(), limit=1)
        assert digest.total == 1 and [row.id for row in digest.items] == [active_id]
        stats = await _jobs_section(session, user_id=owner, since=None)
        assert stats.total == 2
        assert {row.action: row.count for row in stats.by_action} == {"open": 1}
        scores = await _scores_section(session, user_id=owner, since=None, collected_since=None)
        assert [(item.job_id, item.closed) for item in scores.receipts] == [(posting, True)]
        secret = "test-only-score-selection-secret-123"
        for filters, expected in [({}, [active_id]), ({"closed": True}, [])]:
            token = encode_selection_token(secret, SelectionToken(
                user_id=owner, filters=filters, expires_at=datetime.now(UTC) + timedelta(minutes=5)
            ))
            assert await select_token_ids(
                session, user_id=owner, token=token, secret=secret, blocked_companies=[]
            ) == expected
        model = CountingClient()
        with pytest.raises(UnknownScoreJob):
            await score_posting(
                session, user_id=owner, posting_id=posting, profile=CandidateProfile(),
                profile_version=1, settings=_own_key_settings(tmp_path / "keys", owner),
                client=model,
            )
        assert model.calls == 0
    notice = await NotificationService("synthetic-test-notices").record_good_match(
        owner, posting_id=posting, title="Expired", company="Example", score=90, threshold=80,
    )
    assert notice.status == "closed" and notice.notification_id is None
