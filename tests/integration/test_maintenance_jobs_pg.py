"""Maintenance jobs against a real, migrated Postgres (throwaway container).

A disposable ``pgvector/pgvector:pg15`` container gets ``alembic upgrade
head``; every test then runs jobs through the periodic runner
(:func:`core.discovery.periodic.run_periodic_task`) so the advisory lease,
the RLS admin context and the ``maintenance_runs`` audit row are exercised
together with the job body. Skips when Docker is unavailable. No test
here opens a real outbound connection.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from core.discovery.periodic import PeriodicTask, load_periodic_tasks, run_periodic_task

try:
    from testcontainers.postgres import PostgresContainer
except Exception:
    PostgresContainer = None  # type: ignore[assignment]

pytestmark = pytest.mark.skipif(
    PostgresContainer is None,
    reason="testcontainers not installed — install dev extras to run",
)

_REPO = Path(__file__).resolve().parents[2]
_PROBE_ROLE = "maint_rls_probe"
_PROBE_PASSWORD = "probe-only-password"


def _asyncpg(url: str) -> str:
    for prefix in ("postgresql+psycopg2://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix) :]
    return url


@pytest.fixture(scope="module")
def pg() -> Iterator[dict[str, str]]:
    """Boot a disposable Postgres, migrate it to head, add an RLS probe role."""
    if PostgresContainer is None:
        pytest.skip("testcontainers unavailable")
    container = PostgresContainer("pgvector/pgvector:pg15")
    try:
        container.start()
    except Exception as exc:
        pytest.skip(f"Postgres container failed to start: {exc}")
    try:
        dsn = _asyncpg(container.get_connection_url())
        env = {**os.environ, "HIREEX_DATABASE__URL": dsn}
        env.pop("HIREEX_DATABASE__MAINTENANCE_URL", None)
        migrated = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=_REPO,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        assert migrated.returncode == 0, migrated.stderr[-4000:]
        host = container.get_container_host_ip()
        port = container.get_exposed_port(5432)
        probe = f"postgresql+asyncpg://{_PROBE_ROLE}:{_PROBE_PASSWORD}@{host}:{port}/{container.dbname}"
        yield {"dsn": dsn, "probe": probe}
    finally:
        container.stop()


@pytest.fixture
async def maker(pg: dict[str, str]) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(pg["dsn"], poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE users, job_listings, maintenance_runs, email_outbox, "
                "agent_health_snapshots RESTART IDENTITY CASCADE"
            )
        )
        exists = await conn.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": _PROBE_ROLE}
        )
        if exists.first() is None:
            await conn.execute(
                text(
                    f"CREATE ROLE {_PROBE_ROLE} LOGIN NOBYPASSRLS "
                    f"PASSWORD '{_PROBE_PASSWORD}'"
                )
            )
            await conn.execute(
                text(f"GRANT SELECT, UPDATE ON job_scores TO {_PROBE_ROLE}")
            )
            await conn.execute(
                text(f"GRANT SELECT, INSERT ON maintenance_runs TO {_PROBE_ROLE}")
            )
            await conn.execute(
                text(
                    f"GRANT USAGE ON SEQUENCE maintenance_runs_id_seq TO {_PROBE_ROLE}"
                )
            )
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
def no_real_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Any request outside a test's MockTransport fails the test."""
    real: list[str] = []

    async def _refuse(_self: object, request: httpx.Request) -> httpx.Response:
        real.append(str(request.url))
        raise AssertionError(f"unexpected real request: {request.url}")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _refuse)
    yield real
    assert real == []


def _task(task_id: str) -> PeriodicTask:
    return next(t for t in load_periodic_tasks() if t["task_id"] == task_id)


async def _user(maker: async_sessionmaker[AsyncSession], **flags: object) -> str:
    uid = str(uuid4())
    async with maker() as s:
        await s.execute(
            text("INSERT INTO users (id, email) VALUES (CAST(:id AS uuid), :e)"),
            {"id": uid, "e": f"{uid[:8]}@example.com"},
        )
        await s.execute(
            text(
                "INSERT INTO user_settings (user_id, source_enabled) "
                "VALUES (CAST(:id AS uuid), CAST(:f AS jsonb))"
            ),
            {"id": uid, "f": json.dumps(flags)},
        )
        await s.commit()
    return uid


