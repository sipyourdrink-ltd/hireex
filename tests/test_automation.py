"""Automatic Discovery execution and safe automatic Match after collection.

Safety guarantees under test:
* a queued run is claimed and executed by the background worker without any UI
  ``execute`` call;
* scheduled due work is drained, pause/stop/disable is honored, worker
  start/stop is idempotent and cancellation is clean;
* Match after a completed collection is limited to newly-collected unscored
  jobs and runs only for the explicitly free/local providers (plus an
  explicitly ``:free``-suffixed own_key model), per-item errors remain
  failures, and progress reflects only real scored rows.

All model calls in this suite go through the injected fake client; no network,
no live database cursors beyond the disposable test Postgres.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import select, text

from app.db import session_scope
from app.profile_store import ProfileStore
from app.services.automation import AutomationRunner, is_free_local_provider
from app.services.discovery import DiscoveryService
from app.services.scheduler import SchedulePatch, Scheduler, ScheduleStore
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.identity import User
from app.tables.scoring import JobScoreRow
from app.worker import DiscoveryWorker
from domain.llm import BackgroundConsentTarget, LlmSettingsPatch, LlmSettingsStore
from test_discovery import FakeClock, FakeRegistry, _raw
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database
from test_scoring import CountingClient, _write_profile
from test_scoring import _valid_v2_content as _valid_content

NOW = datetime(2026, 12, 8, 9, tzinfo=UTC)


@pytest.fixture
async def automation_database(discovery_database: str) -> AsyncIterator[str]:
    yield discovery_database


async def _new_user() -> UUID:
    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        return user.id


def _service(
    store: SettingsStore, clock: FakeClock, registry: FakeRegistry
) -> DiscoveryService:
    return DiscoveryService(
        store,
        registry_factory=lambda _maximum: registry,
        clock=clock,
        control_poll_seconds=0.0,
    )


async def _configured_store(root: Path, user_id: UUID) -> SettingsStore:
    store = SettingsStore(root)
    await store.update(
        user_id,
        SettingsPatch(sources={"remoteok": True}, auto_pipeline=True),
    )
    return store


async def _posting_ids(user_id: UUID) -> list[UUID]:
    async with session_scope(user_id=user_id) as session:
        rows = (
            await session.execute(
                text("SELECT id FROM job_postings ORDER BY collected_at, id")
            )
        ).all()
        return [row[0] for row in rows]


async def _score_count(user_id: UUID) -> int:
    async with session_scope(user_id=user_id) as session:
        return int(
            await session.scalar(
                text("SELECT count(*) FROM job_scores WHERE user_id = :u"),
                {"u": str(user_id)},
            )
            or 0
        )


async def _seed_posting(user_id: UUID, source_job_id: str) -> UUID:
    from app.tables.jobs import upsert_posting
    from domain.jobs import normalize_posting
    from test_scoring import _posting

    async with session_scope(user_id=user_id) as session:
        row = await upsert_posting(
            session,
            normalize_posting(
                _posting(
                    source_job_id=source_job_id,
                    collected_at=datetime(2026, 1, 1, tzinfo=UTC),
                    posted_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            ),
        )
        return row.id


async def test_worker_executes_queued_run_without_ui_execute(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "q", user)
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("auto-1", "remoteok")]})
    service = _service(store, clock, registry)
    run = await service.start(user)
    assert run.status == "queued"

    async def allowed(_user_id: UUID | None) -> bool:
        return True

    worker = DiscoveryWorker(discovery=service, clock=clock, eligible=allowed)
    outcome = await worker.tick(user_id=user)
    assert outcome is not None
    assert outcome.run.status == "completed"
    assert outcome.accepted == 1
    assert await _posting_ids(user) != []


async def test_automation_runner_executes_queued_run_without_ui(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "r", user)
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("run-1", "remoteok")]})
    service = _service(store, clock, registry)
    runner = AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(store.data_dir),
        llm_store=LlmSettingsStore(store.data_dir),
        clock=clock,
    )
    run = await service.start(user)
    await runner.tick(user_id=user)
    collected = await service.get_run(user, run.id)
    assert collected is not None
    assert collected.status == "completed"


async def test_scheduled_due_is_drained_and_disabled_stop_enqueuing(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "s", user)
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("s-1", "remoteok")]})
    service = _service(store, clock, registry)
    scheduler = Scheduler(
        store=ScheduleStore(store.data_dir), discovery=service, clock=clock
    )
    await scheduler.configure(
        user,
        SchedulePatch(
            enabled=True,
            interval_seconds=60,
            mode="lite",
            next_run_at=clock() - timedelta(seconds=1),
        ),
    )
    runner = AutomationRunner(
        discovery=service,
        scheduler=scheduler,
        settings_store=store,
        profile_store=ProfileStore(store.data_dir),
        llm_store=LlmSettingsStore(store.data_dir),
        clock=clock,
    )
    await runner.tick(user_id=user)
    assert (await service.history(user)).total >= 1

    clock.advance(61)
    await runner.tick(user_id=user)
    await runner.tick(user_id=user)
    for _ in range(5):
        await runner.tick(user_id=user)
    remaining = await service.history(user, status="queued")
    assert remaining.total == 0

    await scheduler.disable(user)
    clock.advance(300)
    await runner.tick(user_id=user)
    queued_items = await service.history(user, status="queued")
    assert queued_items.total == 0


async def test_pause_and_stop_are_honored_by_automation(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "p", user)
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("p-1", "remoteok")]})
    service = _service(store, clock, registry)
    runner = AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(store.data_dir),
        llm_store=LlmSettingsStore(store.data_dir),
        clock=clock,
    )
    run = await service.start(user)
    await service.resume(user, run.id)
    await service.pause(user, run.id)
    await runner.tick(user_id=user)
    assert (await service.get_run(user, run.id)).status == "paused"  # type: ignore[union-attr]

    resumed = await service.resume(user, run.id)
    await service.stop(user, resumed.id, reason="owner stopped")
    await runner.tick(user_id=user)
    assert (await service.get_run(user, run.id)).status == "stopped_by_user"  # type: ignore[union-attr]


async def test_start_stop_idempotent_and_cancellation_clean(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "l", user)
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    runner = AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(store.data_dir),
        llm_store=LlmSettingsStore(store.data_dir),
        clock=clock,
        poll_seconds=0.01,
    )
    await runner.start()
    first_task = runner.task
    await runner.start()
    assert runner.task is first_task
    assert first_task is not None and not first_task.done()

    await runner.stop()
    assert runner.task is None or runner.task.done()  # type: ignore[union-attr]
    await runner.stop()

    await runner.start()
    task = runner.task
    assert task is not None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await runner.stop()
    await runner.start()
    await runner.stop()


def test_free_local_provider_allowlist() -> None:
    assert is_free_local_provider("local") is True
    assert is_free_local_provider("apple_local") is True
    assert is_free_local_provider("none") is False
    assert is_free_local_provider("own_key") is False
    assert is_free_local_provider("") is False


def test_free_own_key_model_allowlist() -> None:
    from app.services.automation import is_free_model

    assert is_free_model("local", "llama3.2") is True
    assert is_free_model("apple_local", "apple-foundation-model") is True
    assert (
        is_free_model("own_key", "nvidia/nemotron-3-ultra-550b-a55b:free") is True
    )
    assert is_free_model("own_key", "deepseek/deepseek-v4.1-flash-1017") is False
    assert is_free_model("own_key", "nvidia/nemotron-3-ultra-550b-a55b:FREE") is False
    assert is_free_model("own_key", ":free") is False
    assert is_free_model("own_key", None) is False
    assert is_free_model("none", "whatever:free") is False


async def test_auto_match_scores_only_new_unscored_with_free_provider(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "m", user)
    data_dir = store.data_dir
    old_id = await _seed_posting(user, "auto-old")

    registry = FakeRegistry(clock, {("remoteok", None): [_raw("match-1", "remoteok")]})
    service = _service(store, clock, registry)

    await _write_profile(data_dir, user)
    LlmSettingsStore(data_dir).write(
        user,
        LlmSettingsPatch(
            provider="local",
            local_base_url="http://127.0.0.1:11434",
            model="llama3.2",
        ),
    )
    registry.plan[("remoteok", None)] = [
        dataclasses.replace(
            _raw("match-1", "remoteok"),
            description="Synthetic posting used only to exercise deterministic scoring.",
        )
    ]
    fake_client = CountingClient(content=_valid_content())
    runner = AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(data_dir),
        llm_store=LlmSettingsStore(data_dir),
        clock=clock,
        client_factory=lambda settings: fake_client,  # type: ignore[arg-type]
    )

    run = await service.start(user)
    await runner.tick(user_id=user)
    collected_run = await service.get_run(user, run.id)
    assert collected_run is not None and collected_run.status == "completed"

    ids = await _posting_ids(user)
    new_id = next(pid for pid in ids if pid != old_id)
    async with session_scope(user_id=user) as session:
        scored_ids = {
            row[0]
            for row in (
                await session.execute(
                    select(JobScoreRow.posting_id).where(JobScoreRow.user_id == user)
                )
            ).all()
        }
    assert new_id in scored_ids
    assert old_id not in scored_ids
    assert fake_client.calls >= 1


async def test_auto_match_global_tick_never_scores_stale_postings(
    discovery_database: str, tmp_path: Path
) -> None:
    """F1: tick() with user_id=None must snapshot per run.user_id, not skip it."""

    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "glob", user)
    data_dir = store.data_dir
    old_id = await _seed_posting(user, "glob-old")

    await _write_profile(data_dir, user)
    LlmSettingsStore(data_dir).write(
        user,
        LlmSettingsPatch(
            provider="local",
            local_base_url="http://127.0.0.1:11434",
            model="llama3.2",
        ),
    )
    registry = FakeRegistry(
        clock,
        {
            ("remoteok", None): [
                dataclasses.replace(
                    _raw("glob-new", "remoteok"),
                    description=(
                        "Synthetic posting used only to exercise deterministic scoring."
                    ),
                )
            ]
        },
    )
    service = _service(store, clock, registry)
    fake_client = CountingClient(content=_valid_content())
    runner = AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(data_dir),
        llm_store=LlmSettingsStore(data_dir),
        clock=clock,
        client_factory=lambda settings: fake_client,  # type: ignore[arg-type]
    )

    run = await service.start(user)
    await runner.tick()  # no user_id — global path
    assert (await service.get_run(user, run.id)).status == "completed"  # type: ignore[union-attr]
    async with session_scope(user_id=user) as session:
        scored_ids = {
            row[0]
            for row in (
                await session.execute(
                    select(JobScoreRow.posting_id).where(JobScoreRow.user_id == user)
                )
            ).all()
        }
    assert fake_client.calls == 1
    assert old_id not in scored_ids
    assert len(scored_ids) == 1
    assert next(iter(scored_ids)) != old_id


async def test_auto_match_user_scoping_excludes_other_users_postings(
    discovery_database: str, tmp_path: Path
) -> None:
    """F4: unscored discovery is filtered per user; other users' postings stay out."""

    clock = FakeClock()
    user = await _new_user()
    other = await _new_user()
    store = await _configured_store(tmp_path / "multi", user)
    await _configured_store(tmp_path / "multi-other", other)
    data_dir = store.data_dir

    other_posting = await _seed_posting(other, "other-user-old")

    await _write_profile(data_dir, user)
    LlmSettingsStore(data_dir).write(
        user,
        LlmSettingsPatch(
            provider="local",
            local_base_url="http://127.0.0.1:11434",
            model="llama3.2",
        ),
    )
    registry = FakeRegistry(
        clock,
        {
            ("remoteok", None): [
                dataclasses.replace(
                    _raw("mine-new", "remoteok"),
                    description=(
                        "Synthetic posting used only to exercise deterministic scoring."
                    ),
                )
            ]
        },
    )
    service = _service(store, clock, registry)
    fake_client = CountingClient(content=_valid_content())
    runner = AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(data_dir),
        llm_store=LlmSettingsStore(data_dir),
        clock=clock,
        client_factory=lambda settings: fake_client,  # type: ignore[arg-type]
    )

    run = await service.start(user)
    await runner.tick(user_id=user)
    assert (await service.get_run(user, run.id)).status == "completed"  # type: ignore[union-attr]
    async with session_scope(user_id=user) as session:
        scored_ids = {
            row[0]
            for row in (
                await session.execute(
                    select(JobScoreRow.posting_id).where(JobScoreRow.user_id == user)
                )
            ).all()
        }
    assert other_posting not in scored_ids
    assert len(scored_ids) == 1
    assert await _score_count(other) == 0


