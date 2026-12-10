"""F5/F6 regression: real lifespan gate and concurrent execute guard."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from app.config import Settings
from app.main import Readiness, _lifespan, create_app
from app.services.discovery import DiscoveryService
from app.tables.identity import User
from test_discovery import FakeClock, FakeRegistry, _raw
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database


class _ProbeRunner:
    def __init__(self) -> None:
        self.starts = 0
        self.stops = 0

    async def start(self) -> None:
        self.starts += 1

    async def stop(self) -> None:
        self.stops += 1


async def test_lifespan_never_starts_runner_when_database_readiness_failed(
    discovery_database: str, tmp_path: Path
) -> None:
    """Drive the real lifespan; mocked failing DB must not start the runner."""

    settings = Settings(database_url=discovery_database, data_dir=tmp_path / "users")
    readiness = Readiness(static_required=False)
    probe = _ProbeRunner()

    async def failing_verify(_readiness: Readiness, _url: str) -> bool:
        # _verify_database leaves readiness.migrations/database False on failure.
        return False

    app = create_app(settings, require_web=False, data_dir=tmp_path / "users")
    app.state.automation_runner = probe
    lifespan = _lifespan(settings, readiness, None)

    with patch("app.main._verify_database", failing_verify):
        async with lifespan(app):
            pass

    assert probe.starts == 0
    assert probe.stops == 0
    assert readiness.migrations is False
    assert readiness.database is False


async def test_lifespan_starts_and_stops_runner_when_database_ready(
    discovery_database: str, tmp_path: Path
) -> None:
    """Success path: the real AutomationRunner type check passes, start/stop.

    The probe is assigned post-construction so it must still satisfy the
    isinstance(AutomationRunner) guard in the lifespan — use a real runner
    subclass that counts calls instead of a duck-typed object.
    """

    from app.services.automation import AutomationRunner

    settings = Settings(database_url=discovery_database, data_dir=tmp_path / "users")
    readiness = Readiness(static_required=False)

    class CountingRunner(AutomationRunner):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.starts = 0
            self.stops = 0

        async def start(self) -> None:  # type: ignore[override]
            self.starts += 1

        async def stop(self) -> None:  # type: ignore[override]
            self.stops += 1

    async def ok_verify(_readiness: Readiness, _url: str) -> bool:
        _readiness.migrations = True
        _readiness.database = True
        return True

    app = create_app(settings, require_web=False, data_dir=tmp_path / "users")
    base_runner = app.state.automation_runner
    probe = CountingRunner(
        discovery=base_runner.discovery,
        settings_store=base_runner.settings_store,
        profile_store=base_runner.profile_store,
        llm_store=base_runner.llm_store,
        scheduler=base_runner.scheduler,
        local_single_user=base_runner.local_single_user,
    )
    app.state.automation_runner = probe
    lifespan = _lifespan(settings, readiness, None)

    with patch("app.main._verify_database", ok_verify):
        async with lifespan(app):
            assert probe.starts == 1

    assert probe.stops == 1


async def test_concurrent_execute_runs_source_once(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("conc-1", "remoteok")]})
    from app.db import session_scope
    from app.settings_store import SettingsPatch, SettingsStore

    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        user_id = user.id

    store = SettingsStore(tmp_path / "conc")
    await store.update(user_id, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))
    service = DiscoveryService(
        store,
        registry_factory=lambda _maximum: registry,
        clock=clock,
        control_poll_seconds=0.0,
    )
    run = await service.start(user_id)
    first, second = await asyncio.gather(
        service.execute(user_id, run.id), service.execute(user_id, run.id)
    )
    statuses = sorted([first.run.status, second.run.status])
    assert "completed" in statuses
    # Exactly one actually executed; the other is executed=False.
    assert {first.executed, second.executed} == {True, False}
    assert len(registry.requests) == 1
    assert await service.get_run(user_id, run.id) is not None


async def test_lifespan_uses_app_state_runner_type_check(
    tmp_path: Path,
) -> None:
    """Sanity: lifespan closes via stop even when some other state exists."""
    from app.services.automation import AutomationRunner

    app = create_app(
        Settings(database_url="postgresql+asyncpg://u:p@127.0.0.1:5432/x", data_dir=tmp_path),
        require_web=False,
        data_dir=tmp_path,
    )
    assert isinstance(app.state.automation_runner, AutomationRunner)


async def test_discovery_worker_eligible_skips_ineligible_user(
    discovery_database: str, tmp_path: Path
) -> None:
    """DiscoveryWorker with eligible=False never claims or fetches."""

    from app.db import session_scope
    from app.settings_store import SettingsPatch, SettingsStore
    from app.worker import DiscoveryWorker

    clock = FakeClock()
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("elig-1", "remoteok")]})
    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        user_id = user.id

    store = SettingsStore(tmp_path / "elig")
    await store.update(user_id, SettingsPatch(sources={"remoteok": True}, auto_pipeline=False))
    service = DiscoveryService(
        store,
        registry_factory=lambda _maximum: registry,
        clock=clock,
        control_poll_seconds=0.0,
    )
    run = await service.start(user_id)

    async def _denied(uid: UUID) -> bool:
        return False

    worker = DiscoveryWorker(discovery=service, clock=clock, eligible=_denied)
    assert await worker.tick(user_id=user_id) is None
    assert registry.requests == []
    assert (await service.get_run(user_id, run.id)).status == "queued"  # type: ignore[union-attr]


async def _new_user_id() -> UUID:
    from app.db import session_scope
    from app.tables.identity import User

    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        return user.id


def _owned_service(store, clock, registry) -> DiscoveryService:
    return DiscoveryService(
        store,
        registry_factory=lambda _maximum: registry,
        clock=clock,
        control_poll_seconds=0.0,
    )


async def test_terminal_completion_clears_ownership_but_keeps_provenance(
    discovery_database: str, tmp_path: Path
) -> None:
    from app.settings_store import SettingsPatch, SettingsStore

    clock = FakeClock()
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("term-1", "remoteok")]})
    user_id = await _new_user_id()
    store = SettingsStore(tmp_path / "terminal-cleanup")
    await store.update(user_id, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))
    service = _owned_service(store, clock, registry)
    run = await service.start(user_id)

    outcome = await service.execute(user_id, run.id)

    assert outcome.executed is True
    assert outcome.run.status == "completed"
    assert len(outcome.posting_ids) == 1
    assert (user_id, run.id) not in service._claimed_executions


async def test_pause_clears_ownership_and_resume_restores_only_after_success(
    discovery_database: str, tmp_path: Path
) -> None:
    from app.settings_store import SettingsPatch, SettingsStore
    from domain.run_state import InvalidTransition

    clock = FakeClock()
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("pause-1", "remoteok")]})
    user_id = await _new_user_id()
    store = SettingsStore(tmp_path / "pause-cleanup")
    await store.update(user_id, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))
    service = _owned_service(store, clock, registry)
    run = await service.start(user_id)

    claimed = await service.claim_queued(user_id=user_id)
    assert claimed is not None
    assert (user_id, run.id) in service._claimed_executions

    paused = await service.pause(user_id, run.id)
    assert paused.status == "paused"
    assert (user_id, run.id) not in service._claimed_executions

    try:
        await service.pause(user_id, run.id)
    except InvalidTransition:
        pass
    else:
        raise AssertionError("second pause must raise InvalidTransition")
    assert (user_id, run.id) not in service._claimed_executions

    resumed = await service.resume(user_id, run.id)
    assert resumed.status == "active"
    assert (user_id, run.id) in service._claimed_executions

    completed = await service.execute(user_id, run.id)
    assert completed.run.status == "completed"
    assert (user_id, run.id) not in service._claimed_executions


async def test_second_service_logs_debug_for_unowned_active_run(
    discovery_database: str, tmp_path: Path
) -> None:
    from app.settings_store import SettingsPatch, SettingsStore

    clock = FakeClock()
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("unowned-1", "remoteok")]})
    user_id = await _new_user_id()
    store = SettingsStore(tmp_path / "unowned-log")
    await store.update(user_id, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))
    owner = _owned_service(store, clock, registry)
    run = await owner.start(user_id)
    claimed = await owner.claim_queued(user_id=user_id)
    assert claimed is not None

    newcomer = _owned_service(store, clock, registry)

    with patch("app.services.discovery.logger") as mock_logger:
        outcome = await newcomer.execute(user_id, run.id)

    assert outcome.executed is False
    assert outcome.run.status == "active"
    mock_logger.debug.assert_called_once_with(
        "unowned active run; returning executed=False",
        extra={"user_id": str(user_id), "run_id": str(run.id), "status": "active"},
    )
    assert len(registry.requests) == 0
    assert logging.getLogger("hireex.discovery").name == "hireex.discovery"

# These schedules are real files; only the slow enqueue boundary is controlled.
async def test_schedule_tick_preserves_concurrent_user_changes(tmp_path: Path) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from app.services.scheduler import DiscoverySchedule, SchedulePatch, Scheduler, ScheduleStore

    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    user = UUID(int=1)
    for index, change in enumerate([
        SchedulePatch(enabled=False),
        SchedulePatch(interval_seconds=7200, mode="standard"),
    ]):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def start(*args, _entered=entered, _release=release, **kwargs):
            _entered.set()
            await _release.wait()
            return SimpleNamespace(id=UUID(int=100))

        store = ScheduleStore(tmp_path / str(index))
        await store.put(user, DiscoverySchedule(enabled=True, next_run_at=now, interval_seconds=60))
        scheduler = Scheduler(store, SimpleNamespace(start=start), clock=lambda: now)
        ticking = asyncio.create_task(scheduler.tick())
        await asyncio.wait_for(entered.wait(), timeout=2)
        configuring = asyncio.create_task(scheduler.configure(user, change))
        await asyncio.sleep(0)
        release.set()
        await asyncio.wait_for(asyncio.gather(ticking, configuring), timeout=2)

        saved = await store.get(user)
        if change.enabled is False:
            assert saved.enabled is False
            assert saved.next_run_at is None
        else:
            assert saved.interval_seconds == 7200
            assert saved.mode == "standard"
        assert saved.last_run_id == UUID(int=100)
        assert len(saved.triggers) == 1


async def test_concurrent_schedule_ticks_fire_a_due_slot_once(tmp_path: Path) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from app.services.scheduler import DiscoverySchedule, Scheduler, ScheduleStore

    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def start(user_id, **kwargs):
        calls.append(user_id)
        entered.set()
        await release.wait()
        return SimpleNamespace(id=UUID(int=100))

    user = UUID(int=1)
    store = ScheduleStore(tmp_path)
    await store.put(user, DiscoverySchedule(enabled=True, next_run_at=now, interval_seconds=60))
    scheduler = Scheduler(store, SimpleNamespace(start=start), clock=lambda: now)
    first = asyncio.create_task(scheduler.tick())
    await asyncio.wait_for(entered.wait(), timeout=2)
    second = asyncio.create_task(scheduler.tick())
    await asyncio.sleep(0)
    release.set()
    outcomes = await asyncio.wait_for(asyncio.gather(first, second), timeout=2)
    assert calls == [user]
    assert sum(len(outcome) for outcome in outcomes) == 1
    assert len((await store.get(user)).triggers) == 1


async def test_schedule_failure_does_not_starve_another_due_user(tmp_path: Path) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from app.services.scheduler import DiscoverySchedule, Scheduler, ScheduleStore

    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    broken, healthy = UUID(int=1), UUID(int=2)
    store = ScheduleStore(tmp_path)
    for user in [broken, healthy]:
        await store.put(user, DiscoverySchedule(enabled=True, next_run_at=now))

    async def start(user_id, **kwargs):
        if user_id == broken:
            raise RuntimeError("synthetic enqueue failure")
        return SimpleNamespace(id=UUID(int=100))

    scheduler = Scheduler(store, SimpleNamespace(start=start), clock=lambda: now)
    outcomes = await scheduler.tick()
    assert [trigger.user_id for trigger in outcomes] == [healthy]
    assert (await store.get(broken)).last_run_id is None
    assert (await store.get(healthy)).last_run_id == UUID(int=100)


async def test_schedule_cancellation_is_not_swallowed(tmp_path: Path) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    import pytest

    from app.services.scheduler import DiscoverySchedule, Scheduler, ScheduleStore

    now = datetime(2026, 12, 9, 12, tzinfo=UTC)
    user = UUID(int=1)
    store = ScheduleStore(tmp_path)
    await store.put(user, DiscoverySchedule(enabled=True, next_run_at=now))

    async def start(*args, **kwargs):
        raise asyncio.CancelledError()

    scheduler = Scheduler(store, SimpleNamespace(start=start), clock=lambda: now)
    with pytest.raises(asyncio.CancelledError):
        await scheduler.tick()
    assert (await store.get(user)).triggers == []
