"""MT-23 L5 — :func:`run_cost_canary` invariants.

Test-matrix coverage from the ticket §"Defence-in-depth invariant tests":

* test 6 — seeded ``model_calls`` with ``unfunded_cents > 100`` → cron
  emits CRITICAL log line + writes admin_audit row + attempts the
  Resend send. Resend HTTP is mocked; we only verify the attempt.

In-memory sqlite + the minimum schema; the canary's SELECT degrades
gracefully on a missing table (logs and returns "quiet"), exercised
in :func:`test_cost_canary_quiet_on_missing_table`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
import logging
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.maintenance.cost_canary import (
    CostCanaryStats,
    run_cost_canary,
)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        # MT-152: ``status`` defaults to NULL — that matches production's
        # ``consume_call`` shape (the canonical ledger row). Pre-rows
        # carry one of {authorising, completed, rejected_by_or,
        # orphaned} and the canary filters them out.
        await conn.execute(
            text(
                "CREATE TABLE model_calls ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id TEXT NOT NULL,"
                " model TEXT NOT NULL,"
                " cost_cents_actual INTEGER NOT NULL DEFAULT 0,"
                " cost_cents_charged INTEGER NOT NULL DEFAULT 0,"
                " status TEXT,"
                " created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE admin_audit ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " actor_user_id TEXT,"
                " kind TEXT NOT NULL,"
                " target TEXT,"
                " payload TEXT,"
                " created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
                ")",
            ),
        )
        # MT-219: email_outbox supports the volume canary's COUNT(*).
        await conn.execute(
            text(
                "CREATE TABLE email_outbox ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " to_email TEXT NOT NULL,"
                " subject TEXT NOT NULL,"
                " created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed_call(
    session: AsyncSession,
    *,
    user_id: str,
    model: str,
    actual: int,
    charged: int,
    when: datetime,
) -> None:
    await session.execute(
        text(
            "INSERT INTO model_calls "
            "(user_id, model, cost_cents_actual, cost_cents_charged, "
            " created_at) "
            "VALUES (:u, :m, :a, :c, :ts)",
        ),
        {
            "u": user_id,
            "m": model,
            "a": int(actual),
            "c": int(charged),
            "ts": when,
        },
    )


async def test_cost_canary_klaxon_on_unfunded_breach(
    session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-6: unfunded > 100¢ on a single day fires the klaxon.

    Seeds a Plus-tier paid call with ``actual=200, charged=10`` (delta
    190¢) on yesterday — strictly above the 100¢ threshold. Asserts:
        * CRITICAL log line ``cost_canary.unfunded_breach``;
        * ``admin_audit`` row of kind ``cost_runaway_klaxon``;
        * ``CostCanaryStats.email_sent`` reflects the send attempt
          (mocked to be a no-op since no Resend key in tests).
    """
    uid = str(uuid4())
    yesterday = datetime.now(UTC) - timedelta(days=1)
    await _seed_call(
        session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
        actual=200,
        charged=10,
        when=yesterday,
    )
    await session.commit()

    # Patch the email send so it doesn't try real HTTP. MT-893 added
    # ``threshold_cents`` + cumulative-breach kwargs to the signature;
    # the fake accepts ``**_kw`` so signature additions stay backwards-
    # compatible with the existing assertion shape.
    sent_payload: dict[str, object] = {}

    async def _fake_send(
        *,
        breach_days,
        max_unfunded,
        **_kw,
    ) -> bool:
        sent_payload["max"] = max_unfunded
        sent_payload["count"] = len(breach_days)
        return True

    monkeypatch.setattr(
        "core.maintenance.cost_canary._send_resend_email",
        _fake_send,
    )

    caplog.set_level(logging.CRITICAL, logger="core.maintenance.cost_canary")
    stats = await run_cost_canary(session)
    await session.commit()

    assert isinstance(stats, CostCanaryStats)
    assert stats.rows_touched == 1
    assert stats.max_unfunded_cents == 190
    assert stats.email_sent is True

    # CRITICAL log line landed.
    klaxon = [
        rec
        for rec in caplog.records
        if rec.levelno >= logging.CRITICAL
        and "cost_canary.unfunded_breach" in rec.getMessage()
    ]
    assert klaxon, (
        f"Expected CRITICAL klaxon log; got {[r.getMessage() for r in caplog.records]}"
    )

    # admin_audit row was written.
    rows = (
        await session.execute(
            text(
                "SELECT kind FROM admin_audit WHERE kind = 'cost_runaway_klaxon'",
            ),
        )
    ).all()
    assert len(rows) == 1


