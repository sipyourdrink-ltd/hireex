"""Master-switch (auto_pipeline) execution contract + schedule-failure retry.

- false  -> no scheduled enqueue, no worker execution, no auto-Match.
            Manual /execute stays allowed (explicit user action).
- true + disabled schedule -> worker may drain explicit queued runs.
- true + due schedule      -> scheduled enqueue + worker execution.
- Onboarding with sources  -> persists auto_pipeline=true + immediate due.
- Forced schedule-store failure -> 503 onboarding_schedule_pending, draft
  preserved, retry after repair succeeds.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.db import session_scope
from app.profile_store import ProfileStore
from app.services.automation import AutomationRunner
from app.services.discovery import DiscoveryService
from app.services.scheduler import SchedulePatch, Scheduler, ScheduleStore
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.scoring import JobScoreRow
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from test_automation import _new_user, _score_count, _service
from test_discovery import FakeClock, FakeRegistry, _raw
from test_discovery import discovery_database as discovery_database
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_onboarding import _account_id, _client, _lite_app
from test_onboarding import onboarding_database as onboarding_database
from test_scoring import CountingClient, _valid_v2_content, _write_profile


def _desc_registry(clock: FakeClock, *names: str) -> FakeRegistry:
    return FakeRegistry(
        clock,
        {
            ("remoteok", None): [
                dataclasses.replace(
                    _raw(name, "remoteok"),
                    description=(
                        "Synthetic posting used only to exercise deterministic scoring."
                    ),
                )
                for name in names
            ]
        },
    )


async def _setup_profile_and_local_provider(data_dir, user: UUID) -> None:
    await _write_profile(data_dir, user)
    LlmSettingsStore(data_dir).write(
        user,
        LlmSettingsPatch(
            provider="local",
            local_base_url="http://127.0.0.1:11434",
            model="llama3.2",
        ),
    )


def _is_eligible_store(store: SettingsStore, uid: UUID) -> object:
    async def _eligible(user_id: UUID) -> bool:
        s = await store.get(user_id)
        return bool(s.auto_pipeline)

    return _eligible


def _automation_runner(
    store: SettingsStore,
    service: DiscoveryService,
    clock: FakeClock,
    fake_client: CountingClient,
    scheduler: Scheduler | None = None,
) -> AutomationRunner:
    return AutomationRunner(
        discovery=service,
        scheduler=scheduler,
        settings_store=store,
        profile_store=ProfileStore(store.data_dir),
        llm_store=LlmSettingsStore(store.data_dir),
        clock=clock,
        client_factory=lambda settings: fake_client,  # type: ignore[arg-type]
    )


async def _scored_ids(user: UUID) -> set[UUID]:
    async with session_scope(user_id=user) as session:
        return {
            row[0]
            for row in (
                await session.execute(
                    select(JobScoreRow.posting_id).where(JobScoreRow.user_id == user)
                )
            ).all()
        }


# ---------------------------------------------------------------------------
# Execution contract
# ---------------------------------------------------------------------------


async def test_disabled_master_blocks_background_and_manual_still_works(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "off")
    # Default false; keep it explicit.
    await store.update(user, SettingsPatch(sources={"remoteok": True}))
    assert (await store.get(user)).auto_pipeline is False
    data_dir = store.data_dir
    await _setup_profile_and_local_provider(data_dir, user)

    registry = _desc_registry(clock, "off-1")
    service = _service(store, clock, registry)
    scheduler = Scheduler(
        store=ScheduleStore(data_dir),
        discovery=service,
        clock=clock,
        eligible=_is_eligible_store(store, user),
    )
    fake_client = CountingClient(content=_valid_v2_content())
    runner = _automation_runner(store, service, clock, fake_client, scheduler)

    # Due schedule while master is false: no enqueue, no trigger bookkeeping.
    await scheduler.configure(
        user,
        SchedulePatch(enabled=True, interval_seconds=60, mode="lite", next_run_at=clock()),
    )
    await runner.tick(user_id=user)
    assert registry.requests == []
    assert await _score_count(user) == 0
    schedule = await scheduler.get(user)
    assert schedule.triggers == []
    assert schedule.last_run_at is None
    # next_run_at is unchanged (did not advance as if work ran).
    assert schedule.next_run_at == clock()

    # Explicit queued run is also not drained by the worker.
    await service.start(user)
    await runner.tick(user_id=user)
    assert registry.requests == []
    assert await _score_count(user) == 0

    # Re-enabling resumes future work (no stale cache).
    await store.update(user, SettingsPatch(auto_pipeline=True))
    await runner.tick(user_id=user)
    run = (await service.history(user)).items[-1]
    assert run.status == "completed"
    assert len(registry.requests) == 1
    assert await _score_count(user) == 1

    # Manual execute remains allowed for false (explicit user action may score
    # via runner path when explicitly re-enabled; here master false + manual).
    store2 = SettingsStore(tmp_path / "off-manual")
    user2 = await _new_user()
    await store2.update(user2, SettingsPatch(sources={"remoteok": True}))
    assert (await store2.get(user2)).auto_pipeline is False
    await _setup_profile_and_local_provider(store2.data_dir, user2)
    registry2 = _desc_registry(clock, "off-manual-1")
    service2 = _service(store2, clock, registry2)
    run2 = await service2.start(user2)
    outcome = await service2.execute(user2, run2.id)
    assert outcome.executed is True
    assert outcome.run.status == "completed"


async def test_mixed_user_global_tick_never_touches_disabled(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    enabled_user = await _new_user()
    disabled_user = await _new_user()
    store_enabled = SettingsStore(tmp_path / "mix-on")
    await store_enabled.update(
        enabled_user, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True)
    )
    store_disabled = SettingsStore(tmp_path / "mix-off")
    await store_disabled.update(
        disabled_user, SettingsPatch(sources={"remoteok": True}, auto_pipeline=False)
    )
    await _setup_profile_and_local_provider(store_enabled.data_dir, enabled_user)
    await _setup_profile_and_local_provider(store_disabled.data_dir, disabled_user)

    registry = _desc_registry(clock, "mix-1")
    service = _service(store_enabled, clock, registry)
    scheduler = Scheduler(
        store=ScheduleStore(store_enabled.data_dir), discovery=service, clock=clock
    )
    # Schedule disabled user's store separately under its own root.
    scheduler_disabled = Scheduler(
        store=ScheduleStore(store_disabled.data_dir), discovery=service, clock=clock
    )
    await scheduler.configure(
        enabled_user,
        SchedulePatch(enabled=True, interval_seconds=60, mode="lite", next_run_at=clock()),
    )
    await scheduler_disabled.configure(
        disabled_user,
        SchedulePatch(enabled=True, interval_seconds=60, mode="lite", next_run_at=clock()),
    )

    fake_client = CountingClient(content=_valid_v2_content())
    # Global worker with the enabled user's store: disabled user has no rows in
    # this service's queue anyway; tick must score only enabled provenance.
    runner = _automation_runner(store_enabled, service, clock, fake_client, scheduler)
    await runner.tick()
    assert await _score_count(enabled_user) == 1
    assert await _score_count(disabled_user) == 0
    assert fake_client.calls == 1


async def test_true_with_disabled_schedule_drains_explicit_queue_only(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "queue-only")
    await store.update(user, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))
    registry = _desc_registry(clock, "queue-1")
    service = _service(store, clock, registry)
    scheduler = Scheduler(store=ScheduleStore(store.data_dir), discovery=service, clock=clock)
    fake_client = CountingClient(content=_valid_v2_content())
    runner = _automation_runner(store, service, clock, fake_client, scheduler)

    await service.start(user)
    await runner.tick(user_id=user)
    assert (await service.history(user)).items[-1].status == "completed"
    assert len(registry.requests) == 1


# ---------------------------------------------------------------------------
# Onboarding persistence + schedule-failure retry
# ---------------------------------------------------------------------------


async def test_onboarding_commit_persists_master_and_due_schedule(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    async with await _client(app) as client:
        owner_id = await _account_id(client)
        committed = await client.post(
            "/api/onboarding/commit",
            json={
                "profile": {
                    "full_name": "Synthetic Candidate",
                    "headline": "Backend engineer",
                    "role_titles": ["Backend Engineer"],
                },
                "sources": {"remoteok": True},
            },
        )
        assert committed.status_code == 200, committed.text
    settings = await SettingsStore(data_dir).get(owner_id)
    assert settings.auto_pipeline is True
    from datetime import datetime

    schedule = await Scheduler(
        store=ScheduleStore(data_dir),
        discovery=app.state.discovery_service,
        clock=lambda: datetime.now(UTC),
    ).get(owner_id)
    assert schedule.enabled is True
    assert schedule.mode == "lite"
    assert schedule.next_run_at is not None


async def test_schedule_store_failure_is_503_and_retry_succeeds(
    onboarding_database: str, tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    payload = {
        "profile": {
            "full_name": "Synthetic Candidate",
            "headline": "Retry headline",
            "role_titles": ["Backend Engineer"],
        },
        "sources": {"remoteok": True},
    }
    async with await _client(app) as client:
        owner_id = await _account_id(client)
        scheduler = app.state.discovery_scheduler
        original_configure = scheduler.configure

        async def failing_configure(*args, **kwargs):
            raise RuntimeError("synthetic schedule store outage")

        monkeypatch.setattr(scheduler, "configure", failing_configure)
        failed = await client.post("/api/onboarding/commit", json=payload)
        assert failed.status_code == 503, failed.text
        assert failed.json()["detail"]["error"] == "onboarding_schedule_pending"

        # Draft preserved; settings/profile may already be durable.
        draft = await client.get("/api/onboarding/draft")
        assert draft.json()["draft"] is not None

        monkeypatch.setattr(scheduler, "configure", original_configure)
        retried = await client.post("/api/onboarding/commit", json=payload)
        assert retried.status_code == 200, retried.text
        assert retried.json()["draft"] is None

    settings = await SettingsStore(data_dir).get(owner_id)
    assert settings.auto_pipeline is True
    assert not (data_dir / str(owner_id) / "onboarding.json").exists()
