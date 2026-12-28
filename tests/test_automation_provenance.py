"""Provenance regression: auto-match scores only IDs a run actually ingested."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from app.db import session_scope
from app.profile_store import ProfileStore
from app.services.automation import AutomationRunner
from app.services.discovery import DiscoveryService
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.jobs import UserJobStateRow
from app.tables.scoring import JobScoreRow
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from test_automation import _new_user, _score_count, _seed_posting, _service
from test_discovery import FakeClock, FakeRegistry, _raw
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database
from test_scoring import POSTING_LINE, CountingClient, _valid_v2_content, _write_profile


def _desc(text: str) -> str:
    return text


def _run_runner(
    store: SettingsStore,
    service: DiscoveryService,
    clock: FakeClock,
    fake_client: CountingClient,
) -> AutomationRunner:
    return AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(store.data_dir),
        llm_store=LlmSettingsStore(store.data_dir),
        clock=clock,
        client_factory=lambda settings: fake_client,  # type: ignore[arg-type]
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


def _registry_with(clock: FakeClock, *names: str) -> FakeRegistry:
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


async def _scored_posting_ids(user: UUID) -> set[UUID]:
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
# Provenance: backlog stays untouched, only this run's IDs are scored.
# ---------------------------------------------------------------------------


async def test_provenance_scores_only_this_runs_postings(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "prov")
    await store.update(user, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))
    data_dir = store.data_dir
    backlog_id = await _seed_posting(user, "prov-backlog")

    await _setup_profile_and_local_provider(data_dir, user)
    registry = _registry_with(clock, "prov-new")
    service = _service(store, clock, registry)
    fake_client = CountingClient(content=_valid_v2_content())
    runner = _run_runner(store, service, clock, fake_client)

    run = await service.start(user)
    await runner.tick(user_id=user)
    assert (await service.get_run(user, run.id)).status == "completed"  # type: ignore[union-attr]

    scored = await _scored_posting_ids(user)
    assert len(scored) == 1
    new_id = next(iter(scored))
    assert new_id != backlog_id
    assert backlog_id not in scored


async def test_run_filters_closed_and_skipped_before_batch_limit(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    other = await _new_user()
    store = SettingsStore(tmp_path / "expiry")
    await store.update(user, SettingsPatch(sources={"jobicy": True}, auto_pipeline=True))
    await _setup_profile_and_local_provider(store.data_dir, user)
    jobs = [
        dataclasses.replace(_raw("expired", "jobicy"), closes_at=datetime(2026, 1, 1, tzinfo=UTC)),
        _raw("skipped", "jobicy"),
        dataclasses.replace(
            _raw("live", "jobicy"), description=POSTING_LINE,
            closes_at=datetime(2099, 1, 1, tzinfo=UTC),
        ),
    ]
    service = _service(store, clock, FakeRegistry(clock, {("jobicy", None): jobs}))
    run = await service.start(user)
    outcome = await service.execute(user, run.id)
    assert outcome.executed and outcome.run.status == "completed"
    closed, skipped, live = outcome.posting_ids
    async with session_scope(user_id=user) as session:
        session.add(UserJobStateRow(user_id=user, posting_id=skipped, action="skipped"))
    async with session_scope(user_id=other) as session:
        session.add(UserJobStateRow(user_id=other, posting_id=live, action="skipped"))

    fake = CountingClient(content=_valid_v2_content())
    runner = _run_runner(store, service, clock, fake)
    runner.max_score_batch = 1
    assert await runner._unscored_among((closed, skipped), user) == []
    await runner._auto_match(outcome)
    assert fake.calls == 1
    assert await _scored_posting_ids(user) == {live}
    assert await _scored_posting_ids(other) == set()


async def test_second_run_scores_only_its_own_new_posting(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "prov2")
    await store.update(user, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))
    data_dir = store.data_dir
    backlog_id = await _seed_posting(user, "prov2-backlog")

    await _setup_profile_and_local_provider(data_dir, user)
    fake_client = CountingClient(content=_valid_v2_content())

    registry1 = _registry_with(clock, "prov2-first")
    service1 = _service(store, clock, registry1)
    runner1 = _run_runner(store, service1, clock, fake_client)
    run1 = await service1.start(user)
    await runner1.tick(user_id=user)
    assert (await service1.get_run(user, run1.id)).status == "completed"  # type: ignore[union-attr]
    scored_after_first = await _scored_posting_ids(user)
    assert len(scored_after_first) == 1
    assert backlog_id not in scored_after_first

    # Second run collects a distinct posting: only that one is scored;
    # the backlog from before run1 AND the first run's batch stay untouched
    # except their own provenance.
    registry2 = _registry_with(clock, "prov2-second")
    service2 = _service(store, clock, registry2)
    runner2 = _run_runner(store, service2, clock, fake_client)
    run2 = await service2.start(user)
    await runner2.tick(user_id=user)
    assert (await service2.get_run(user, run2.id)).status == "completed"  # type: ignore[union-attr]
    scored_after_second = await _scored_posting_ids(user)
    assert len(scored_after_second) == 2
    assert backlog_id not in scored_after_second
    assert scored_after_first < scored_after_second  # first batch retained, not re-scored


async def test_recollected_canonical_posting_scored_for_new_user_only(
    discovery_database: str, tmp_path: Path
) -> None:
    """Same canonical posting re-collected by a second user gets its own score."""

    clock = FakeClock()
    user_a = await _new_user()
    user_b = await _new_user()
    store_a = SettingsStore(tmp_path / "prov-a")
    await store_a.update(user_a, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))
    store_b = SettingsStore(tmp_path / "prov-b")
    await store_b.update(user_b, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))

    await _setup_profile_and_local_provider(store_a.data_dir, user_a)
    await _setup_profile_and_local_provider(store_b.data_dir, user_b)

    shared_name = "shared-1"
    registry_a = _registry_with(clock, shared_name)
    service_a = _service(store_a, clock, registry_a)
    fake_a = CountingClient(content=_valid_v2_content())
    runner_a = _run_runner(store_a, service_a, clock, fake_a)
    run_a = await service_a.start(user_a)
    await runner_a.tick(user_id=user_a)
    assert (await service_a.get_run(user_a, run_a.id)).status == "completed"  # type: ignore[union-attr]
    assert await _score_count(user_a) == 1

    registry_b = _registry_with(clock, shared_name)
    service_b = _service(store_b, clock, registry_b)
    fake_b = CountingClient(content=_valid_v2_content())
    runner_b = _run_runner(store_b, service_b, clock, fake_b)
    run_b = await service_b.start(user_b)
    await runner_b.tick(user_id=user_b)
    assert (await service_b.get_run(user_b, run_b.id)).status == "completed"  # type: ignore[union-attr]
    assert await _score_count(user_b) == 1
    # Scores are per-user; neither run leaked the other's IDs into this user.
    scored_a = await _scored_posting_ids(user_a)
    scored_b = await _scored_posting_ids(user_b)
    assert len(scored_a) == 1 and len(scored_b) == 1
    # Same canonical posting -> same posting_id may be scored for both, but
    # each is tracked per-user (no duplicate within a user).
    assert fake_a.calls == 1 and fake_b.calls == 1


async def test_executed_false_never_auto_matches(
    discovery_database: str, tmp_path: Path
) -> None:
    """Activation-loss / terminal no-ops carry executed=false (no Match)."""

    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "prov3")
    await store.update(user, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))
    registry = _registry_with(clock, "prov3-1")
    service = _service(store, clock, registry)
    run = await service.start(user)
    # First execution completes.
    outcome_first = await service.execute(user, run.id)
    assert outcome_first.run.status == "completed"
    assert outcome_first.executed is True
    assert len(outcome_first.posting_ids) == 1
    # Second execute on a terminal run must be a no-op, executed=false.
    outcome_second = await service.execute(user, run.id)
    assert outcome_second.run.status == "completed"
    assert outcome_second.executed is False
    assert outcome_second.posting_ids == ()
    # And the second execute must not have fetched again.
    assert len(registry.requests) == 1


async def test_two_service_instances_no_double_fetch_one_match(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "prov4")
    await store.update(user, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))
    data_dir = store.data_dir
    await _setup_profile_and_local_provider(data_dir, user)

    registry_winner = _registry_with(clock, "prov4-1")
    registry_loser = _registry_with(clock, "prov4-1")
    service_winner = _service(store, clock, registry_winner)
    service_loser = _service(store, clock, registry_loser)
    fake_client = CountingClient(content=_valid_v2_content())
    runner = AutomationRunner(
        discovery=service_winner,
        settings_store=store,
        profile_store=ProfileStore(data_dir),
        llm_store=LlmSettingsStore(data_dir),
        clock=clock,
        client_factory=lambda settings: fake_client,  # type: ignore[arg-type]
    )

    # Winner claims and executes through the runner (auto-match happens once).
    run = await service_winner.start(user)
    await runner.tick(user_id=user)
    assert (await service_winner.get_run(user, run.id)).status == "completed"  # type: ignore[union-attr]
    assert await _score_count(user) == 1
    assert fake_client.calls == 1

    # Loser executing the already-active/terminal run directly must not
    # double-fetch and must report executed=false.
    loser_outcome = await service_loser.execute(user, run.id)
    assert loser_outcome.executed is False
    assert loser_outcome.posting_ids == ()
    assert len(registry_loser.requests) == 0  # never fetched
    assert await _score_count(user) == 1  # still only one score