async def _listing(
    maker: async_sessionmaker[AsyncSession],
    *,
    source: str,
    url: str,
) -> int:
    async with maker() as s:
        row = await s.execute(
            text(
                "INSERT INTO job_listings (uuid, source, external_id, role_title, "
                " company_title, role_location, role_description, job_posting_url, "
                " first_seen) "
                "VALUES (CAST(:u AS uuid), :src, :ext, 'Engineer', 'Acme', 'Remote', "
                " 'Build things.', :url, now() - interval '1 day') RETURNING id"
            ),
            {"u": str(uuid4()), "src": source, "ext": str(uuid4())[:12], "url": url},
        )
        job_id = int(row.scalar_one())
        await s.commit()
    return job_id


async def _claim(
    maker: async_sessionmaker[AsyncSession],
    uid: str,
    job_id: int,
    started: datetime,
) -> None:
    async with maker() as s:
        await s.execute(
            text(
                "INSERT INTO job_scores (user_id, job_id, is_in_flight, in_flight_started_at) "
                "VALUES (CAST(:u AS uuid), :j, true, :t)"
            ),
            {"u": uid, "j": job_id, "t": started},
        )
        await s.commit()


async def _runs(
    maker: async_sessionmaker[AsyncSession], name: str
) -> list[tuple[Any, ...]]:
    async with maker() as s:
        rows = await s.execute(
            text(
                "SELECT ok, rows_touched, error FROM maintenance_runs "
                "WHERE name = :n ORDER BY id"
            ),
            {"n": name},
        )
        return [tuple(r) for r in rows.all()]


class _FakeRedis:
    async def scan_iter(self, match: str, count: int) -> Any:
        for key in ():
            yield key


# ---------------------------------------------------------------------------


async def test_every_job_runs_once_on_the_migrated_schema(
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_real_network: list[str],
) -> None:
    """Each maintenance-module task completes on an empty DB with no outbound call."""
    import core.maintenance.verify_jobs_sweep as sweep

    monkeypatch.setattr(sweep, "_is_disabled_in_test_env", lambda: False)
    monkeypatch.setenv("HIREEX_TECHMAP_SRC_DIR", str(tmp_path / "absent"))
    expected = {
        "retention_sweep": 0,
        "cap_recycler": 0,
        "health_snapshot": 1,
        "scheduler_heartbeat": 0,
        "verify_jobs_sweep": 0,
        "score_lock_sweep": 0,
        "techmap_resync": 0,
        "alert_dispatcher": 0,
        "email_outbox": 0,
        "daily_shortlist_mail": 0,
        "expired_user_purge": 0,
    }
    for task_id, rows in expected.items():
        extra = {"client": _FakeRedis()} if task_id == "cap_recycler" else {}
        assert await run_periodic_task(maker, _task(task_id), **extra) == rows, task_id
        assert await _runs(maker, task_id) == [(True, rows, None)], task_id


