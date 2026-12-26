"""Bounded discovery execution: controls, limits, partial results, isolation.

The database is the disposable PostgreSQL from ``test_identity_db``; the clock,
registry and ingest boundary are injected so no test sleeps arbitrarily and no
outbound HTTP is performed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.db import close_database, configure_database, session_scope
from app.services.discovery import (
    LITE_LIMITS,
    SESSION_LIMITS,
    TICK_LIMITS,
    DiscoveryService,
    source_requests,
)
from app.services.ingest import IngestService
from app.settings_store import SettingsPatch, SettingsStore, UserSettings
from app.tables.discovery import pause_run
from app.tables.identity import User
from domain.run_state import InvalidTransition, RunLimits
from domain.sources import (
    FetchRequest,
    RawPosting,
    RequestBudget,
    SourceFailure,
    SourceFailureInfo,
    SourceRefused,
)
from test_identity_db import PROJECT_ROOT
from test_identity_db import postgres_database as postgres_database

pytestmark = pytest.mark.usefixtures("reopened_sources")

NOW = datetime(2026, 12, 8, 9, tzinfo=UTC)
COLLECTED = datetime(2026, 12, 8, 8, tzinfo=UTC)


def _upgrade_to_discovery_revision(url: str) -> None:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    # The ORM uses current columns; pin the fixture to the current migration head.
    command.upgrade(config, "head")


@pytest.fixture
async def discovery_database(postgres_database: str) -> AsyncIterator[str]:
    """Fresh schema upgraded through the current migration head."""

    engine = create_async_engine(postgres_database, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            await connection.execute(text("CREATE SCHEMA public"))
    finally:
        await engine.dispose()
    await asyncio.to_thread(_upgrade_to_discovery_revision, postgres_database)
    configure_database(postgres_database)
    try:
        yield postgres_database
    finally:
        await close_database()


class FakeClock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def _raw(name: str, source: str) -> RawPosting:
    host = "remoteok.com/remote-jobs" if source == "remoteok" else f"boards.example.test/{source}"
    return RawPosting(
        source=source,
        source_job_id=f"discovery-{name}",
        url=f"https://{host}/{name}",
        title=f"Engineer {name}",
        company=f"Synthetic {source} {name}",
        location="Remote",
        work_type="remote",
        salary_min=Decimal("100000"),
        salary_max=Decimal("120000"),
        salary_currency="USD",
        salary_period="year",
        keywords=("python",),
        description="A real-shaped posting from a synthetic fixture.",
        attribution=f"Synthetic {source}",
        posted_at=NOW,
        collected_at=COLLECTED,
    )


class FakeRegistry:
    """Deterministic registry: one counted request per streamed request."""

    def __init__(
        self,
        clock: FakeClock,
        plan: dict[tuple[str, str | None], list[Any]] | None = None,
    ) -> None:
        self.clock = clock
        self.plan = plan or {}
        self.budget = RequestBudget(max_requests=10_000)
        self.requests: list[FetchRequest] = []

    async def __aenter__(self) -> FakeRegistry:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def _stream(self, request: FetchRequest) -> Any:
        self.budget.used += 1
        self.requests.append(request)
        for step in self.plan.get((request.source, request.slug), ()):
            if isinstance(step, BaseException):
                raise step
            if callable(step):
                result = step()
                if hasattr(result, "__await__"):
                    await result
                continue
            yield step

    def stream(self, request: FetchRequest) -> Any:
        return self._stream(request)


def _service(
    store: SettingsStore,
    clock: FakeClock,
    registry: FakeRegistry,
    **kwargs: Any,
) -> DiscoveryService:
    return DiscoveryService(
        store,
        registry_factory=lambda _maximum: registry,
        clock=clock,
        control_poll_seconds=0.0,
        **kwargs,
    )


async def _new_user() -> UUID:
    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        return user.id


async def _configured_store(root: Path, user_id: UUID) -> SettingsStore:
    store = SettingsStore(root)
    await store.update(
        user_id,
        SettingsPatch(
            sources={"remoteok": True, "greenhouse": True},
            source_boards={"greenhouse": ["acme", "beta"]},
        ),
    )
    return store


async def _posting_count(user_id: UUID, prefix: str) -> int:
    async with session_scope(user_id=user_id) as session:
        return int(
            await session.scalar(
                text("SELECT count(*) FROM job_postings WHERE source_job_id LIKE :prefix"),
                {"prefix": f"discovery-{prefix}-%"},
            )
        )


async def _pause_durably(user_id: UUID, run_id: UUID, clock: FakeClock) -> None:
    async with session_scope(user_id=user_id) as session:
        await pause_run(session, user_id, run_id, now=clock())


def test_source_requests_never_invent_a_board() -> None:
    from app.settings_store import UserSettings

    settings = UserSettings.model_validate(
        {"sources": {"greenhouse": True, "lever": False, "remoteok": True}}
    )
    requests, failures = source_requests(settings)
    assert requests == [FetchRequest(source="remoteok")]
    assert [(failure.source, failure.reason, failure.refused) for failure in failures] == [
        ("greenhouse", "no board configured", False)
    ]


def test_source_requests_include_registered_plugin_sources() -> None:
    from app.settings_store import UserSettings
    from domain.sources.registry import (
        AdapterEntry,
        register_adapter,
        unregister_adapter,
    )

    slug_entry = AdapterEntry(
        name="zz_probe_board",
        label="Probe Board",
        description="A test-only slug board.",
        slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
        factory=lambda runtime: runtime,
    )
    feed_entry = AdapterEntry(
        name="zz_probe_feed",
        label="Probe Feed",
        description="A test-only feed board.",
        feed_boards=True,
        factory=lambda runtime: runtime,
    )
    bare_entry = AdapterEntry(
        name="zz_probe_bare",
        label="Probe Bare",
        description="A test-only bare feed.",
        factory=lambda runtime: runtime,
    )
    register_adapter(slug_entry)
    register_adapter(feed_entry)
    register_adapter(bare_entry)
    try:
        settings = UserSettings.model_validate(
            {
                "sources": {
                    "greenhouse": True,
                    "remoteok": True,
                    "zz_probe_board": True,
                    "zz_probe_feed": True,
                    "zz_probe_bare": True,
                },
                "source_boards": {
                    "greenhouse": ["acme"],
                    "zz_probe_board": ["beta", "gamma"],
                    "zz_probe_feed": [
                        "https://feeds.example.test/a",
                        "https://feeds.example.test/b",
                    ],
                },
            }
        )
        requests, failures = source_requests(settings)
        assert failures == []
        assert requests == [
            FetchRequest(source="greenhouse", slug="acme"),
            FetchRequest(source="zz_probe_board", slug="beta"),
            FetchRequest(source="zz_probe_board", slug="gamma"),
            FetchRequest(source="remoteok"),
            FetchRequest(source="zz_probe_bare"),
            FetchRequest(source="zz_probe_feed", feed="https://feeds.example.test/a"),
            FetchRequest(source="zz_probe_feed", feed="https://feeds.example.test/b"),
        ]

        no_boards = UserSettings.model_validate({"sources": {"zz_probe_board": True}})
        requests, failures = source_requests(no_boards)
        assert requests == []
        assert [(f.source, f.reason, f.refused) for f in failures] == [
            ("zz_probe_board", "no board configured", False)
        ]

        no_feeds = UserSettings.model_validate({"sources": {"zz_probe_feed": True}})
        requests, failures = source_requests(no_feeds)
        assert requests == [FetchRequest(source="zz_probe_feed")]
        assert failures == []

        disabled = UserSettings.model_validate({"sources": {"zz_probe_board": False}})
        assert source_requests(disabled) == ([], [])
    finally:
        unregister_adapter("zz_probe_board")
        unregister_adapter("zz_probe_feed")
        unregister_adapter("zz_probe_bare")


def test_source_requests_keep_builtin_order_and_shape() -> None:
    from app.settings_store import UserSettings

    airtable_url = "https://airtable.com/app00000000000001/shr00000000000002/tbl00000000000003"
    settings = UserSettings.model_validate(
        {
            "sources": {
                "greenhouse": True,
                "lever": True,
                "ashby": True,
                "remoteok": True,
                "smartrecruiters": True,
                "workable": True,
                "rippling": True,
                "airtable": True,
            },
            "source_boards": {
                "greenhouse": ["gh"],
                "lever": ["lever"],
                "ashby": ["ashby"],
                "smartrecruiters": ["smart"],
                "workable": ["workable"],
                "rippling": ["rippling"],
                "airtable": [airtable_url],
            },
        }
    )
    requests, failures = source_requests(settings)
    assert failures == []
    assert requests == [
        FetchRequest(source="greenhouse", slug="gh"),
        FetchRequest(source="lever", slug="lever"),
        FetchRequest(source="ashby", slug="ashby"),
        FetchRequest(source="smartrecruiters", slug="smart"),
        FetchRequest(source="workable", slug="workable"),
        FetchRequest(source="rippling", slug="rippling"),
        FetchRequest(source="remoteok"),
        FetchRequest(source="airtable", feed=airtable_url),
    ]


def test_airtable_discovery_requires_a_view_for_this_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "AIRTABLE_SHARED_VIEW_URL",
        "https://airtable.com/app00000000000001/shr00000000000002/tbl00000000000003",
    )
    assert source_requests(UserSettings()) == ([], [])
    settings = UserSettings.model_validate({"sources": {"airtable": True}})
    requests, failures = source_requests(settings)
    assert requests == []
    assert failures == [SourceFailureInfo("airtable", "no board configured", False)]


def test_source_requests_execute_admitted_feed_and_report_unavailable_sources() -> None:
    settings = UserSettings.model_validate({"sources": {"jobicy": True, "linkedin": True}})
    requests, failures = source_requests(settings)
    assert requests == [FetchRequest(source="jobicy")]
    assert len(failures) == 1 and failures[0].source == "linkedin"
    assert "approved LinkedIn read API" in failures[0].reason


def test_limit_envelopes_match_the_documented_bounds() -> None:
    assert SESSION_LIMITS.max_wall_seconds == 3600
    assert SESSION_LIMITS.max_network_calls == 5000
    assert SESSION_LIMITS.max_tokens == 50_000
    assert TICK_LIMITS.max_wall_seconds == 120
    assert TICK_LIMITS.max_network_calls == 500
    assert TICK_LIMITS.max_tokens == 5_000
    assert LITE_LIMITS.max_wall_seconds == 300
    assert LITE_LIMITS.max_network_calls == 100


async def test_discovery_controls_limits_and_partial_results(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _configured_store(tmp_path / "controls", user)
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)

    assert not (await store.get(user)).auto_pipeline
    first, second = await _concurrent_starts(service, user)
    assert first.id == second.id
    assert first.status == second.status == "queued"
    assert first.limits == SESSION_LIMITS

    lite = await service.start(user, mode="lite")
    assert lite.id == first.id
    assert lite.limits == SESSION_LIMITS

    with pytest.raises(InvalidTransition):
        await service.pause(user, first.id)
    active = await service.resume(user, first.id)
    assert active.status == "active"
    paused = await service.pause(user, first.id)
    assert paused.status == "paused"
    resumed = await service.resume(user, first.id)
    assert resumed.status == "active"
    stopped = await service.stop(user, first.id, reason="owner stopped it")
    assert stopped.status == "stopped_by_user"
    assert stopped.stop_actor == "user"
    assert stopped.stop_reason == "owner stopped it"
    with pytest.raises(InvalidTransition):
        await service.stop(user, first.id)

    events = await service.events(user, first.id)
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    transitions = [(event.from_status, event.to_status) for event in events]
    assert ("queued", "active") in transitions
    assert ("active", "paused") in transitions
    assert ("paused", "active") in transitions
    assert transitions[-1] == ("active", "stopped_by_user")
    assert events[-1].actor == "user"

    # Partial results: one source fails, another refuses, a third succeeds.
    partial_user = await _new_user()
    partial_store = await _configured_store(tmp_path / "partial", partial_user)
    partial_registry = FakeRegistry(
        clock,
        {
            ("greenhouse", "acme"): [SourceFailure("greenhouse", "request failed with status 500")],
            ("greenhouse", "beta"): [
                SourceRefused("greenhouse", "request refused with status 403")
            ],
            ("remoteok", None): [_raw("remote-1", "remoteok"), _raw("remote-2", "remoteok")],
        },
    )
    partial = _service(partial_store, clock, partial_registry)
    run = await partial.start(partial_user)
    outcome = await partial.execute(partial_user, run.id)
    assert outcome.run.status == "completed"
    assert outcome.postings_collected == 2
    assert outcome.accepted == 2
    assert outcome.requests_made == 3
    assert {failure.source for failure in outcome.failures} == {"greenhouse"}
    assert any(failure.refused for failure in outcome.failures)
    assert await _posting_count(partial_user, "remote") == 2
    usage_events = [
        event for event in await partial.events(partial_user, run.id) if event.kind == "usage"
    ]
    assert any("failures" in event.details for event in usage_events)

    # Mid-source stop: a pause issued by another process stops this slice.
    live_user = await _new_user()
    live_store = await _configured_store(tmp_path / "live", live_user)
    live_registry = FakeRegistry(clock)
    live = _service(live_store, clock, live_registry)
    live_run = await live.start(live_user)

    async def pause_from_another_process() -> None:
        await _pause_durably(live_user, live_run.id, clock)

    live_registry.plan[("greenhouse", "acme")] = []
    live_registry.plan[("greenhouse", "beta")] = [_raw("beta-1", "greenhouse")]
    live_registry.plan[("remoteok", None)] = [
        _raw("live-1", "remoteok"),
        pause_from_another_process,
        _raw("live-2", "remoteok"),
    ]
    paused_outcome = await live.execute(live_user, live_run.id)
    assert paused_outcome.run.status == "paused"
    assert paused_outcome.accepted == 3

    live_registry.plan[("remoteok", None)] = [
        _raw("live-1", "remoteok"),
        _raw("live-2", "remoteok"),
    ]
    await live.resume(live_user, live_run.id)
    resumed_outcome = await live.execute(live_user, live_run.id)
    assert resumed_outcome.run.status == "completed"
    assert await _posting_count(live_user, "live") == 2

    # Tick time limit keeps what was already collected.
    slow_user = await _new_user()
    slow_store = await _configured_store(tmp_path / "slow", slow_user)
    slow_registry = FakeRegistry(clock)

    def slow_tick() -> None:
        clock.advance(130)

    slow_registry.plan[("remoteok", None)] = [slow_tick, _raw("slow-1", "remoteok")]
    slow = _service(slow_store, clock, slow_registry)
    slow_run = await slow.start(slow_user)
    slow_outcome = await slow.execute(slow_user, slow_run.id)
    assert slow_outcome.run.status == "limit_reached"
    assert slow_outcome.run.stop_actor == "limit"
    assert slow_outcome.run.stop_reason == "time limit reached"
    assert slow_outcome.accepted == 1
    assert await _posting_count(slow_user, "slow") == 1
    assert (await slow.events(slow_user, slow_run.id))[-1].kind == "limit_reached"

    # Tick network limit.
    net_user = await _new_user()
    net_store = SettingsStore(tmp_path / "net")
    await net_store.update(net_user, SettingsPatch(sources={"remoteok": True}))
    net_registry = FakeRegistry(clock, {("remoteok", None): [_raw("net-1", "remoteok")]})
    net = _service(
        net_store,
        clock,
        net_registry,
        tick_limits=RunLimits(max_wall_seconds=120, max_network_calls=1, max_tokens=5_000),
    )
    net_run = await net.start(net_user)
    net_outcome = await net.execute(net_user, net_run.id)
    assert net_outcome.run.status == "limit_reached"
    assert net_outcome.run.stop_reason == "network limit reached"
    assert net_outcome.run.usage.network_calls == 1
    assert net_outcome.accepted == 1

    # Tick token limit records the tokens it actually consumed.
    token_user = await _new_user()
    token_store = await _configured_store(tmp_path / "tokens", token_user)
    token_registry = FakeRegistry(
        clock,
        {
            ("remoteok", None): [
                _raw("token-1", "remoteok"),
                _raw("token-2", "remoteok"),
                _raw("token-3", "remoteok"),
            ]
        },
    )

    async def sixty_tokens(_posting: RawPosting) -> int:
        return 60

    tokens = _service(
        token_store,
        clock,
        token_registry,
        tick_limits=RunLimits(max_wall_seconds=120, max_network_calls=500, max_tokens=100),
        post_processor=sixty_tokens,
    )
    token_run = await tokens.start(token_user)
    token_outcome = await tokens.execute(token_user, token_run.id)
    assert token_outcome.run.status == "limit_reached"
    assert token_outcome.run.stop_reason == "tokens limit reached"
    assert token_outcome.run.usage.tokens == 120
    assert token_outcome.accepted == 2

    # Lite defaults are stored when a Lite run is created.
    lite_user = await _new_user()
    lite_store = SettingsStore(tmp_path / "lite")
    lite_service = _service(lite_store, clock, FakeRegistry(clock))
    lite_run = await lite_service.start(lite_user, mode="lite")
    assert lite_run.limits == LITE_LIMITS
    assert lite_run.limits.max_wall_seconds == 300
    assert lite_run.limits.max_network_calls == 100


async def _concurrent_starts(
    service: DiscoveryService, user_id: UUID
) -> tuple[Any, Any]:
    first, second = await asyncio.gather(service.start(user_id), service.start(user_id))
    return first, second


async def test_ingest_failure_fails_the_run_and_keeps_prior_batches(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "queue")
    await store.update(user, SettingsPatch(sources={"remoteok": True}))
    registry = FakeRegistry(
        clock,
        {("remoteok", None): [_raw("queue-1", "remoteok"), _raw("queue-2", "remoteok")]},
    )
    calls: list[int] = []
    real = IngestService(settings=store)

    class FlakyIngest:
        async def ingest(self, *arguments: Any, **keywords: Any) -> Any:
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError("job queue unavailable")
            return await real.ingest(*arguments, **keywords)

    service = _service(
        store,
        clock,
        registry,
        ingest_batch=1,
        ingest_factory=lambda: FlakyIngest(),  # type: ignore[arg-type]
    )
    run = await service.start(user)
    outcome = await service.execute(user, run.id)
    assert outcome.run.status == "failed"
    assert outcome.run.stop_reason == "ingest failed"
    assert await _posting_count(user, "queue") == 1
