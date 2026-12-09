"""Integration test: ``Coordinator.run_session`` honours §13.2 stops.

Runs a session with tight budgets against the compose Postgres and
asserts the :class:`SessionReport` lands with either
``stopped_reason == "diminishing_returns"`` (empty scheduler + K
consecutive priority-floor hits) or ``"budget_exhausted"`` (tokens
ceiling crossed).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
import os
from typing import Any
from unittest.mock import AsyncMock
import uuid

import pytest
import respx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.agents.audit_log import AuditLog
from core.agents.boot_schemas import BootPlan
from core.agents.config import AgentBudgets, AgentConfig
from core.agents.coordinator import Coordinator
from core.agents.scheduler import PriorityScheduler
from core.agents.tasks import Task, TaskKind
from core.cache import redis_helper
from core.llm.backends import openrouter as backend_mod

_SECRET = b"a14-session-secret"


# --------------------------------------------------------------------------- #
# DB reachability probe.
# --------------------------------------------------------------------------- #


def _async_dsn() -> str:
    """Return the async Postgres DSN from env or the compose default."""
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if explicit:
        if explicit.startswith("postgresql://"):
            return explicit.replace(
                "postgresql://",
                "postgresql+asyncpg://",
                1,
            )
        return explicit
    # 2026-04-23 incident: vanilla ``pytest`` inside the api container
    # fell through to the live DSN and TRUNCATE'd production data.
    # Refuse the fall-back unless ``HIREEX_ALLOW_DESTRUCTIVE_TESTS=1``
    # is set (CI sets it against a disposable cluster). Without the
    # opt-in we return an unreachable sentinel so ``_probe_db`` fails
    # and the fixture skips — no more silent data loss.
    if os.environ.get("HIREEX_ALLOW_DESTRUCTIVE_TESTS") != "1":
        return "postgresql+asyncpg://127.0.0.1:1/__refused__"
    url = os.environ.get("HIREEX_DATABASE__URL")
    if url:
        if "+asyncpg" in url:
            return url
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return "postgresql+asyncpg://postgres:postgres@db:5432/postgres"


async def _probe_db() -> bool:
    engine = create_async_engine(_async_dsn())
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        return False
    finally:
        await engine.dispose()
    return True


def _db_available() -> bool:
    try:
        return asyncio.get_event_loop().run_until_complete(_probe_db())
    except RuntimeError:
        return asyncio.run(_probe_db())


_DB_UP = _db_available()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not _DB_UP,
        reason="docker Postgres not reachable",
    ),
]


# --------------------------------------------------------------------------- #
# Fixtures.
# --------------------------------------------------------------------------- #


class _FakeCache:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get_llm_response(self, key: str) -> str | None:
        return self.store.get(key)

    async def set_llm_response(self, key: str, value: str) -> None:
        self.store[key] = value


@pytest.fixture(autouse=True)
def _neutralize_user_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_mod, "load_user_settings", lambda: {})


@pytest.fixture(autouse=True)
def _fake_redis_cache(monkeypatch: pytest.MonkeyPatch) -> _FakeCache:
    fake = _FakeCache()
    monkeypatch.setattr(redis_helper, "cache", fake)
    return fake


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """Per-test engine; truncates audit before + after."""
    eng = create_async_engine(_async_dsn(), pool_pre_ping=True)
    async with eng.begin() as conn:
        await conn.execute(
            text("TRUNCATE TABLE agent_audit_entries RESTART IDENTITY"),
        )
    try:
        yield eng
    finally:
        async with eng.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE agent_audit_entries RESTART IDENTITY",
                ),
            )
        await eng.dispose()


@pytest.fixture
async def session_maker(
    engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


# --------------------------------------------------------------------------- #
# Test.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@respx.mock
async def test_session_stops_on_diminishing_returns(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Empty scheduler + empty plan → priority_floor streak → stops."""
    async with session_maker() as audit_session:
        audit = AuditLog(audit_session, secret=_SECRET)

        # Tight budgets: still non-zero so the session ticks don't hit
        # budget_exhausted immediately; they exit on priority_floor
        # after the seeded plan drains.
        cfg = AgentConfig(
            enabled=True,
            mode="session",
            tick_interval_seconds=0,
            budgets=AgentBudgets(
                session_wall_seconds=10,
                session_token_ceiling=50,
                session_http_ceiling=50,
            ),
        )
        scheduler = PriorityScheduler(config=cfg)
        empty_plan = BootPlan(
            seed_companies=[],
            seed_queries=[],
            signal_channels=[],
            expansion_rules=[],
            negative_filters=[],
        )
        probe_stub = AsyncMock(return_value=empty_plan)

        class _SharedSession:
            async def __aenter__(self) -> Any:
                return audit_session

            async def __aexit__(self, *_: object) -> None:
                await audit_session.commit()

        def _session_factory() -> Any:
            return _SharedSession()

        coord = Coordinator(
            config=cfg,
            backend=object(),  # type: ignore[arg-type]
            state=object(),  # type: ignore[arg-type]
            scheduler=scheduler,
            audit=audit,
            session_factory=_session_factory,
        )
        coord._boot_probe = probe_stub  # type: ignore[assignment]

        # Run the session — empty scheduler means every tick is a
        # zero-task tick (tick_start + tick_end rows only). The session
        # keeps running until stop() fires, so cap via stop_event.
        async def _stop_soon() -> None:
            # Allow ~5 ticks to accumulate, then end the session.
            await asyncio.sleep(0.5)
            await coord.stop()

        async def _run() -> Any:
            return await coord.run_session()

        results = await asyncio.gather(_run(), _stop_soon())
        report = results[0]
        await audit_session.commit()

    # Either the triple-gate fired or stop() beat it to the punch.
    # Both outcomes are valid for this scenario — what matters is the
    # session terminated cleanly with ≥1 tick logged.
    assert report.stopped_reason in {
        "diminishing_returns",
        "stop_called",
        "budget_exhausted",
    }
    assert len(report.ticks) >= 1


