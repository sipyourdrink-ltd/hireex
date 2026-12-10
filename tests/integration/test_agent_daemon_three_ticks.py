"""Integration test: ``Coordinator.run_daemon`` writes three ticks of audit.

Exercises the daemon loop end-to-end against the compose Postgres +
respx-mocked OpenRouter + a single fixture :class:`BootPlan` (so the
A-07 probe returns immediately). The coordinator's tick loop writes a
``tick_start`` / ``tick_end`` pair per tick into ``agent_audit_entries``.
We assert at least three of each after ~1 s of daemon runtime, then call
:meth:`Coordinator.stop` and confirm the loop halts cleanly.

The DB-availability probe mirrors the A-04 / A-06 / A-07 tests so the
suite skips cleanly when running outside the compose stack.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
import os
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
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

_SECRET = b"a14-daemon-secret"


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
    """Dict-backed Redis replacement — neutralises the LLM response cache."""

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
    """Per-test async engine; truncates audit entries before + after."""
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
    """Return a session factory bound to the test engine."""
    return async_sessionmaker(engine, expire_on_commit=False)


# --------------------------------------------------------------------------- #
# Test.
# --------------------------------------------------------------------------- #


def _verify_task(apply_url: str = "https://example.com/apply") -> Task:
    """Return a VERIFY task — cheap, deterministic dispatch path."""
    return Task(
        priority=1.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.VERIFY_JOBPOSTING,
        target_id=uuid4(),
        metadata={"apply_url": apply_url},
    )


@pytest.mark.asyncio
@respx.mock
async def test_daemon_three_ticks(
    session_maker: async_sessionmaker[AsyncSession],
    engine: AsyncEngine,
) -> None:
    """Daemon runs ≥ 3 ticks in ~1s and writes audit rows for each one."""
    respx.get("https://example.com/apply").mock(
        return_value=httpx.Response(200, text="still hiring"),
    )

    # Build the collaborators: scheduler, audit writer, per-session factory.
    async with session_maker() as audit_session:
        audit = AuditLog(audit_session, secret=_SECRET)

        # Ticks are short-lived: empty scheduler → run_one_tick returns
        # immediately with stopped_reason="normal". The daemon loop then
        # cycles at ``tick_interval_seconds=0`` for another tick. We run
        # for a fixed wall time, seeding a handful of tasks between each
        # tick, so multiple tick_start rows land before ``stop()``.
        cfg = AgentConfig(
            enabled=True,
            tick_interval_seconds=0,
            budgets=AgentBudgets(
                tick_wall_seconds=5,
                tick_token_ceiling=1000,
                tick_http_ceiling=5,
            ),
        )
        scheduler = PriorityScheduler(config=cfg)

        # Boot probe returns an empty plan so the daemon seeds nothing —
        # the verify tasks drive the loop forward directly.
        empty_plan = BootPlan(
            seed_companies=[],
            seed_queries=[],
            signal_channels=[],
            expansion_rules=[],
            negative_filters=[],
        )
        probe_stub = AsyncMock(return_value=empty_plan)

        # Wire a session factory that returns the shared audit_session —
        # keeps the HMAC chain coherent without opening new connections.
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

        # Start with no tasks so the first tick's loop body is a no-op
        # (``priority_floor`` stop) — this guarantees ticks complete
        # almost instantly and the daemon cycles the loop multiple
        # times in the test window.
        async def _seeder() -> None:
            # Let the daemon run a few bare ticks, then exit.
            await asyncio.sleep(0.3)
            await coord.stop()

        await asyncio.gather(coord.run_daemon(), _seeder())
        await audit_session.commit()

    # Inspect the audit table directly.
    async with engine.begin() as conn:
        result = await conn.execute(
            text(
                "SELECT event, COUNT(*) AS n FROM agent_audit_entries GROUP BY event",
            ),
        )
        counts = {row.event: int(row.n) for row in result.all()}

    assert counts.get("tick_start", 0) >= 3, counts
    assert counts.get("tick_end", 0) >= 3, counts
    # ``tick_start`` and ``tick_end`` come in pairs, one per iteration.
    assert counts["tick_start"] == counts["tick_end"], counts