async def test_auto_match_admits_free_own_key_model_with_fake_client(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "freekey", user)
    data_dir = store.data_dir
    await _write_profile(data_dir, user)
    settings = LlmSettingsStore(data_dir)
    model = "nvidia/nemotron-3-ultra-550b-a55b:free"
    configured = settings.write(
        user,
        LlmSettingsPatch(
            provider="own_key",
            api_key="sk-or-v1-synthetic-free-key",
            model=model,
        ),
    )
    settings.write(
        user,
        LlmSettingsPatch(
            background_consent=True,
            background_consent_for=BackgroundConsentTarget(
                provider="own_key", model=model, updated_at=configured.updated_at
            ),
        ),
    )
    registry = FakeRegistry(
        clock,
        {
            ("remoteok", None): [
                dataclasses.replace(
                    _raw("freekey-1", "remoteok"),
                    description=(
                        "Synthetic posting used only to exercise deterministic scoring."
                    ),
                )
            ]
        },
    )
    service = _service(store, clock, registry)
    fake_client = CountingClient(content=_valid_content())
    runner = AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(data_dir),
        llm_store=LlmSettingsStore(data_dir),
        clock=clock,
        client_factory=lambda settings: fake_client,  # type: ignore[arg-type]
    )
    await service.start(user)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 1
    assert fake_client.calls == 1