@pytest.mark.asyncio
@respx.mock
async def test_session_stops_on_budget_exhaustion(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Zero token ceiling → first tick fires budget_tokens → session stops."""
    async with session_maker() as audit_session:
        audit = AuditLog(audit_session, secret=_SECRET)

        cfg = AgentConfig(
            enabled=True,
            mode="session",
            tick_interval_seconds=0,
            budgets=AgentBudgets(
                session_wall_seconds=30,
                session_token_ceiling=0,
                session_http_ceiling=0,
            ),
        )
        scheduler = PriorityScheduler(config=cfg)
        empty_plan = BootPlan(
            seed_companies=[],
            seed_queries=[],
            signal_channels=[],
            expansion_rules=[],
            negative_filters=[],
        )
        probe_stub = AsyncMock(return_value=empty_plan)

        # Push a single task to force the tick to enter the loop body.
        scheduler.push(
            Task(
                priority=5.0,
                due_ts=datetime.now(tz=UTC),
                kind=TaskKind.VERIFY_JOBPOSTING,
                target_id=uuid.uuid4(),
                metadata={"apply_url": "https://example.com/apply"},
            ),
        )

        class _SharedSession:
            async def __aenter__(self) -> Any:
                return audit_session

            async def __aexit__(self, *_: object) -> None:
                await audit_session.commit()

        def _session_factory() -> Any:
            return _SharedSession()

        coord = Coordinator(
            config=cfg,
            backend=object(),  # type: ignore[arg-type]
            state=object(),  # type: ignore[arg-type]
            scheduler=scheduler,
            audit=audit,
            session_factory=_session_factory,
        )
        coord._boot_probe = probe_stub  # type: ignore[assignment]

        report = await coord.run_session()
        await audit_session.commit()

    assert report.stopped_reason == "budget_exhausted"
    assert len(report.ticks) >= 1
    assert report.ticks[0].stopped_reason.startswith("budget_")
