"""Cross-process cadence state on disposable PostgreSQL, without live feeds."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import text

from app.db import close_database, configure_database, session_scope
from app.services.source_sync import PostgresSourceSync
from domain.sources import FetchRequest, build_registry
from test_identity_db import APP_ROLE
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

NOW = datetime(2026, 12, 9, 12, 1, tzinfo=UTC)


async def test_source_sync_has_one_atomic_winner_and_survives_restart(
    identity_database: str,
) -> None:
    await close_database()
    configure_database(identity_database, runtime_role=APP_ROLE)
    outcomes = await asyncio.gather(
        *(PostgresSourceSync().claim("jobicy", 3600, NOW) for _ in range(6))
    )
    assert outcomes.count(None) == 1
    assert all(value is None or value == NOW + timedelta(hours=1) for value in outcomes)

    await close_database()
    configure_database(identity_database, runtime_role=APP_ROLE)
    restarted = PostgresSourceSync()
    assert await restarted.claim("jobicy", 3600, NOW + timedelta(minutes=59)) == NOW + timedelta(
        hours=1
    )
    assert await restarted.claim("jobicy", 3600, NOW + timedelta(hours=1)) is None
    # One upstream's admission never consumes another source's independent quota.
    assert await restarted.claim("other_public_feed", 3600, NOW) is None


async def test_retry_after_extends_without_shortening_existing_cadence(
    identity_database: str,
) -> None:
    policy = PostgresSourceSync()
    assert await policy.claim("jobicy", 3600, NOW) is None
    await policy.defer("jobicy", NOW + timedelta(hours=2))
    await policy.defer("jobicy", NOW + timedelta(minutes=5))
    assert await PostgresSourceSync().claim(
        "jobicy", 3600, NOW + timedelta(hours=1)
    ) == NOW + timedelta(hours=2)


async def test_claim_commits_before_network_and_failure_keeps_cadence(
    identity_database: str,
) -> None:
    requests: list[str] = []

    async def upstream(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        # A separate transaction can already see the claim while HTTP runs.
        async with session_scope() as session:
            deadline = await session.scalar(
                text("SELECT next_allowed_at FROM source_sync_state WHERE source = 'jobicy'")
            )
        assert deadline == NOW + timedelta(hours=1)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(503)

    async def no_wait(_seconds: float) -> None:
        pass

    async with build_registry(
        "ops@hireex.example",
        transport=httpx.MockTransport(upstream),
        clock=lambda: NOW,
        sleep=no_wait,
        sync_policy=PostgresSourceSync(),
    ) as registry:
        report = await registry.collect([FetchRequest(source="jobicy")])
    assert report.failures and "503" in report.failures[0].reason
    assert len(requests) == 2
    async with build_registry(
        "ops@hireex.example",
        transport=httpx.MockTransport(upstream),
        clock=lambda: NOW,
        sync_policy=PostgresSourceSync(),
    ) as restarted:
        deferred = await restarted.collect([FetchRequest(source="jobicy")])
    assert deferred.requests_made == 0
    assert "deferred" in deferred.failures[0].reason
    assert len(requests) == 2