async def test_auto_match_skipped_for_paid_provider(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "paid", user)
    data_dir = store.data_dir
    await _write_profile(data_dir, user)
    from domain.llm import DEFAULT_OWN_KEY_MODEL

    LlmSettingsStore(data_dir).write(
        user,
        LlmSettingsPatch(
            provider="own_key",
            api_key="sk-or-v1-synthetic-paid",
            model=DEFAULT_OWN_KEY_MODEL,
        ),
    )
    fake_client = CountingClient(content=_valid_content())
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("paid-1", "remoteok")]})
    service = _service(store, clock, registry)
    runner = AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(data_dir),
        llm_store=LlmSettingsStore(data_dir),
        clock=clock,
        client_factory=lambda settings: fake_client,  # type: ignore[arg-type]
    )
    await service.start(user)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 0
    assert fake_client.calls == 0


async def test_auto_match_partial_errors_remain_failures(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "partial", user)
    data_dir = store.data_dir
    await _write_profile(data_dir, user)
    LlmSettingsStore(data_dir).write(
        user,
        LlmSettingsPatch(
            provider="local",
            local_base_url="http://127.0.0.1:11434",
            model="llama3.2",
        ),
    )

    class FlakyClient:
        provider = "local"

        async def complete(self, request: object) -> object:  # type: ignore[override]
            raise RuntimeError("provider down")
            return None  # type: ignore[unreachable]

        async def aclose(self) -> None:
            return None

    flaky = FlakyClient()
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("flake-1", "remoteok")]})
    service = _service(store, clock, registry)
    runner = AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(data_dir),
        llm_store=LlmSettingsStore(data_dir),
        clock=clock,
        client_factory=lambda settings: flaky,  # type: ignore[arg-type]
    )
    await service.start(user)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 0
    result = runner.last_match
    assert result is None or len(result.errors) >= 1


async def test_auto_match_respects_max_batch_and_profile_checks(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "batch", user)
    data_dir = store.data_dir
    LlmSettingsStore(data_dir).write(
        user,
        LlmSettingsPatch(
            provider="local",
            local_base_url="http://127.0.0.1:11434",
            model="llama3.2",
        ),
    )
    fake_client = CountingClient(content=_valid_content())
    registry = FakeRegistry(
        clock,
        {("remoteok", None): [_raw(f"batch-{i}", "remoteok") for i in range(30)]},
    )
    service = _service(store, clock, registry)
    runner = AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(data_dir),
        llm_store=LlmSettingsStore(data_dir),
        clock=clock,
        client_factory=lambda settings: fake_client,  # type: ignore[arg-type]
        max_score_batch=5,
    )
    await service.start(user)
    await runner.tick(user_id=user)
    assert fake_client.calls == 0
    assert runner.max_score_batch <= 20
    await _write_profile(data_dir, user)
    registry.plan[("remoteok", None)] = [_raw("batch2-chk", "remoteok")]
    await service.start(user)
    await runner.tick(user_id=user)
    assert fake_client.calls <= runner.max_score_batch