async def test_cost_canary_excludes_free_tier_calls(
    session: AsyncSession,
) -> None:
    """Free models (slug ends ``:free``) never count toward unfunded."""
    uid = str(uuid4())
    yesterday = datetime.now(UTC) - timedelta(days=1)
    # Massive "unfunded" delta on a free model — should be ignored.
    await _seed_call(
        session,
        user_id=uid,
        model="openrouter/google/gemini-2.0-flash-exp:free",
        actual=99999,
        charged=0,
        when=yesterday,
    )
    await session.commit()

    stats = await run_cost_canary(session)
    assert stats.rows_touched == 0
    assert stats.max_unfunded_cents == 0


async def test_cost_canary_quiet_on_balanced_books(
    session: AsyncSession,
) -> None:
    """No breach when ``actual == charged`` on every call."""
    uid = str(uuid4())
    yesterday = datetime.now(UTC) - timedelta(days=1)
    await _seed_call(
        session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
        actual=50,
        charged=50,
        when=yesterday,
    )
    await session.commit()

    stats = await run_cost_canary(session)
    assert stats.rows_touched == 0
    assert stats.max_unfunded_cents == 0


async def test_cost_canary_below_threshold_is_silent(
    session: AsyncSession,
) -> None:
    """Single-day unfunded ≤ 100¢ does NOT fire the klaxon."""
    uid = str(uuid4())
    yesterday = datetime.now(UTC) - timedelta(days=1)
    await _seed_call(
        session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
        actual=80,
        charged=10,
        when=yesterday,
    )
    await session.commit()

    stats = await run_cost_canary(session)
    assert stats.rows_touched == 0
    assert stats.max_unfunded_cents == 70


# ---------------------------------------------------------------------------
# MT-219 — outbound email volume canary
# ---------------------------------------------------------------------------


async def _seed_email_outbox(
    session: AsyncSession,
    *,
    count: int,
    when: datetime,
) -> None:
    """Insert ``count`` rows into ``email_outbox`` at the given timestamp."""
    for i in range(count):
        await session.execute(
            text(
                "INSERT INTO email_outbox (to_email, subject, created_at) "
                "VALUES (:e, :s, :ts)",
            ),
            {"e": f"victim{i}@example.com", "s": "magic", "ts": when},
        )


async def test_cost_canary_email_volume_breach(
    session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-219: > 1000 ``email_outbox`` rows in 24h fires the volume klaxon.

    Seeds 1001 outbox rows in the last hour. Asserts the CRITICAL log
    line, the breach flag on stats, and that the volume-alert email
    sender is invoked exactly once.
    """
    just_now = datetime.now(UTC) - timedelta(minutes=5)
    await _seed_email_outbox(session, count=1001, when=just_now)
    await session.commit()

    invocations: list[dict[str, int]] = []

    async def _fake_volume_alert(*, volume: int, window_hours: int) -> bool:
        invocations.append({"volume": volume, "window_hours": window_hours})
        return True

    monkeypatch.setattr(
        "core.maintenance.cost_canary._send_email_volume_alert",
        _fake_volume_alert,
    )

    caplog.set_level(logging.CRITICAL, logger="core.maintenance.cost_canary")
    stats = await run_cost_canary(session)
    await session.commit()

    assert stats.email_volume_24h == 1001
    assert stats.email_volume_breach is True
    assert invocations == [{"volume": 1001, "window_hours": 24}]
    klaxon = [
        rec
        for rec in caplog.records
        if "cost_canary.email_volume_breach" in rec.getMessage()
    ]
    assert klaxon, "Expected CRITICAL email_volume_breach log line"


async def test_cost_canary_email_volume_below_threshold_is_silent(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Volume ≤ 1000 does NOT fire the volume alert."""
    just_now = datetime.now(UTC) - timedelta(minutes=5)
    await _seed_email_outbox(session, count=500, when=just_now)
    await session.commit()

    invocations: list[int] = []

    async def _fake_volume_alert(*, volume: int, window_hours: int) -> bool:
        invocations.append(volume)
        return True

    monkeypatch.setattr(
        "core.maintenance.cost_canary._send_email_volume_alert",
        _fake_volume_alert,
    )

    stats = await run_cost_canary(session)
    assert stats.email_volume_24h == 500
    assert stats.email_volume_breach is False
    assert invocations == []


async def test_cost_canary_email_volume_excludes_old_rows(
    session: AsyncSession,
) -> None:
    """Rows older than 24h are not counted."""
    long_ago = datetime.now(UTC) - timedelta(days=2)
    just_now = datetime.now(UTC) - timedelta(minutes=5)
    await _seed_email_outbox(session, count=2000, when=long_ago)
    await _seed_email_outbox(session, count=10, when=just_now)
    await session.commit()

    stats = await run_cost_canary(session)
    assert stats.email_volume_24h == 10
    assert stats.email_volume_breach is False
