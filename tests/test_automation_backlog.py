"""Backlog sweep regressions: independent scoring without a new discovery."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select

from app.db import session_scope
from app.profile_store import ProfileStore
from app.services.automation import AutomationRunner
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.scoring import JobScoreRow
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from test_automation import _new_user, _score_count, _seed_posting, _service
from test_discovery import FakeClock, FakeRegistry
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database
from test_scoring import CountingClient, _write_profile
from test_scoring import _valid_v2_content as _valid_content


async def _seed(user, source_job_id: str) -> None:
    from app.tables.jobs import UserJobStateRow

    pid = await _seed_posting(user, source_job_id)
    async with session_scope(user_id=user) as session:
        session.add(UserJobStateRow(user_id=user, posting_id=pid))


async def _setup(user, store, *, score_limit: int = 20) -> None:
    await store.update(
        user,
        SettingsPatch(
            sources={"remoteok": True}, auto_pipeline=True, score_limit=score_limit
        ),
    )
    await _write_profile(store.data_dir, user)
    LlmSettingsStore(store.data_dir).write(
        user,
        LlmSettingsPatch(
            provider="local",
            local_base_url="http://127.0.0.1:11434",
            model="llama3.2",
        ),
    )


def _runner(store, service, clock, fake) -> AutomationRunner:
    return AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(store.data_dir),
        llm_store=LlmSettingsStore(store.data_dir),
        clock=clock,
        client_factory=lambda settings: fake,  # type: ignore[arg-type]
    )


async def test_backlog_scored_without_discovery(
    discovery_database: str, tmp_path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "b1")
    await _setup(user, store)
    pid = await _seed_posting(user, "backlog-no-discovery")
    from app.tables.jobs import UserJobStateRow

    async with session_scope(user_id=user) as session:
        session.add(UserJobStateRow(user_id=user, posting_id=pid))
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    fake = CountingClient(content=_valid_content())
    runner = _runner(store, service, clock, fake)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 1
    assert runner.last_match is not None
    assert len(runner.last_match.results) == 1


async def test_backlog_scores_old_postings_after_success(
    discovery_database: str, tmp_path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "b2")
    await _setup(user, store)
    pid1 = await _seed_posting(user, "backlog-old-1")
    pid2 = await _seed_posting(user, "backlog-old-2")
    from app.tables.jobs import UserJobStateRow as _S

    async with session_scope(user_id=user) as session:
        session.add(_S(user_id=user, posting_id=pid1))
        session.add(_S(user_id=user, posting_id=pid2))
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    fake = CountingClient(content=_valid_content())
    runner = _runner(store, service, clock, fake)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 2
    async with session_scope(user_id=user) as session:
        ids = {
            r[0]
            for r in (
                await session.execute(
                    select(JobScoreRow.posting_id).where(JobScoreRow.user_id == user)
                )
            ).all()
        }
    assert ids == {pid1, pid2}


async def test_removed_board_does_not_consume_the_only_scoring_slot(
    discovery_database: str, tmp_path, monkeypatch
) -> None:
    from app.tables.jobs import UserJobStateRow, upsert_posting
    from domain.jobs import normalize_posting
    from test_scoring import _posting

    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "removed")
    await _setup(user, store, score_limit=1)
    visible = await _seed_posting(user, "backlog-visible")
    newer = _posting(source_job_id="backlog-removed")
    newer["url"] = "https://job-boards.greenhouse.io/acme/jobs/123"
    async with session_scope(user_id=user) as session:
        hidden = await upsert_posting(session, normalize_posting(newer))
        session.add(UserJobStateRow(user_id=user, posting_id=visible))
        session.add(UserJobStateRow(user_id=user, posting_id=hidden.id))

    runner = _runner(
        store,
        _service(store, clock, FakeRegistry(clock)),
        clock,
        CountingClient(content=_valid_content()),
    )
    monkeypatch.setenv("HIREEX_REMOVED_BOARDS", "greenhouse:acme")
    assert await runner._unscored_backlog(user, limit=1) == [visible]
    await runner.tick(user_id=user)
    assert await _score_count(user) == 1
    assert await runner._unscored_backlog(user, limit=1) == []


async def test_closed_and_skipped_backlog_do_not_consume_the_only_scoring_slot(
    discovery_database: str, tmp_path
) -> None:
    from app.tables.jobs import PostingClosureRow, UserJobStateRow
    from test_scoring import _seed_posting as _newer_posting

    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "closed")
    await _setup(user, store, score_limit=1)
    live = await _seed_posting(user, "backlog-live")
    # Both newer postings would outrank the live one before eligibility filtering.
    closed = await _newer_posting(source_job_id="backlog-closed")
    skipped = await _newer_posting(source_job_id="backlog-skipped")
    async with session_scope(user_id=user) as session:
        session.add_all([
            UserJobStateRow(user_id=user, posting_id=live),
            UserJobStateRow(user_id=user, posting_id=closed),
            UserJobStateRow(user_id=user, posting_id=skipped, action="skipped"),
            PostingClosureRow(posting_id=closed, closes_at=datetime(2026, 1, 1, tzinfo=UTC)),
        ])

    fake = CountingClient(content=_valid_content())
    runner = _runner(store, _service(store, clock, FakeRegistry(clock)), clock, fake)
    assert await runner._unscored_backlog(user, limit=1) == [live]
    await runner.tick(user_id=user)
    assert fake.calls == 1
    assert await runner._unscored_backlog(user, limit=1) == []
    async with session_scope(user_id=user) as session:
        scores = await session.scalars(
            select(JobScoreRow.posting_id).where(JobScoreRow.user_id == user)
        )
        assert list(scores) == [live]
        state = await session.get(UserJobStateRow, (user, skipped))
        assert state is not None and state.action == "skipped"


async def test_score_limit_zero_scores_all_eligible(
    discovery_database: str, tmp_path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "b3")
    await _setup(user, store, score_limit=0)
    for i in range(25):
        await _seed(user, f"backlog-all-{i:02d}")
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    fake = CountingClient(content=_valid_content())
    runner = _runner(store, service, clock, fake)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 25


async def test_bounded_positive_limit(
    discovery_database: str, tmp_path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "b4")
    await _setup(user, store, score_limit=3)
    for i in range(10):
        await _seed(user, f"backlog-limited-{i:02d}")
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    fake = CountingClient(content=_valid_content())
    runner = _runner(store, service, clock, fake)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 3


async def test_paid_model_skipped(
    discovery_database: str, tmp_path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "b5")
    await store.update(
        user,
        SettingsPatch(sources={"remoteok": True}, auto_pipeline=True, score_limit=20),
    )
    await _write_profile(store.data_dir, user)
    LlmSettingsStore(store.data_dir).write(
        user,
        LlmSettingsPatch(
            provider="own_key",
            api_key="sk-or-v1-synthetic-paid",
            model="deepseek/deepseek-chat",
        ),
    )
    await _seed(user, "backlog-paid")
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    fake = CountingClient(content=_valid_content())
    runner = _runner(store, service, clock, fake)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 0
    assert fake.calls == 0


async def test_partial_failure_retryable_and_no_success_mark(
    discovery_database: str, tmp_path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "b6")
    await _setup(user, store)
    await _seed(user, "backlog-flaky")

    class Flaky:
        provider = "local"

        def __init__(self):
            self.calls = 0

        async def complete(self, request):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("provider down")
            return await CountingClient(content=_valid_content()).complete(request)

        async def aclose(self):
            return None

    flaky = Flaky()
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    runner = _runner(store, service, clock, flaky)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 0
    # failure is itemized, not swallowed
    assert runner.last_match is not None
    assert len(runner.last_match.errors) >= 1
    # next tick after backoff advances clock retries
    clock.advance(61)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 1


async def test_no_cross_user(
    discovery_database: str, tmp_path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    other = await _new_user()
    store = SettingsStore(tmp_path / "b7")
    await store.update(
        other,
        SettingsPatch(sources={"remoteok": True}, auto_pipeline=True),
    )
    await _setup(user, store)
    await _seed(other, "other-user-backlog")
    await _seed(user, "my-backlog")
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    fake = CountingClient(content=_valid_content())
    runner = _runner(store, service, clock, fake)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 1
    assert await _score_count(other) == 0


async def test_score_limit_zero_beyond_400_scores_all(
    discovery_database: str, tmp_path
) -> None:
    """score_limit=0 has no 400-item cap: 405 eligible all score."""
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "b-unlimited")
    await _setup(user, store, score_limit=0)
    for i in range(405):
        await _seed(user, f"backlog-unlimited-{i:03d}")
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    fake = CountingClient(content=_valid_content())
    runner = _runner(store, service, clock, fake)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 405


async def test_no_progress_batch_breaks_with_backoff(
    discovery_database: str, tmp_path, monkeypatch
) -> None:
    """Same candidate set twice (scores never persisted) must not loop."""
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "b-noprogress")
    await _setup(user, store, score_limit=0)
    for i in range(25):
        await _seed(user, f"backlog-noprogress-{i}")
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    fake = CountingClient(content=_valid_content())
    runner = _runner(store, service, clock, fake)

    import app.services.automation as automation_module

    calls = {"total": 0}

    async def fake_score_batch(self, uid, candidates):
        from app.services.scoring import BulkScoreResult
        from test_scoring_concurrency import _result

        calls["total"] += len(candidates)
        # Lie: one result so the empty-results guard does not fire first,
        # but never persist, so the next query returns the same set.
        return BulkScoreResult(results=[_result(candidates[0])], errors=[])

    monkeypatch.setattr(
        automation_module.AutomationRunner, "_score_batch", fake_score_batch
    )
    await runner._sweep_user_backlog(user)
    # Two batches at most: first scores one, second sees identical set -> stop.
    assert calls["total"] <= 2 * 20
    assert user in runner.backlog_backoff_until


async def test_no_backlog_backoff_no_hot_loop(
    discovery_database: str, tmp_path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "b8")
    await _setup(user, store)
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    fake = CountingClient(content=_valid_content())
    runner = _runner(store, service, clock, fake)
    await runner.tick(user_id=user)
    assert await _score_count(user) == 0
    # second tick without clock advance should still check but not fail
    await runner.tick(user_id=user)
    assert await _score_count(user) == 0
