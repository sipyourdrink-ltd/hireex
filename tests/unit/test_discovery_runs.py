"""Tests for discovery-agent runs (Part A, items 1-8), triage dispatch, and migration."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import Table, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlmodel import SQLModel

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.main import app
from core.db.models import User
from core.discovery.executor import execute_attempt
from core.discovery.limits import AttemptLimits, LimitTracker
from core.discovery.models import (
    AttemptPhase,
    DiscoveryAttempt,
    DiscoveryAttemptEvent,
    DiscoverySchedule,
    EventLevel,
    LimitKind,
    TriggerKind,
)
from core.discovery.periodic import (
    PeriodicTask,
    PostgresLease,
    load_periodic_tasks,
    run_periodic_task,
)
from core.discovery.service import enqueue_attempt, request_stop
from core.discovery.worker import (
    claim_next_queued_attempt,
    enqueue_due_scheduled_attempts,
    run_worker_iteration,
)

# --------------------------------------------------------------------------- #
# Offline SQLite fixture — no Postgres or third-party network calls.
# --------------------------------------------------------------------------- #


def _create_sqlite_tables(sync_conn: Any) -> None:
    """Create only users + discovery tables in SQLite (avoids PG-only types on unrelated tables)."""
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS users ("
            "id CHAR(32) PRIMARY KEY, "
            "email VARCHAR(320) NOT NULL UNIQUE, "
            "display_name VARCHAR(200), "
            "is_admin BOOLEAN NOT NULL DEFAULT 0, "
            "is_ultra_admin BOOLEAN NOT NULL DEFAULT 0, "
            "plan VARCHAR(32) NOT NULL DEFAULT 'free'"
            ")"
        )
    )
    tables: list[Table] = [
        DiscoverySchedule.__table__,  # type: ignore[list-item]
        DiscoveryAttempt.__table__,  # type: ignore[list-item]
        DiscoveryAttemptEvent.__table__,  # type: ignore[list-item]
    ]
    SQLModel.metadata.create_all(sync_conn, tables=tables)


@pytest.fixture
async def db_env() -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession]]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(_create_sqlite_tables)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield engine, maker
    finally:
        await engine.dispose()


async def _insert_user(
    maker: async_sessionmaker[AsyncSession],
    *,
    email: str,
    is_admin: bool = False,
    plan: str = "free",
) -> User:
    uid = uuid4()
    async with maker() as s:
        await s.execute(
            text(
                "INSERT INTO users (id, email, is_admin, plan) "
                "VALUES (:id, :email, :is_admin, :plan)"
            ),
            {
                "id": uid.hex,
                "email": email,
                "is_admin": 1 if is_admin else 0,
                "plan": plan,
            },
        )
        await s.commit()
    return User(id=uid, email=email, is_admin=is_admin, plan=plan)


@asynccontextmanager
async def _api_client(
    maker: async_sessionmaker[AsyncSession],
    user: User,
) -> AsyncIterator[httpx.AsyncClient]:
    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


class _StubAdapter:
    """Offline source adapter double."""

    def __init__(
        self,
        source_name: str,
        display_label: str,
        jobs: list[dict[str, Any]],
        *,
        fail: bool = False,
        on_search: Any = None,
    ) -> None:
        self.source_name = source_name
        self.display_label = display_label
        self._jobs = jobs
        self._fail = fail
        self._on_search = on_search

    async def search_jobs(
        self,
        query: str = "",
        location: str | None = None,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        del query, location
        if self._on_search is not None:
            res = self._on_search()
            if asyncio.iscoroutine(res):
                await res
        if self._fail:
            raise RuntimeError("simulated source outage")
        return list(self._jobs[:limit])

    def parse_job_listing(self, raw: dict[str, Any]) -> SimpleNamespace:
        return SimpleNamespace(**raw)


# --------------------------------------------------------------------------- #
# Item 1: Start on demand + automatic start on a user-configured schedule
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item1_start_on_demand_and_idempotency(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="seeker1@example.com")

    async with _api_client(maker, user) as client:
        r1 = await client.post("/discovery/attempts")
        assert r1.status_code == 202
        body1 = r1.json()
        assert body1["already_running"] is False
        assert body1["attempt"]["phase"] == "queued"
        assert body1["attempt"]["trigger_kind"] == "manual"

        # Second click while still queued reuses the in-flight attempt.
        r2 = await client.post("/discovery/attempts")
        assert r2.status_code == 202
        body2 = r2.json()
        assert body2["already_running"] is True
        assert body2["attempt"]["id"] == body1["attempt"]["id"]


@pytest.mark.asyncio
async def test_item1_schedule_starts_attempt_automatically(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="scheduled@example.com")

    async with _api_client(maker, user) as client:
        upd = await client.put(
            "/discovery/schedule",
            json={
                "enabled": True,
                "cadence_minutes": 60,
                "max_duration_seconds": 120,
                "max_network_requests": 20,
                "max_model_tokens": 5000,
            },
        )
        assert upd.status_code == 200
        sched_body = upd.json()
        assert sched_body["enabled"] is True
        assert sched_body["cadence_minutes"] == 60
        assert sched_body["next_due_at"] is not None

    # Advance time past cadence so the scheduler sees it as due.
    future = datetime.now(UTC) + timedelta(minutes=65)
    async with maker() as s:
        enqueued = await enqueue_due_scheduled_attempts(s, now=future)
        await s.commit()
    assert len(enqueued) == 1

    # Worker claims and runs it cleanly.
    adapters = [_StubAdapter("remoteok", "Remote OK", [{"external_id": "1"}])]

    async def _save(_src: str, jobs: list[Any]) -> int:
        return len(jobs)

    claimed = await run_worker_iteration(
        maker,
        adapter_loader=lambda _uid: adapters,
        posting_saver=_save,
        now=future,
    )
    assert claimed == enqueued[0]

    async with _api_client(maker, user) as client:
        detail = await client.get(f"/discovery/attempts/{enqueued[0]}")
        assert detail.status_code == 200
        data = detail.json()
        assert data["trigger_kind"] == "scheduled"
        assert data["phase"] == "completed"


# --------------------------------------------------------------------------- #
# Item 2: Observe current state at a glance
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item2_observe_state_at_a_glance(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="observer@example.com")

    async with _api_client(maker, user) as client:
        initial = (await client.get("/discovery/status")).json()
        assert initial["is_working"] is False
        assert initial["working_since"] is None
        assert initial["last_finished_at"] is None
        assert initial["last_outcome"] is None

        started = (await client.post("/discovery/attempts")).json()["attempt"]
        attempt_id = UUID(started["id"])

        working = (await client.get("/discovery/status")).json()
        assert working["is_working"] is True
        assert working["working_since"] is not None
        assert working["current_attempt"]["id"] == str(attempt_id)

    await execute_attempt(
        maker,
        attempt_id,
        adapter_loader=lambda _u: [
            _StubAdapter("greenhouse", "Greenhouse", [{"external_id": "gh-1"}])
        ],
        posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
    )

    async with _api_client(maker, user) as client:
        after = (await client.get("/discovery/status")).json()
        assert after["is_working"] is False
        assert after["working_since"] is None
        assert after["last_finished_at"] is not None
        assert after["last_outcome"] == "completed"
        assert "Completed normally" in after["last_outcome_reason"]
        assert after["last_attempt_id"] == str(attempt_id)


# --------------------------------------------------------------------------- #
# Item 3: Stop an in-progress attempt promptly and record who stopped it
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item3_stop_queued_and_active_attempt(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="stopper@example.com")

    # 3a: Stop while queued.
    async with _api_client(maker, user) as client:
        a1 = (await client.post("/discovery/attempts")).json()["attempt"]
        stopped = await client.post(f"/discovery/attempts/{a1['id']}/stop")
        assert stopped.status_code == 200
        body = stopped.json()
        assert body["phase"] == "stopped_by_user"
        assert body["stop_actor_role"] == "user"
        assert body["stop_requested_by"] == str(user.id)
        assert body["finished_at"] is not None

    # 3b: Stop while actively running between sources.
    async with maker() as s:
        a2, _ = await enqueue_attempt(s, user.id, trigger_kind=TriggerKind.MANUAL)
        await s.commit()
        a2_id = a2.id

    second_source_called = False

    async def _request_stop_during_first_source() -> None:
        async with maker() as s:
            await request_stop(s, a2_id, actor_user_id=user.id, is_admin=False)
            await s.commit()

    def _mark_second() -> None:
        nonlocal second_source_called
        second_source_called = True

    adapters = [
        _StubAdapter(
            "source_a",
            "Source A",
            [{"external_id": "1"}],
            on_search=_request_stop_during_first_source,
        ),
        _StubAdapter(
            "source_b",
            "Source B",
            [{"external_id": "2"}],
            on_search=_mark_second,
        ),
    ]
    result = await execute_attempt(
        maker,
        a2_id,
        adapter_loader=lambda _u: adapters,
        posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
    )
    assert result is not None
    assert result.phase == AttemptPhase.STOPPED_BY_USER.value
    assert result.stop_actor_role == "user"
    assert result.stop_requested_by == user.id
    assert result.sources_checked == 1
    assert second_source_called is False


# --------------------------------------------------------------------------- #
# Item 4: Bound attempts by time, network requests, and model tokens
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item4_time_limit_stops_attempt_and_records_limit(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="timebound@example.com")

    async with maker() as s:
        attempt, _ = await enqueue_attempt(
            s,
            user.id,
            limits_override=AttemptLimits(
                max_duration_seconds=10,
                max_network_requests=50,
                max_model_tokens=5000,
            ),
        )
        await s.commit()
        aid = attempt.id

    ticks = iter([100.0, 100.5, 101.0, 115.0, 115.0, 115.0])

    def _clock() -> float:
        return next(ticks, 115.0)

    adapters = [
        _StubAdapter("s1", "Board One", [{"external_id": "1"}]),
        _StubAdapter("s2", "Board Two", [{"external_id": "2"}]),
    ]
    done = await execute_attempt(
        maker,
        aid,
        adapter_loader=lambda _u: adapters,
        posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
        clock=_clock,
    )
    assert done is not None
    assert done.phase == AttemptPhase.LIMIT_REACHED.value
    assert done.limit_hit == LimitKind.TIME.value
    assert "time limit" in (done.outcome_reason or "").lower()


@pytest.mark.asyncio
async def test_item4_network_request_limit_stops_attempt(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="netbound@example.com")

    async with maker() as s:
        attempt, _ = await enqueue_attempt(
            s,
            user.id,
            limits_override=AttemptLimits(
                max_duration_seconds=300,
                max_network_requests=1,
                max_model_tokens=5000,
            ),
        )
        await s.commit()
        aid = attempt.id

    adapters = [
        _StubAdapter("s1", "Board One", [{"external_id": "1"}]),
        _StubAdapter("s2", "Board Two", [{"external_id": "2"}]),
    ]
    done = await execute_attempt(
        maker,
        aid,
        adapter_loader=lambda _u: adapters,
        posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
    )
    assert done is not None
    assert done.phase == AttemptPhase.LIMIT_REACHED.value
    assert done.limit_hit == LimitKind.NETWORK.value
    assert done.network_requests_used == 1
    assert done.sources_checked == 1
    assert "network request limit" in (done.outcome_reason or "").lower()


@pytest.mark.asyncio
async def test_item4_model_token_limit_stops_attempt(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="tokenbound@example.com")

    async with maker() as s:
        attempt, _ = await enqueue_attempt(
            s,
            user.id,
            limits_override=AttemptLimits(
                max_duration_seconds=300,
                max_network_requests=50,
                max_model_tokens=500,
            ),
        )
        await s.commit()
        aid = attempt.id

    async def _hook(
        _uid: UUID,
        _listings: list[Any],
        tracker: LimitTracker,
        _log: Any,
    ) -> None:
        tracker.record_model_tokens(500)

    adapters = [_StubAdapter("s1", "Board One", [{"external_id": "1"}])]
    done = await execute_attempt(
        maker,
        aid,
        adapter_loader=lambda _u: adapters,
        posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
        post_ingest_hook=_hook,
    )
    assert done is not None
    assert done.phase == AttemptPhase.LIMIT_REACHED.value
    assert done.limit_hit == LimitKind.TOKENS.value
    assert done.model_tokens_used == 500
    assert "token limit" in (done.outcome_reason or "").lower()


# --------------------------------------------------------------------------- #
# Item 5: See what an attempt did (counts + limits usage)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item5_attempt_counts_and_usage(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="counts@example.com")

    async with maker() as s:
        attempt, _ = await enqueue_attempt(s, user.id)
        await s.commit()
        aid = attempt.id

    adapters = [
        _StubAdapter(
            "remoteok",
            "Remote OK",
            [{"external_id": "r1"}, {"external_id": "r2"}, {"external_id": "r3"}],
        ),
        _StubAdapter(
            "greenhouse",
            "Greenhouse",
            [{"external_id": "g1"}, {"external_id": "g2"}],
        ),
    ]

    async def _save(src: str, jobs: list[Any]) -> int:
        # Pretend 2 of 3 from remoteok are new, and 1 of 2 from greenhouse is new.
        return 2 if src == "remoteok" else 1

    async def _hook(
        _uid: UUID,
        _listings: list[Any],
        tracker: LimitTracker,
        _log: Any,
    ) -> None:
        tracker.record_model_tokens(350)

    await execute_attempt(
        maker,
        aid,
        adapter_loader=lambda _u: adapters,
        posting_saver=_save,
        post_ingest_hook=_hook,
    )

    async with _api_client(maker, user) as client:
        resp = await client.get(f"/discovery/attempts/{aid}")
        assert resp.status_code == 200
        d = resp.json()
        assert d["sources_checked"] == 2
        assert d["postings_found"] == 5
        assert d["postings_new"] == 3
        assert d["usage"]["network_requests_used"] == 2
        assert d["usage"]["model_tokens_used"] == 350
        assert d["usage"]["elapsed_seconds"] >= 0.0
        assert d["limits"]["max_duration_seconds"] == 300
        assert d["limits"]["max_network_requests"] == 100
        assert d["limits"]["max_model_tokens"] == 50000


# --------------------------------------------------------------------------- #
# Item 6: Browse past attempts newest first, paging, outcome filter, isolation
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item6_browse_paging_outcome_filter_and_isolation(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user_a = await _insert_user(maker, email="alice@example.com")
    user_b = await _insert_user(maker, email="bob@example.com")

    base = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)
    phases = [
        AttemptPhase.COMPLETED.value,
        AttemptPhase.FAILED.value,
        AttemptPhase.STOPPED_BY_USER.value,
        AttemptPhase.COMPLETED.value,
        AttemptPhase.LIMIT_REACHED.value,
    ]
    async with maker() as s:
        for idx, ph in enumerate(phases):
            s.add(
                DiscoveryAttempt(
                    user_id=user_a.id,
                    phase=ph,
                    queued_at=base + timedelta(hours=idx),
                    finished_at=base + timedelta(hours=idx, minutes=2),
                    outcome_reason=f"Outcome {idx}",
                )
            )
        # Another user's attempt must not appear in Alice's browse view.
        s.add(
            DiscoveryAttempt(
                user_id=user_b.id,
                phase=AttemptPhase.COMPLETED.value,
                queued_at=base + timedelta(hours=10),
                finished_at=base + timedelta(hours=10, minutes=1),
                outcome_reason="Bob attempt",
            )
        )
        await s.commit()

    async with _api_client(maker, user_a) as client:
        page1 = (await client.get("/discovery/attempts?limit=2&offset=0")).json()
        assert page1["total"] == 5
        assert page1["has_more"] is True
        assert [i["outcome_reason"] for i in page1["items"]] == [
            "Outcome 4",
            "Outcome 3",
        ]

        page2 = (await client.get("/discovery/attempts?limit=2&offset=2")).json()
        assert [i["outcome_reason"] for i in page2["items"]] == [
            "Outcome 2",
            "Outcome 1",
        ]
        assert page2["has_more"] is True

        page3 = (await client.get("/discovery/attempts?limit=2&offset=4")).json()
        assert [i["outcome_reason"] for i in page3["items"]] == ["Outcome 0"]
        assert page3["has_more"] is False

        filtered = (
            await client.get("/discovery/attempts?outcome=completed")
        ).json()
        assert filtered["total"] == 2
        assert all(i["phase"] == "completed" for i in filtered["items"])


# --------------------------------------------------------------------------- #
# Item 7: Read time-ordered event log of an attempt
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item7_attempt_event_log_ordered_with_severity(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="logs@example.com")

    async with maker() as s:
        attempt, _ = await enqueue_attempt(s, user.id)
        await s.commit()
        aid = attempt.id

    adapters = [
        _StubAdapter("broken_board", "Broken Board", [], fail=True),
        _StubAdapter("remoteok", "Remote OK", [{"external_id": "ok-1"}]),
    ]
    await execute_attempt(
        maker,
        aid,
        adapter_loader=lambda _u: adapters,
        posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
    )

    async with _api_client(maker, user) as client:
        resp = await client.get(f"/discovery/attempts/{aid}/events")
        assert resp.status_code == 200
        events = resp.json()["items"]
        assert len(events) >= 4
        seqs = [ev["seq"] for ev in events]
        assert seqs == sorted(seqs)
        assert all(ev["severity"] in ("info", "warning", "error") for ev in events)
        assert all(isinstance(ev["message"], str) and ev["message"] for ev in events)
        assert any(
            ev["severity"] == EventLevel.ERROR.value and "Broken Board" in ev["message"]
            for ev in events
        )
        assert any("Remote OK" in ev["message"] for ev in events)

        # Paging with after_seq returns strictly newer events.
        tail = (
            await client.get(f"/discovery/attempts/{aid}/events?after_seq={seqs[1]}")
        ).json()["items"]
        assert [ev["seq"] for ev in tail] == seqs[2:]


# --------------------------------------------------------------------------- #
# Item 8: Administrator cross-user visibility and ability to stop any attempt
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item8_admin_reads_all_users_and_stops_any_attempt(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    alice = await _insert_user(maker, email="alice-m@example.com")
    bob = await _insert_user(maker, email="bob-m@example.com")
    admin = await _insert_user(maker, email="operator@example.com", is_admin=True)

    async with maker() as s:
        a1, _ = await enqueue_attempt(s, alice.id)
        b1, _ = await enqueue_attempt(s, bob.id)
        await s.commit()
        a1_id, b1_id = a1.id, b1.id

    # Regular user cannot access admin endpoints.
    async with _api_client(maker, alice) as client:
        denied = await client.get("/admin/discovery/attempts")
        assert denied.status_code == 403

    # Admin sees both users' attempts, details, events, overview, and can stop Bob's.
    async with _api_client(maker, admin) as client:
        overview = (await client.get("/admin/discovery/overview")).json()
        assert overview["active_attempts"] == 2
        assert overview["healthy"] is True
        assert overview["logs_hint"]

        all_attempts = (await client.get("/admin/discovery/attempts")).json()
        assert all_attempts["total"] == 2
        emails = {item["user_email"] for item in all_attempts["items"]}
        assert emails == {"alice-m@example.com", "bob-m@example.com"}

        detail = await client.get(f"/admin/discovery/attempts/{a1_id}")
        assert detail.status_code == 200

        events = await client.get(f"/admin/discovery/attempts/{a1_id}/events")
        assert events.status_code == 200
        assert len(events.json()["items"]) >= 1

        stopped = await client.post(f"/admin/discovery/attempts/{b1_id}/stop")
        assert stopped.status_code == 200
        sbody = stopped.json()
        assert sbody["phase"] == "stopped_by_user"
        assert sbody["stop_actor_role"] == "admin"
        assert sbody["stop_requested_by"] == str(admin.id)


# --------------------------------------------------------------------------- #
# Triage refresh real dispatch integration
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_triage_refresh_enqueues_discovery_attempt(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="triage@example.com", plan="pro")

    @asynccontextmanager
    async def _fake_get_session() -> AsyncIterator[AsyncSession]:
        async with maker() as s:
            yield s

    monkeypatch.setattr("core.discovery.dispatch.get_session", _fake_get_session)

    async with _api_client(maker, user) as client:
        resp = await client.post("/triage/refresh")
        assert resp.status_code == 202
        run_id = UUID(resp.json()["run_id"])

        # Attempt is visible through the discovery API with trigger_kind=triage_refresh.
        detail = await client.get(f"/discovery/attempts/{run_id}")
        assert detail.status_code == 200
        assert detail.json()["trigger_kind"] == "triage_refresh"


# --------------------------------------------------------------------------- #
# Worker claim, Alembic migration chain, and maintenance scheduler
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_worker_claim_fifo(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    u1 = await _insert_user(maker, email="fifo1@example.com")
    u2 = await _insert_user(maker, email="fifo2@example.com")
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)

    async with maker() as s:
        a1, _ = await enqueue_attempt(s, u1.id, now=t0)
        a2, _ = await enqueue_attempt(s, u2.id, now=t0 + timedelta(seconds=5))
        await s.commit()

    async with maker() as s:
        c1 = await claim_next_queued_attempt(s)
        c2 = await claim_next_queued_attempt(s)
        c3 = await claim_next_queued_attempt(s)
        await s.commit()
    assert c1 == a1.id
    assert c2 == a2.id
    assert c3 is None


def test_alembic_migration_chains_from_newest_head() -> None:
    mig_path = (
        Path(__file__).resolve().parents[2]
        / "core"
        / "db"
        / "migrations"
        / "versions"
        / "2026_12_02_0001_discovery_attempts.py"
    )
    assert mig_path.exists()
    spec = importlib.util.spec_from_file_location("mig_discovery", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "2026_12_02_0001"
    assert mod.down_revision == "2026_05_02_0002"
    src = mig_path.read_text(encoding="utf-8")
    assert "idx_discovery_attempts_user_queued" in src
    assert "idx_discovery_attempts_user_phase_queued" in src
    assert "idx_discovery_attempts_inflight_user" in src


@pytest.mark.asyncio
async def test_maintenance_scheduler_specs_and_advisory_lock(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    tasks = load_periodic_tasks()
    ids = {task["task_id"] for task in tasks}
    assert {"retention_sweep", "cap_recycler", "health_snapshot", "scheduler_heartbeat"} <= ids

    ran: list[str] = []

    async def _dummy_handler(_session: AsyncSession) -> int:
        ran.append("ok")
        return 3

    task: PeriodicTask = {
        "task_id": "dummy_job",
        "lease_id": 999_001,
        "period_seconds": 60,
        "execute": _dummy_handler,
    }
    touched = await run_periodic_task(maker, task)
    assert touched == 3
    assert ran == ["ok"]

    async with PostgresLease(maker, "dummy_ctx", 999_002) as lease:
        assert lease.acquired is True
        assert lease.session is not None
        lease.rows_touched = 1
