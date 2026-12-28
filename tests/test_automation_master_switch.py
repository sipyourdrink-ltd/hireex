"""Master-switch (auto_pipeline) execution contract + schedule-failure retry.

- false  -> no scheduled enqueue, no worker execution, no auto-Match.
            Manual /execute stays allowed (explicit user action).
- true + disabled schedule -> worker may drain explicit queued runs.
- true + due schedule      -> scheduled enqueue + worker execution.
- Legacy onboarding with sources or explicit Auto -> immediate due.
- Manual onboarding leaves Auto off. Edits can keep the current schedule.
- Forced schedule-store failure -> 503 onboarding_schedule_pending, draft
  preserved, retry after repair succeeds.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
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


@pytest.mark.parametrize("mode", ["manual", "auto"])
async def test_onboarding_search_mode_only_applies_on_finish(
    onboarding_database: str, tmp_path: Path, mode: str
) -> None:
    app = _lite_app(onboarding_database, tmp_path / "users")
    payload = {
        "profile": {"role_titles": ["Engineer"]},
        "sources": {"remoteok": True},
        "provider": "none",
        "search_mode": mode,
    }
    async with await _client(app) as client:
        owner_id = await _account_id(client)
        scheduler = app.state.discovery_scheduler
        saved = await client.post("/api/onboarding/commit", json={**payload, "complete": False})
        assert saved.status_code == 200
        assert saved.json()["settings"]["auto_pipeline"] is False
        assert not scheduler.store.path(owner_id).exists()

        committed = await client.post("/api/onboarding/commit", json=payload)
        assert committed.status_code == 200, committed.text
        assert committed.json()["settings"]["sources"]["remoteok"] is True
        assert committed.json()["settings"]["auto_pipeline"] is (mode == "auto")
        schedule = await scheduler.get(owner_id)
        assert schedule.enabled is (mode == "auto")
        if mode == "manual":
            assert schedule.next_run_at is None
            assert not scheduler.store.path(owner_id).exists()
        else:
            assert schedule.mode == "lite"
            assert schedule.next_run_at <= datetime.now(UTC)


@pytest.mark.parametrize(
    "payload",
    [
        {"sources": {}},
        {"sources": {"remoteok": False}},
        {"sources": {"ashby": True}},
        {"sources": {"remoteok": True}, "skipped_steps": ["sources"]},
    ],
)
async def test_onboarding_auto_requires_an_available_source(
    onboarding_database: str, tmp_path: Path, payload: dict[str, object]
) -> None:
    app = _lite_app(onboarding_database, tmp_path / "users")
    async with await _client(app) as client:
        owner_id = await _account_id(client)
        rejected = await client.post(
            "/api/onboarding/commit", json={**payload, "search_mode": "auto"}
        )
        assert rejected.status_code == 422
        assert rejected.json()["detail"]["errors"][0]["code"] == "auto_requires_source"
        assert (await app.state.settings_store.get(owner_id)).auto_pipeline is False
        assert not app.state.discovery_scheduler.store.path(owner_id).exists()


@pytest.mark.parametrize(
    "payload",
    [
        {"sources": {}},
        {"sources": {"remoteok": False}},
        {"sources": {"ashby": True}},
        {"sources": {"remoteok": True}, "skipped_steps": ["sources"]},
    ],
)
@pytest.mark.parametrize("recover", [False, True])
async def test_onboarding_legacy_ignores_ineffective_or_skipped_sources(
    onboarding_database: str, tmp_path: Path, payload: dict[str, object], recover: bool
) -> None:
    app = _lite_app(onboarding_database, tmp_path / "users")
    async with await _client(app) as client:
        owner_id = await _account_id(client)
        if recover:
            saved = await client.post("/api/onboarding/commit", json={**payload, "complete": False})
            assert saved.status_code == 200
            payload = {}
        committed = await client.post("/api/onboarding/commit", json=payload)
        assert committed.status_code == 200, committed.text
        assert committed.json()["settings"]["auto_pipeline"] is False
        assert committed.json()["settings"]["sources"]["remoteok"] is False
        assert not app.state.discovery_scheduler.store.path(owner_id).exists()


async def test_onboarding_legacy_all_off_preserves_an_existing_schedule(
    onboarding_database: str, tmp_path: Path
) -> None:
    app = _lite_app(onboarding_database, tmp_path / "users")
    async with await _client(app) as client:
        owner_id = await _account_id(client)
        await app.state.settings_store.update(owner_id, SettingsPatch(auto_pipeline=True))
        scheduler = app.state.discovery_scheduler
        before = await scheduler.configure(
            owner_id, SchedulePatch(enabled=True, interval_seconds=3600)
        )
        committed = await client.post(
            "/api/onboarding/commit", json={"sources": {"remoteok": False}}
        )
        assert committed.status_code == 200
        assert committed.json()["settings"]["auto_pipeline"] is True
        assert await scheduler.get(owner_id) == before


@pytest.mark.parametrize("mode", ["manual", "auto"])
async def test_onboarding_edit_after_skip_honors_explicit_search_mode(
    onboarding_database: str, tmp_path: Path, mode: str
) -> None:
    app = _lite_app(onboarding_database, tmp_path / "users")
    async with await _client(app) as client:
        owner_id = await _account_id(client)
        skipped = await client.post("/api/onboarding/skip", json={})
        assert skipped.json()["sample_data"] is True
        scheduler = app.state.discovery_scheduler
        payload = {"profile": {"role_titles": ["Engineer"]}, "search_mode": mode}
        if mode == "auto":
            payload["sources"] = {"remoteok": True}
        else:
            await app.state.settings_store.update(owner_id, SettingsPatch(auto_pipeline=True))
            await scheduler.configure(owner_id, SchedulePatch(enabled=True))
            payload["skipped_steps"] = ["sources"]
        committed = await client.post("/api/onboarding/commit", json=payload)
        assert committed.status_code == 200, committed.text
        settings = committed.json()["settings"]
        assert settings["auto_pipeline"] is (mode == "auto")
        assert settings["sources"]["remoteok"] is (mode == "auto")
        assert (await scheduler.get(owner_id)).enabled is (mode == "auto")
        assert ("sources" in settings["onboarding"]["skipped_steps"]) is (mode == "manual")


async def test_onboarding_resumes_a_completed_source_draft_after_skip_all(
    onboarding_database: str, tmp_path: Path
) -> None:
    app = _lite_app(onboarding_database, tmp_path / "users")
    async with await _client(app) as client:
        owner_id = await _account_id(client)
        skipped = await client.post("/api/onboarding/skip", json={})
        assert skipped.json()["sample_data"] is True
        saved = await client.post(
            "/api/onboarding/commit", json={"complete": False, "sources": {"remoteok": True}}
        )
        assert saved.status_code == 200
        resumed = (await client.get("/api/onboarding/draft")).json()
        assert "sources" in resumed["settings"]["onboarding"]["skipped_steps"]
        assert "sources" in resumed["draft"]["completed_steps"]
        assert "sources" not in resumed["draft"]["skipped_steps"]
        finished = await client.post("/api/onboarding/commit", json={"search_mode": "keep"})
        assert finished.status_code == 200
        settings = finished.json()["settings"]
        assert settings["sources"]["remoteok"] is True
        assert "sources" not in settings["onboarding"]["skipped_steps"]
        assert settings["auto_pipeline"] is False
        assert not app.state.discovery_scheduler.store.path(owner_id).exists()


async def test_skip_after_auto_draft_never_enables_search(
    onboarding_database: str, tmp_path: Path
) -> None:
    app = _lite_app(onboarding_database, tmp_path / "users")
    async with await _client(app) as client:
        owner_id = await _account_id(client)
        saved = await client.post(
            "/api/onboarding/commit",
            json={"complete": False, "sources": {"remoteok": True}, "search_mode": "auto"},
        )
        assert saved.status_code == 200
        skipped = await client.post("/api/onboarding/skip", json={})
        assert skipped.status_code == 200
        assert skipped.json()["settings"]["auto_pipeline"] is False
        assert not app.state.discovery_scheduler.store.path(owner_id).exists()


@pytest.mark.parametrize("enabled", [False, True])
async def test_onboarding_edit_keeps_existing_search_settings(
    onboarding_database: str, tmp_path: Path, enabled: bool
) -> None:
    app = _lite_app(onboarding_database, tmp_path / "users")
    async with await _client(app) as client:
        owner_id = await _account_id(client)
        payload = {"profile": {"role_titles": ["Engineer"]}, "sources": {"remoteok": True}}
        first = await client.post("/api/onboarding/commit", json=payload)
        assert first.status_code == 200
        scheduler = app.state.discovery_scheduler
        schedule = await scheduler.configure(
            owner_id,
            SchedulePatch(
                enabled=enabled,
                interval_seconds=3600,
                next_run_at=datetime.now(UTC) + timedelta(hours=1),
            ),
        )
        await app.state.settings_store.update(owner_id, SettingsPatch(auto_pipeline=enabled))
        edit = await client.post(
            "/api/onboarding/commit",
            json={**payload, "profile": {"role_titles": ["Developer"]}, "search_mode": "keep"},
        )
        assert edit.status_code == 200
        assert edit.json()["settings"]["auto_pipeline"] is enabled
        assert await scheduler.get(owner_id) == schedule

        changed = await client.post(
            "/api/onboarding/commit",
            json={**payload, "search_mode": "manual" if enabled else "auto"},
        )
        assert changed.status_code == 200
        assert changed.json()["settings"]["auto_pipeline"] is not enabled
        assert (await scheduler.get(owner_id)).enabled is not enabled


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
    schedule = await Scheduler(
        store=ScheduleStore(data_dir),
        discovery=app.state.discovery_service,
        clock=lambda: datetime.now(UTC),
    ).get(owner_id)
    assert schedule.enabled is True
    assert schedule.mode == "lite"
    assert schedule.next_run_at is not None


@pytest.mark.parametrize("written", [False, True])
async def test_onboarding_auto_retries_a_paused_future_slot_once(
    onboarding_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, written: bool
) -> None:
    app = _lite_app(onboarding_database, tmp_path / "users")
    payload = {
        "profile": {"role_titles": ["Engineer"]},
        "sources": {"remoteok": True},
        "search_mode": "auto",
    }
    async with await _client(app) as client:
        owner_id = await _account_id(client)
        scheduler = app.state.discovery_scheduler
        before = await scheduler.configure(
            owner_id,
            SchedulePatch(
                enabled=True, interval_seconds=3600, mode="standard",
                next_run_at=datetime.now(UTC) + timedelta(days=1),
            ),
        )
        original = scheduler.configure

        async def fail_configure(*args, **kwargs):
            if written:
                await original(*args, **kwargs)
            raise RuntimeError("synthetic schedule store failure")

        monkeypatch.setattr(scheduler, "configure", fail_configure)
        failed = await client.post("/api/onboarding/commit", json=payload)
        assert failed.status_code == 503
        assert failed.json()["detail"]["error"] == "onboarding_schedule_pending"
        assert failed.json()["detail"]["profile_version"] == 1
        assert not (await app.state.settings_store.get(owner_id)).auto_pipeline
        after_failure = await scheduler.get(owner_id)
        if not written:
            assert after_failure == before

        monkeypatch.setattr(scheduler, "configure", original)
        retry = {**payload, "expected_profile_version": 1}
        retried = await client.post("/api/onboarding/commit", json=retry)
        assert retried.status_code == 200
        assert retried.json()["profile_version"] == 1
        assert retried.json()["settings"]["auto_pipeline"] is True
        due = await scheduler.get(owner_id)
        assert due.enabled and due.mode == "lite"
        assert due.interval_seconds == before.interval_seconds
        assert due.next_run_at <= datetime.now(UTC)
        if written:
            assert due == after_failure

        start = AsyncMock(return_value=SimpleNamespace(id=uuid4()))
        monkeypatch.setattr(scheduler.discovery, "start", start)
        now = datetime.now(UTC)
        assert len(await scheduler.tick(now=now)) == 1
        advanced = await scheduler.get(owner_id)
        assert advanced.next_run_at == now + timedelta(seconds=3600)
        replay = await client.post("/api/onboarding/commit", json=retry)
        assert replay.status_code == 200
        assert replay.json()["profile_version"] == 1
        assert await scheduler.get(owner_id) == advanced
        assert await scheduler.tick(now=now) == []
        start.assert_awaited_once_with(owner_id, mode="lite", now=now)


@pytest.mark.parametrize("choice", [{}, {"search_mode": "auto"}])
async def test_schedule_store_failure_is_503_and_retry_succeeds(
    onboarding_database: str, tmp_path: Path, monkeypatch, choice: dict[str, str]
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
        **choice,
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
        assert failed.json()["detail"]["profile_version"] == 1

        # Draft preserved; settings/profile may already be durable.
        draft = await client.get("/api/onboarding/draft")
        assert draft.json()["draft"] is not None

        monkeypatch.setattr(scheduler, "configure", original_configure)
        retry = {**payload, "expected_profile_version": 1} if choice else payload
        retried = await client.post("/api/onboarding/commit", json=retry)
        assert retried.status_code == 200, retried.text
        assert retried.json()["draft"] is None
        assert retried.json()["profile_version"] == 1
        schedule = await scheduler.get(owner_id)
        assert schedule.enabled is True
        assert schedule.next_run_at is not None
        if choice:
            repeated = await client.post("/api/onboarding/commit", json=retry)
            assert repeated.status_code == 200
            assert repeated.json()["profile_version"] == 1
            assert await scheduler.get(owner_id) == schedule

    settings = await SettingsStore(data_dir).get(owner_id)
    assert settings.auto_pipeline is True
    assert not (data_dir / str(owner_id) / "onboarding.json").exists()