async def test_score_lock_sweep_releases_expired_claim_and_keeps_live_one(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    uid = await _user(maker)
    stale_job = await _listing(maker, source="greenhouse", url="https://h.example/1")
    live_job = await _listing(maker, source="greenhouse", url="https://h.example/2")
    now = datetime.now(UTC)
    await _claim(maker, uid, stale_job, now - timedelta(minutes=30))
    await _claim(maker, uid, live_job, now - timedelta(minutes=1))

    assert await run_periodic_task(maker, _task("score_lock_sweep")) == 1

    async with maker() as s:
        rows = dict(
            (await s.execute(text("SELECT job_id, is_in_flight FROM job_scores"))).all()
        )
    assert rows == {stale_job: False, live_job: True}
    assert await _runs(maker, "score_lock_sweep") == [(True, 1, None)]
    # Idempotent: a second run finds nothing more to release.
    assert await run_periodic_task(maker, _task("score_lock_sweep")) == 0


async def test_maintenance_run_sees_rows_under_rls(
    maker: async_sessionmaker[AsyncSession],
    pg: dict[str, str],
) -> None:
    """A role without BYPASSRLS sees no claim directly; the runner's RLS
    admin context lets the sweep release it."""
    from core.maintenance.score_locks import run_score_lock_sweep

    uid = await _user(maker)
    job = await _listing(maker, source="greenhouse", url="https://h.example/3")
    await _claim(maker, uid, job, datetime.now(UTC) - timedelta(minutes=30))

    probe = create_async_engine(pg["probe"], poolclass=NullPool)
    probe_maker = async_sessionmaker(probe, expire_on_commit=False)
    try:
        async with probe_maker() as s:
            assert (await run_score_lock_sweep(s)).rows_touched == 0
            await s.rollback()
        assert await run_periodic_task(probe_maker, _task("score_lock_sweep")) == 1
    finally:
        await probe.dispose()
    async with maker() as s:
        assert (
            await s.execute(text("SELECT is_in_flight FROM job_scores"))
        ).scalar() is False


async def test_lease_prevents_a_concurrent_run(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    task = _task("score_lock_sweep")
    uid = await _user(maker)
    job = await _listing(maker, source="greenhouse", url="https://h.example/4")
    await _claim(maker, uid, job, datetime.now(UTC) - timedelta(minutes=30))

    async with maker() as holder:
        await holder.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": task["lease_id"]}
        )
        assert await run_periodic_task(maker, task) is None
        await holder.rollback()

    async with maker() as s:
        assert (
            await s.execute(text("SELECT is_in_flight FROM job_scores"))
        ).scalar() is True
    assert await _runs(maker, "score_lock_sweep") == []
    assert await run_periodic_task(maker, task) == 1


async def test_failed_run_rolls_back_and_records_error(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    uid = await _user(maker)
    job = await _listing(maker, source="greenhouse", url="https://h.example/5")
    await _claim(maker, uid, job, datetime.now(UTC) - timedelta(minutes=30))

    async def _half_done(session: AsyncSession, **_kw: object) -> int:
        await session.execute(text("UPDATE job_scores SET is_in_flight = false"))
        raise RuntimeError("boom")

    task: PeriodicTask = {**_task("score_lock_sweep"), "execute": _half_done}
    with pytest.raises(RuntimeError, match="boom"):
        await run_periodic_task(maker, task)

    async with maker() as s:
        assert (
            await s.execute(text("SELECT is_in_flight FROM job_scores"))
        ).scalar() is True
    assert await _runs(maker, "score_lock_sweep") == [(False, 0, "RuntimeError: boom")]


async def test_retention_sweep_deletes_only_expired_rows(
    maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    async with maker() as s:
        for name, ok, age in (
            ("old_ok", True, 100),
            ("new_ok", True, 1),
            ("old_fail", False, 100),
        ):
            await s.execute(
                text(
                    "INSERT INTO maintenance_runs (name, started_at, ok) VALUES (:n, :t, :ok)"
                ),
                {"n": name, "t": now - timedelta(days=age), "ok": ok},
            )
        await s.commit()

    assert await run_periodic_task(maker, _task("retention_sweep")) == 1

    async with maker() as s:
        names = {
            r[0]
            for r in (await s.execute(text("SELECT name FROM maintenance_runs"))).all()
        }
    assert names == {"new_ok", "old_fail", "retention_sweep"}


async def test_alert_dispatcher_reads_failed_runs(
    maker: async_sessionmaker[AsyncSession],
    no_real_network: list[str],
) -> None:
    import core.maintenance.alert_dispatcher as dispatcher
    from core.maintenance.alert_dispatcher import run_alert_dispatcher

    dispatcher._LAST_ALERT_TS.clear()
    async with maker() as s:
        await s.execute(
            text(
                "INSERT INTO maintenance_runs (name, started_at, ok, error) "
                "VALUES ('retention_sweep', now() - interval '5 minutes', false, 'x')"
            )
        )
        await s.commit()
        stats = await run_alert_dispatcher(s)
    assert [f.name for f in stats.failures] == ["retention_sweep"]
    assert stats.alerts_sent == 0  # no on-call address / mail key configured


async def test_email_outbox_without_mail_key_dead_letters_without_sending(
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    no_real_network: list[str],
) -> None:
    from core.config import get_settings
    import core.maintenance.email_outbox_worker as outbox

    settings = get_settings()
    monkeypatch.setattr(settings.resend, "api_key", "")
    monkeypatch.setattr(outbox, "get_settings", lambda: settings)
    async with maker() as s:
        await s.execute(
            text(
                "INSERT INTO email_outbox (to_email, subject, body_text, body_html) "
                "VALUES ('a@example.com', 's', 'b', '<p>b</p>')"
            )
        )
        await s.commit()

    assert await run_periodic_task(maker, _task("email_outbox")) == 1

    async with maker() as s:
        row = (
            await s.execute(
                text("SELECT sent_at, dead_lettered_at, last_error FROM email_outbox")
            )
        ).one()
    assert row[0] is None
    assert row[1] is not None
    assert row[2] == "api_key_missing"


async def test_verify_sweep_archives_enabled_source_postings_only(
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    real_robots: None,
    no_real_network: list[str],
) -> None:
    import core.maintenance.verify_jobs_sweep as sweep
    import flows.verify_jobs as flow

    await _user(maker, greenhouse=True, lever=False, linkedin=True)
    deleted = await _user(maker, lever=True)
    async with maker() as s:
        await s.execute(
            text("UPDATE users SET deleted_at = now() WHERE id = CAST(:u AS uuid)"),
            {"u": deleted},
        )
        await s.commit()
    monkeypatch.setenv("HIREEX_REMOVED_BOARDS", "greenhouse:excluded remoteok:*")
    await _listing(
        maker, source="greenhouse", url="https://boards.greenhouse.io/excluded/jobs/0"
    )
    await _listing(maker, source="greenhouse", url="https://remoteok.com/jobs/7")
    gone = await _listing(
        maker, source="greenhouse", url="https://boards.greenhouse.io/acme/jobs/1"
    )
    filled = await _listing(
        maker, source="greenhouse", url="https://boards.greenhouse.io/acme/jobs/2"
    )
    lever = await _listing(maker, source="lever", url="https://jobs.lever.co/acme/3")
    other = await _listing(
        maker, source="linkedin", url="https://www.linkedin.com/jobs/view/4"
    )

    seen: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path.endswith("/1"):
            return httpx.Response(404)
        if request.method == "HEAD":
            return httpx.Response(200)
        return httpx.Response(200, text="Applications closed for this role.")

    @asynccontextmanager
    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as s:
            yield s
            await s.commit()

    async def _no_wait(_self: object, _host: str) -> None:
        return None

    monkeypatch.setattr(sweep, "_is_disabled_in_test_env", lambda: False)
    monkeypatch.setattr(flow, "get_session", _session)
    monkeypatch.setattr(flow, "get_maintenance_session", _session)
    monkeypatch.setattr(flow._PerHostLimiter, "acquire", _no_wait)
    transport = httpx.MockTransport(_handler)

    async def _execute(session: AsyncSession, **_kw: object) -> int:
        return (
            await sweep.run_verify_jobs_sweep(session, transport=transport)
        ).rows_touched

    task: PeriodicTask = {**_task("verify_jobs_sweep"), "execute": _execute}
    assert await run_periodic_task(maker, task) == 2

    assert {r.url.host for r in seen} == {"boards.greenhouse.io"}
    assert not any("excluded" in r.url.path for r in seen)
    async with maker() as s:
        state = {
            r[0]: (r[1], r[2] is not None)
            for r in (
                await s.execute(
                    text("SELECT id, is_archived, last_verified_ts FROM job_listings")
                )
            ).all()
        }
    assert state == {
        gone: (True, True),
        filled: (True, True),
        lever: (False, False),
        other: (False, False),
    }
    assert await _runs(maker, "verify_jobs_sweep") == [(True, 2, None)]
