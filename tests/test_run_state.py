"""Discovery run state machine, limits, leases, and per-user persistence.

The pure domain rules are exercised without a database; the persistence tests
use the disposable PostgreSQL configured by ``HIREEX_TEST_DATABASE_URL`` and
impersonate the non-superuser ``hireex_app`` role under row-level security.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.db import session_scope
from app.tables.discovery import (
    DiscoveryRunRow,
    RunEventRow,
    RunNotFound,
    activate_run,
    complete_run,
    fail_run,
    get_run,
    heartbeat,
    list_events,
    pause_run,
    reclaim_expired_leases,
    record_usage,
    start_run,
    stop_run,
)
from app.tables.identity import User
from domain.run_state import (
    RUN_STATUSES,
    TERMINAL_RUN_STATUSES,
    InvalidTransition,
    RunLimits,
    RunUsage,
    assert_transition,
    can_transition,
    limit_breach,
)
from test_identity_db import _app_role_session, _sqlstate
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

BASE = datetime(2026, 12, 8, 9, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return BASE + timedelta(seconds=seconds)


def _ids(rows: list[RunEventRow]) -> list[int]:
    return [row.sequence for row in rows]


async def _new_user() -> UUID:
    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        return user.id


# --------------------------------------------------------------------------- pure domain


def test_terminal_statuses_reject_every_transition() -> None:
    assert {
        "completed",
        "stopped_by_user",
        "limit_reached",
        "failed",
    } == TERMINAL_RUN_STATUSES
    for terminal in TERMINAL_RUN_STATUSES:
        assert terminal in RUN_STATUSES
        for target in RUN_STATUSES:
            assert can_transition(terminal, target) is False
            with pytest.raises(InvalidTransition):
                assert_transition(terminal, target)


def test_illegal_non_terminal_transitions_are_rejected() -> None:
    for current, target in (
        ("queued", "paused"),
        ("queued", "completed"),
        ("queued", "limit_reached"),
        ("active", "queued"),
        ("paused", "completed"),
        ("paused", "limit_reached"),
        ("paused", "queued"),
    ):
        assert can_transition(current, target) is False
        with pytest.raises(InvalidTransition):
            assert_transition(current, target)


def test_legal_lifecycle_queued_active_paused_active_terminal() -> None:
    path = ["queued", "active", "paused", "active", "completed"]
    for current, target in zip(path, path[1:], strict=False):
        assert can_transition(current, target) is True
        assert_transition(current, target)

    for terminal in ("completed", "stopped_by_user", "limit_reached", "failed"):
        assert can_transition("active", terminal) is True
        assert_transition("active", terminal)

    assert can_transition("queued", "active") is True
    assert can_transition("queued", "stopped_by_user") is True
    assert can_transition("queued", "failed") is True
    assert can_transition("paused", "active") is True
    assert can_transition("paused", "stopped_by_user") is True
    assert can_transition("paused", "failed") is True


def test_limits_are_bounded() -> None:
    RunLimits(max_wall_seconds=1, max_network_calls=0, max_tokens=0)
    for payload in (
        {"max_wall_seconds": 0},
        {"max_wall_seconds": 604_801},
        {"max_network_calls": -1},
        {"max_network_calls": 1_000_001},
        {"max_tokens": -1},
        {"max_tokens": 100_000_001},
    ):
        with pytest.raises(ValidationError):
            RunLimits(**payload)


def test_usage_limits_report_the_dimension_actually_exceeded() -> None:
    limits = RunLimits(max_wall_seconds=10, max_network_calls=2, max_tokens=100)

    assert limit_breach(limits, RunUsage(wall_seconds=9, network_calls=1, tokens=99)) is None
    assert (
        limit_breach(limits, RunUsage(wall_seconds=10, network_calls=1, tokens=99))
        == "time"
    )
    assert (
        limit_breach(limits, RunUsage(wall_seconds=1, network_calls=2, tokens=1))
        == "network"
    )
    assert (
        limit_breach(limits, RunUsage(wall_seconds=1, network_calls=1, tokens=100))
        == "tokens"
    )


# --------------------------------------------------------------------------- persistence


async def test_lifecycle_events_are_ordered_and_append_only(identity_database: str) -> None:
    user_id = await _new_user()

    async with _app_role_session(identity_database, user_id) as session:
        run = await start_run(session, user_id, now=_at(0))
        assert run.status == "queued"
        run_id = run.id

    async with _app_role_session(identity_database, user_id) as session:
        run = await activate_run(session, user_id, run_id, now=_at(1), lease_seconds=60)
        assert run.status == "active"
        assert run.started_at == _at(1)
        assert run.lease_expires_at == _at(61)
        run = await pause_run(session, user_id, run_id, now=_at(5))
        assert run.status == "paused"
        assert run.active_seconds == 4
        run = await activate_run(session, user_id, run_id, now=_at(8), lease_seconds=60)
        assert run.status == "active"
        run = await complete_run(session, user_id, run_id, now=_at(10))
        assert run.status == "completed"
        assert run.completed_at == _at(10)
        assert run.active_seconds == 6
        assert run.lease_expires_at is None

    async with _app_role_session(identity_database, user_id) as session:
        events = await list_events(session, user_id, run_id)
        assert _ids(events) == [1, 2, 3, 4, 5]
        assert [(event.from_status, event.to_status) for event in events] == [
            (None, "queued"),
            ("queued", "active"),
            ("active", "paused"),
            ("paused", "active"),
            ("active", "completed"),
        ]
        assert all(event.severity in {"info", "warning", "error"} for event in events)
        assert events[0].created_at == _at(0)

        with pytest.raises(InvalidTransition):
            await pause_run(session, user_id, run_id, now=_at(11))

    for statement in (
        "UPDATE run_events SET message = 'tampered' WHERE run_id = :run_id",
        "DELETE FROM run_events WHERE run_id = :run_id",
    ):
        with pytest.raises(DBAPIError) as denied:
            async with _app_role_session(identity_database, user_id) as session:
                await session.execute(text(statement), {"run_id": run_id})
        assert _sqlstate(denied.value) == "42501"

    async with _app_role_session(identity_database, user_id) as session:
        stored = await session.scalar(
            select(func.count()).select_from(RunEventRow).where(RunEventRow.run_id == run_id)
        )
        assert stored == 5


async def test_time_network_and_token_limits_trigger_limit_reached(
    identity_database: str,
) -> None:
    user_id = await _new_user()

    async def start_limited() -> UUID:
        async with _app_role_session(identity_database, user_id) as session:
            run = await start_run(
                session,
                user_id,
                limits=RunLimits(
                    max_wall_seconds=10,
                    max_network_calls=2,
                    max_tokens=100,
                ),
                now=_at(0),
            )
            await activate_run(session, user_id, run.id, now=_at(1), lease_seconds=60)
            return run.id

    time_run = await start_limited()
    async with _app_role_session(identity_database, user_id) as session:
        run = await heartbeat(session, user_id, time_run, now=_at(11), lease_seconds=60)
        assert run.status == "limit_reached"
        assert run.stop_actor == "limit"
        assert run.stopped_at == _at(11)
        assert run.stop_reason == "time limit reached"
        events = await list_events(session, user_id, time_run)
        assert events[-1].kind == "limit_reached"
        assert events[-1].severity == "warning"

    network_run = await start_limited()
    async with _app_role_session(identity_database, user_id) as session:
        run = await record_usage(session, user_id, network_run, network_calls=1, now=_at(2))
        assert run.status == "active"
        run = await record_usage(session, user_id, network_run, network_calls=1, now=_at(3))
        assert run.status == "limit_reached"
        assert run.network_calls == 2
        assert run.stop_reason == "network limit reached"

    token_run = await start_limited()
    async with _app_role_session(identity_database, user_id) as session:
        run = await record_usage(session, user_id, token_run, tokens=100, now=_at(2))
        assert run.status == "limit_reached"
        assert run.tokens_used == 100
        assert run.stop_reason == "tokens limit reached"

    async with _app_role_session(identity_database, user_id) as session:
        with pytest.raises(InvalidTransition):
            await record_usage(session, user_id, token_run, tokens=1, now=_at(3))


async def test_stop_records_actor_and_time(identity_database: str) -> None:
    user_id = await _new_user()
    async with _app_role_session(identity_database, user_id) as session:
        run = await start_run(session, user_id, now=_at(0))
        await activate_run(session, user_id, run.id, now=_at(1))
        run = await stop_run(
            session, user_id, run.id, actor="user", reason="user asked", now=_at(4)
        )
        assert run.status == "stopped_by_user"
        assert run.stop_actor == "user"
        assert run.stop_reason == "user asked"
        assert run.stopped_at == _at(4)
        assert run.lease_expires_at is None
        assert run.active_seconds == 3
        events = await list_events(session, user_id, run.id)
        assert events[-1].actor == "user"
        assert events[-1].to_status == "stopped_by_user"


async def test_orphan_leases_are_reclaimed_as_failed(identity_database: str) -> None:
    user_id = await _new_user()
    async with _app_role_session(identity_database, user_id) as session:
        run = await start_run(session, user_id, limits=RunLimits(max_wall_seconds=600), now=_at(0))
        await activate_run(session, user_id, run.id, now=_at(1), lease_seconds=10)
        run_id = run.id

    async with _app_role_session(identity_database, user_id) as session:
        run = await heartbeat(session, user_id, run_id, now=_at(5), lease_seconds=10)
        assert run.lease_expires_at == _at(15)
        assert await reclaim_expired_leases(session, now=_at(12)) == []

    async with _app_role_session(identity_database, user_id) as session:
        assert await reclaim_expired_leases(session, now=_at(16)) == [run_id]
        run = await get_run(session, user_id, run_id)
        assert run is not None
        assert run.status == "failed"
        assert run.stop_actor == "system"
        assert run.stop_reason == "lease expired"
        assert run.stopped_at == _at(16)
        events = await list_events(session, user_id, run_id)
        assert events[-1].kind == "reclaimed"
        assert events[-1].severity == "error"

    async with _app_role_session(identity_database, user_id) as session:
        assert await reclaim_expired_leases(session, now=_at(30)) == []


async def test_concurrent_starts_return_one_run_id(identity_database: str) -> None:
    user_id = await _new_user()
    barrier = asyncio.Barrier(2)

    async def start() -> UUID:
        async with _app_role_session(identity_database, user_id) as session:
            await barrier.wait()
            run = await start_run(session, user_id, now=_at(0))
            return run.id

    first, second = await asyncio.gather(start(), start())
    assert first == second

    async with _app_role_session(identity_database, user_id) as session:
        run = await activate_run(session, user_id, first, now=_at(1))
        assert run.status == "active"
        again = await start_run(session, user_id, now=_at(2))
        assert again.id == first
        await stop_run(session, user_id, first, actor="user", now=_at(3))

    async with _app_role_session(identity_database, user_id) as session:
        replacement = await start_run(session, user_id, now=_at(4))
        assert replacement.id != first
        count = await session.scalar(
            select(func.count())
            .select_from(DiscoveryRunRow)
            .where(DiscoveryRunRow.user_id == user_id)
        )
        assert count == 2


async def test_rows_and_events_are_isolated_per_user(identity_database: str) -> None:
    first_user = await _new_user()
    second_user = await _new_user()

    async with _app_role_session(identity_database, first_user) as session:
        first_id = (await start_run(session, first_user, now=_at(0))).id
    async with _app_role_session(identity_database, second_user) as session:
        second_id = (await start_run(session, second_user, now=_at(0))).id

    async with _app_role_session(identity_database, first_user) as session:
        assert await get_run(session, first_user, second_id) is None
        with pytest.raises(RunNotFound):
            await activate_run(session, first_user, second_id, now=_at(1))
        visible = (await session.execute(select(DiscoveryRunRow))).scalars().all()
        assert [row.id for row in visible] == [first_id]
        events = (await session.execute(select(RunEventRow))).scalars().all()
        assert {event.run_id for event in events} == {first_id}

    with pytest.raises(DBAPIError) as cross_run:
        async with _app_role_session(identity_database, first_user) as session:
            session.add(
                RunEventRow(
                    run_id=second_id,
                    user_id=first_user,
                    sequence=99,
                    kind="created",
                    severity="info",
                )
            )
    assert _sqlstate(cross_run.value) == "23503"

    with pytest.raises(DBAPIError) as cross_user:
        async with _app_role_session(identity_database, first_user) as session:
            session.add(
                RunEventRow(
                    run_id=second_id,
                    user_id=second_user,
                    sequence=99,
                    kind="created",
                    severity="info",
                )
            )
    assert _sqlstate(cross_user.value) == "42501"


async def test_application_grants_are_narrow(identity_database: str) -> None:
    async with session_scope() as session:
        granted = (
            await session.execute(
                text(
                    "SELECT has_table_privilege('hireex_app', 'discovery_runs', 'SELECT'), "
                    "has_table_privilege('hireex_app', 'discovery_runs', 'INSERT'), "
                    "has_table_privilege('hireex_app', 'discovery_runs', 'UPDATE'), "
                    "has_table_privilege('hireex_app', 'discovery_runs', 'DELETE'), "
                    "has_table_privilege('hireex_app', 'run_events', 'SELECT'), "
                    "has_table_privilege('hireex_app', 'run_events', 'INSERT'), "
                    "has_table_privilege('hireex_app', 'run_events', 'UPDATE'), "
                    "has_table_privilege('hireex_app', 'run_events', 'DELETE')"
                )
            )
        ).one()
        version = await session.scalar(text("SELECT version_num FROM alembic_version"))
    assert granted == (True, True, True, False, True, True, False, False)
    assert version is not None and version[:4] >= "0009"


async def test_fail_records_system_actor(identity_database: str) -> None:
    user_id = await _new_user()
    async with _app_role_session(identity_database, user_id) as session:
        run = await start_run(session, user_id, now=_at(0))
        run = await fail_run(session, user_id, run.id, reason="provider crashed", now=_at(1))
        assert run.status == "failed"
        assert run.stop_actor == "system"
        assert run.stopped_at == _at(1)
        events = await list_events(session, user_id, run.id)
        assert events[-1].severity == "error"
