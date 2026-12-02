"""MT-893: env-tunable cost-canary thresholds + cumulative breach.

Pre-fix the canary's daily threshold was a hardcoded 100¢ module
constant; a 50¢/day slow drip lived under the radar. MT-893 wires the
cap into :class:`core.config.BillingSettings` (env-tunable) and adds a
cumulative 7-day breach check that fires even when no single day
crossed the daily threshold.

Coverage:

* ``test_cost_canary_threshold_env_tunable`` — daily breach is read
  from ``BillingSettings.cost_canary_threshold_cents`` so a 60¢ delta
  fires when the cap is lowered to 50¢ (and stays silent at the legacy
  100¢ default).
* ``test_cost_canary_cumulative_breach_fires_under_daily_cap`` — five
  days x 80¢ unfunded each (= 400¢) stays silent under the 100¢ daily
  cap; lowering the cumulative cap to 200¢ fires the cumulative klaxon
  even though no single day breached the daily threshold.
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

from core.maintenance.cost_canary import run_cost_canary


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """Minimal in-memory schema mirroring the live tables the canary reads."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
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


async def _seed(
    session: AsyncSession,
    *,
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
            "u": str(uuid4()),
            "m": "anthropic/claude-haiku-4.5",
            "a": int(actual),
            "c": int(charged),
            "ts": when,
        },
    )


async def test_cost_canary_threshold_env_tunable(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A 60¢ delta is silent at default 100¢ but fires when cap drops to 50¢."""
    yesterday = datetime.now(UTC) - timedelta(days=1)
    await _seed(session, actual=60, charged=0, when=yesterday)
    await session.commit()

    # Default cap (100¢) — 60¢ delta should NOT fire the per-day breach.
    caplog.set_level(logging.CRITICAL, logger="core.maintenance.cost_canary")
    stats = await run_cost_canary(session)
    assert stats.rows_touched == 0
    assert stats.max_unfunded_cents == 60
    klaxon = [
        r
        for r in caplog.records
        if "cost_canary.unfunded_breach" in r.getMessage()
    ]
    assert not klaxon

    # Lower the daily cap to 50¢ via the live BillingSettings — same data,
    # different posture should now trip the alarm.
    caplog.clear()
    monkeypatch.setattr(
        "core.maintenance.cost_canary._resolve_thresholds",
        lambda: (50, 500),
    )
    stats = await run_cost_canary(session)
    assert stats.rows_touched == 1
    klaxon = [
        r
        for r in caplog.records
        if "cost_canary.unfunded_breach" in r.getMessage()
    ]
    assert klaxon, "Expected per-day breach klaxon at lowered 50¢ cap"


async def test_cost_canary_cumulative_breach_fires_under_daily_cap(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Five days x 80¢ each = 400¢ cumulative; fires when cumulative cap is 200¢.

    No single day exceeds the 100¢ daily cap — the legacy per-day-only
    canary stayed silent on this exact pattern. The cumulative check
    surfaces the slow drip.
    """
    now = datetime.now(UTC)
    for offset in range(1, 6):
        await _seed(
            session,
            actual=80,
            charged=0,
            when=now - timedelta(days=offset),
        )
    await session.commit()

    # Cumulative threshold dropped to 200¢; daily stays at 100¢.
    monkeypatch.setattr(
        "core.maintenance.cost_canary._resolve_thresholds",
        lambda: (100, 200),
    )

    captured: dict[str, object] = {}

    async def _fake_send(
        *,
        breach_days,
        max_unfunded,
        cumulative_breach: bool = False,
        cumulative_unfunded_cents: int = 0,
        **_kw,
    ) -> bool:
        captured["cumulative_breach"] = cumulative_breach
        captured["cumulative_unfunded"] = cumulative_unfunded_cents
        captured["per_day_breaches"] = len(breach_days)
        return True

    monkeypatch.setattr(
        "core.maintenance.cost_canary._send_resend_email",
        _fake_send,
    )

    caplog.set_level(logging.CRITICAL, logger="core.maintenance.cost_canary")
    stats = await run_cost_canary(session)

    assert stats.rows_touched == 0, (
        "no single day breaches the daily 100¢ cap — only cumulative"
    )
    assert stats.cumulative_breach is True
    assert stats.cumulative_unfunded_cents == 5 * 80
    cumulative_log = [
        r
        for r in caplog.records
        if "cost_canary.cumulative_breach" in r.getMessage()
    ]
    assert cumulative_log, (
        "Expected CRITICAL cumulative-breach log line; "
        f"got {[r.getMessage() for r in caplog.records]}"
    )
    assert captured["cumulative_breach"] is True
    assert captured["per_day_breaches"] == 0
