"""Schedules, worker recovery, event streams and the shared start entrypoint."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.routes.discovery import router as discovery_router
from app.routes.events import router as events_router
from app.services.discovery import DiscoveryService, ExecutionOutcome, start_discovery
from app.services.scheduler import (
    DiscoverySchedule,
    SchedulePatch,
    Scheduler,
    ScheduleStore,
)
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.discovery import activate_run
from app.tables.identity import User
from app.tables.scoring import JobScoreRow
from app.worker import DiscoveryWorker
from test_discovery import FakeClock, FakeRegistry, _raw
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database

NOW = datetime(2026, 12, 8, 9, tzinfo=UTC)


async def _verifier(request: Any, session: Any) -> User | None:
    raw = request.headers.get("x-test-user")
    if not raw:
        return None
    try:
        identifier = UUID(raw)
    except ValueError:
        return None
    return await session.get(User, identifier)


def _app(database_url: str, data_dir: Path) -> Any:
    app = create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            jwt_secret="synthetic-secret-only-for-scheduler",
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=_verifier,
    )
    app.include_router(discovery_router)
    app.include_router(events_router)
    return app


async def _remoteok_store(root: Path, user_id: UUID) -> SettingsStore:
    store = SettingsStore(root)
    await store.update(user_id, SettingsPatch(sources={"remoteok": True}))
    return store


async def _create_user() -> UUID:
    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        return user.id


def _scheduler(store: SettingsStore, clock: FakeClock, registry: FakeRegistry) -> Scheduler:
    service = DiscoveryService(
        store,
        registry_factory=lambda _maximum: registry,
        clock=clock,
        control_poll_seconds=0.0,
    )
    return Scheduler(
        store=ScheduleStore(store.data_dir),
        discovery=service,
        clock=clock,
    )


async def test_schedule_recovery_stream_and_shared_start(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _create_user()
    store = await _remoteok_store(tmp_path / "data", user)
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("sched-1", "remoteok")]})
    scheduler = _scheduler(store, clock, registry)
    async def allowed(_user_id: UUID | None) -> bool:
        return True

    worker = DiscoveryWorker(discovery=scheduler.discovery, clock=clock, eligible=allowed)

    # Construction and a first idle pass enqueue nothing and fetch nothing.
    assert (await scheduler.discovery.history(user)).total == 0
    assert await scheduler.tick() == []
    assert registry.requests == []

    # A disabled schedule is never due, even with a past due time.
    await scheduler.store.put(
        user,
        DiscoverySchedule(
            enabled=False,
            interval_seconds=60,
            next_run_at=clock() - timedelta(minutes=5),
        ),
    )
    assert await scheduler.due() == []
    assert await scheduler.tick() == []
    assert (await scheduler.discovery.history(user)).total == 0

    # An enabled due Lite schedule enqueues a Lite-bounded run.
    configured = await scheduler.configure(
        user,
        SchedulePatch(
            enabled=True,
            interval_seconds=60,
            mode="lite",
            next_run_at=clock() - timedelta(seconds=1),
        ),
    )
    assert configured.enabled is True
    triggers = await scheduler.tick()
    assert len(triggers) == 1
    triggered = await scheduler.discovery.get_run(user, triggers[0].run_id)
    assert triggered is not None
    assert triggered.status == "queued"
    assert triggered.limits.max_wall_seconds == 300
    assert triggered.limits.max_network_calls == 100

    # The bounded worker drains the queue and the run completes with real data.
    outcome = await worker.tick()
    assert outcome is not None
    assert outcome.run.status == "completed"
    assert outcome.accepted == 1
    history = await scheduler.discovery.history(user)
    assert history.total == 1
    assert history.items[0].status == "completed"

    # The advanced cadence is not due again; after the interval it is.
    assert await scheduler.tick() == []
    clock.advance(61)
    again = await scheduler.tick()
    assert len(again) == 1
    assert again[0].run_id != triggers[0].run_id

    # Disabling stops future firings while keeping history.
    await scheduler.disable(user)
    clock.advance(120)
    assert await scheduler.tick() == []
    retained = await scheduler.get(user)
    assert retained.enabled is False
    assert retained.next_run_at is None

    # Orphan recovery: an active run past its lease is reclaimed as failed.
    orphan_user = await _create_user()
    orphan_store = await _remoteok_store(tmp_path / "orphan", orphan_user)
    orphan_service = DiscoveryService(
        orphan_store, registry_factory=lambda _m: registry, clock=clock
    )
    orphan_run = await orphan_service.start(orphan_user)
    async with session_scope(user_id=orphan_user) as session:
        await activate_run(
            session, orphan_user, orphan_run.id, now=clock(), lease_seconds=5
        )
    clock.advance(10)
    orphan_worker = DiscoveryWorker(discovery=orphan_service, clock=clock)
    assert await orphan_worker.tick(user_id=orphan_user) is None
    reclaimed = await orphan_service.get_run(orphan_user, orphan_run.id)
    assert reclaimed is not None
    assert reclaimed.status == "failed"
    assert reclaimed.stop_reason == "lease expired"
    assert reclaimed.stop_actor == "system"

    # UI and MCP starts converge on the same open run id.
    shared_user = await _create_user()
    shared_store = await _remoteok_store(tmp_path / "shared", shared_user)
    shared_service = DiscoveryService(shared_store, clock=clock)
    ui_run = await shared_service.start(shared_user)
    mcp_run = await start_discovery(shared_store, shared_user)
    again_run = await start_discovery(shared_store, shared_user)
    assert {ui_run.id, mcp_run.id, again_run.id} == {ui_run.id}


async def test_execute_matches_are_scored_and_limited_to_the_confirmed_slice(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("previous", "remoteok")]})
    app = _app(discovery_database, tmp_path / "matches")
    settings = app.state.settings_store
    service = DiscoveryService(
        settings, registry_factory=lambda _maximum: registry, clock=clock, control_poll_seconds=0.0
    )
    app.state.discovery_service = service
    user = await _create_user()
    await settings.update(
        user,
        SettingsPatch(sources={"remoteok": True}, blocked_companies=["Synthetic remoteok blocked"]),
    )

    async def execute_and_score(user_id: UUID, run_id: UUID) -> ExecutionOutcome:
        outcome = await service.execute(user_id, run_id)
        async with session_scope(user_id=user_id) as session:
            for index, posting_id in enumerate(outcome.posting_ids):
                score = Decimal(100 - index)
                session.add(JobScoreRow(
                    user_id=user_id, posting_id=posting_id, score=score, raw_score=score,
                    model_fit=score, freshness=Decimal(100), reasoning="", tailoring="",
                    model="fixture", requested_model="fixture", provider="local", profile_version=1,
                ))
        return outcome

    app.state.automation_runner = SimpleNamespace(execute_with_auto_match=execute_and_score)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://localhost",
        headers={"x-test-user": str(user)},
    ) as client:
        old = await service.start(user)
        previous = await client.post(f"/api/discovery/runs/{old.id}/execute")
        assert previous.status_code == 200, previous.text
        assert previous.json().get("matches") is None
        before = await client.get("/api/jobs")
        assert before.status_code == 200, before.text
        prior_ids = {item["id"] for item in before.json()["items"]}
        assert len(prior_ids) == 1

        postings = ["blocked", *(f"current-{index}" for index in range(6))]
        registry.plan[("remoteok", None)] = [_raw(name, "remoteok") for name in postings]
        run = await service.start(user)
        endpoint = f"/api/discovery/runs/{run.id}/execute"
        result = await client.post(endpoint, params={"include_matches": "true"})
        assert result.status_code == 200, result.text
        assert result.json()["executed"] is True
        assert result.json()["scope"] == "this_execution"

        saved = await client.get("/api/jobs", params={"sort": "adjusted"})
        assert saved.status_code == 200, saved.text
        current = [item for item in saved.json()["items"] if item["id"] not in prior_ids]
        matches = result.json()["matches"]
        assert len(current) == 6
        assert len(matches) == 5
        assert all(match["company"] != "Synthetic remoteok blocked" for match in matches)
        assert [(match["id"], match["score"]) for match in matches] == [
            (item["id"], item["score"]) for item in current[:5]
        ]
        assert matches[0]["score"] == 99

        repeated = await client.post(endpoint, params={"include_matches": "true"})
        assert repeated.status_code == 200, repeated.text
        assert repeated.json()["executed"] is False
        assert repeated.json()["scope"] == "unavailable"
        assert repeated.json()["matches"] is None

        registry.plan[("remoteok", None)] = []
        no_matches = await service.start(user)
        empty = await client.post(
            f"/api/discovery/runs/{no_matches.id}/execute", params={"include_matches": "true"}
        )
        assert empty.status_code == 200, empty.text
        assert empty.json()["executed"] is True
        assert empty.json()["scope"] == "this_execution"
        assert empty.json()["matches"] == []


async def test_routes_start_control_stream_and_reconnect(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("route-1", "remoteok")]})
    app = _app(discovery_database, tmp_path / "routes")
    service = DiscoveryService(
        app.state.settings_store,
        registry_factory=lambda _maximum: registry,
        clock=clock,
        control_poll_seconds=0.0,
    )
    app.state.discovery_service = service
    app.state.automation_runner = None  # manual execute stays plain here
    app.state.discovery_clock = clock
    app.state.discovery_stream_poll_seconds = 0.0

    async def no_sleep(_seconds: float) -> None:
        return None

    app.state.discovery_stream_sleep = no_sleep

    user = await _create_user()
    await app.state.settings_store.update(user, SettingsPatch(sources={"remoteok": True}))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user)},
    ) as client:
        first = await client.post("/api/discovery/runs", json={"mode": "lite"})
        assert first.status_code == 200, first.text
        run_id = first.json()["id"]
        second = await client.post("/api/discovery/runs", json={"mode": "standard"})
        assert second.json()["id"] == run_id
        assert second.json()["limits"]["max_wall_seconds"] == 300

        executed = await client.post(f"/api/discovery/runs/{run_id}/execute")
        assert executed.status_code == 200, executed.text
        payload = executed.json()
        assert payload["run"]["status"] == "completed"
        assert payload["accepted"] == 1

        listing = await client.get("/api/discovery/runs")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1
        assert listing.json()["items"][0]["id"] == run_id

        detail = await client.get(f"/api/discovery/runs/{run_id}")
        assert detail.status_code == 200
        assert detail.json()["status"] == "completed"

        polling = await client.get(f"/api/discovery/runs/{run_id}/events")
        assert polling.status_code == 200
        events = polling.json()["events"]
        sequences = [event["sequence"] for event in events]
        assert sequences == sorted(set(sequences))
        assert polling.json()["poll_interval_ms"] == 3000

        last = sequences[-1]
        reconnect = await client.get(
            f"/api/discovery/runs/{run_id}/events?after={last - 1}"
        )
        assert [event["sequence"] for event in reconnect.json()["events"]] == [last]
        headed = await client.get(
            f"/api/discovery/runs/{run_id}/events",
            headers={"last-event-id": str(last)},
        )
        assert headed.json()["events"] == []

        async with client.stream(
            "GET", f"/api/discovery/runs/{run_id}/events/stream"
        ) as response:
            body = (await response.aread()).decode()
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert "retry: 3000" in body
        assert "event: end" in body
        streamed = [
            int(line.removeprefix("id: "))
            for line in body.splitlines()
            if line.startswith("id: ")
        ]
        assert streamed == sequences

        # A queued run is not terminal: the stream returns at its deadline and
        # the polling fallback is the compatible contract for a hidden tab.
        queued = await client.post("/api/discovery/runs", json={"mode": "lite"})
        queued_id = queued.json()["id"]
        async with client.stream(
            "GET",
            f"/api/discovery/runs/{queued_id}/events/stream?max_seconds=0.05",
        ) as pending:
            pending_body = (await pending.aread()).decode()
        assert "retry: 3000" in pending_body
        assert "event: end" not in pending_body

        # Control routes enforce legal transitions.
        illegal = await client.post(f"/api/discovery/runs/{queued_id}/pause")
        assert illegal.status_code == 409
        resumed = await client.post(f"/api/discovery/runs/{queued_id}/resume")
        assert resumed.json()["status"] == "active"
        paused = await client.post(f"/api/discovery/runs/{queued_id}/pause")
        assert paused.json()["status"] == "paused"
        stopped = await client.post(
            f"/api/discovery/runs/{queued_id}/stop", json={"reason": "route stop"}
        )
        assert stopped.json()["status"] == "stopped_by_user"
        assert stopped.json()["stop_reason"] == "route stop"

        missing = await client.get(f"/api/discovery/runs/{UUID(int=0)}")
        assert missing.status_code == 404

        # Schedule CRUD and trigger history through the same router surface.
        schedule = await client.get("/api/discovery/schedule")
        assert schedule.json()["enabled"] is False
        updated = await client.put(
            "/api/discovery/schedule",
            json={
                "enabled": True,
                "interval_seconds": 60,
                "mode": "lite",
                "next_run_at": (clock() - timedelta(seconds=1)).isoformat(),
            },
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["enabled"] is True
        scheduled = Scheduler(
            store=ScheduleStore(app.state.settings_store.data_dir),
            discovery=service,
            clock=clock,
        )
        fired = await scheduled.tick()
        assert len(fired) == 1
        triggers = await client.get("/api/discovery/schedule/triggers")
        assert len(triggers.json()) == 1
        disabled = await client.delete("/api/discovery/schedule")
        assert disabled.json()["enabled"] is False

    history = await service.history(user)
    assert history.total >= 2
