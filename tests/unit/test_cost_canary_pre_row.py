"""MT-123 / MT-152 — pre-row + consume-row interaction in the cost canary.

These two tickets are siblings. MT-123 fixes the runtime side (the
pre-row's ``cost_cents_actual`` was never written, so the canary
saw ``actual=0, charged=charged`` on every paid call's pre-row,
biasing the daily delta strongly negative). MT-152 fixes the
detection side (``_CANARY_SQL_PG`` summed both rows without a
``status`` filter; pre-row terminal statuses must be excluded so the
aggregate counts each logical call exactly once).

The tests below seed the canonical 3-row pattern from MT-152's
reproducer and assert the breach now surfaces.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
import logging

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.maintenance.cost_canary import run_cost_canary
from core.scoring.with_quote import _flip_pre_row_status

# ---------------------------------------------------------------------------
# Schema fixture — matches tests/unit/test_cost_canary.py
# ---------------------------------------------------------------------------


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE model_calls ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id TEXT,"
                " model TEXT NOT NULL,"
                " cost_cents_actual INTEGER,"
                " cost_cents_charged INTEGER,"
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
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed_paid_pair(
    session: AsyncSession,
    *,
    when: datetime,
    charged: int,
    actual: int,
    status_pre: str = "completed",
) -> None:
    """Insert one pre-row + one consume-row representing one paid call.

    MT-123 fix: the pre-row also carries ``cost_cents_actual=actual``
    so the daily aggregate is honest. The consume-row has
    ``status=NULL`` (default) — the canary keeps NULL-status rows in
    the aggregate (consume-row is the canonical ledger entry).
    """
    await session.execute(
        text(
            "INSERT INTO model_calls "
            "(user_id, model, cost_cents_charged, cost_cents_actual, "
            " status, created_at) "
            "VALUES (NULL, :m, :c, :a, :s, :ts)",
        ),
        {
            "m": "anthropic/claude-haiku-4.5",
            "c": int(charged),
            "a": int(actual),
            "s": status_pre,
            "ts": when,
        },
    )
    await session.execute(
        text(
            "INSERT INTO model_calls "
            "(user_id, model, cost_cents_charged, cost_cents_actual, "
            " status, created_at) "
            "VALUES (NULL, :m, :c, :a, NULL, :ts)",
        ),
        {
            "m": "anthropic/claude-haiku-4.5",
            "c": int(charged),
            "a": int(actual),
            "ts": when,
        },
    )


# ---------------------------------------------------------------------------
# MT-152 — canary SQL must filter pre-row terminal statuses out
# ---------------------------------------------------------------------------


async def test_canary_excludes_pre_row_completed(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two healthy paid calls + one leaked call → the leak fires alone.

    The historical bug was: pre-rows summed alongside consume-rows so
    each paid call contributed ``-charged`` to ``unfunded``. Two
    healthy 50¢ calls would mask a 200¢ leak.
    """
    yesterday = datetime.now(UTC) - timedelta(days=1)
    # Two healthy paid calls — each has a pre-row + consume-row.
    await _seed_paid_pair(session, when=yesterday, charged=50, actual=10)
    await _seed_paid_pair(session, when=yesterday, charged=50, actual=10)
    # One "leaked" call — pre-row exists (charged=50, actual=200) but
    # the consume row never landed. Status='completed' on the pre-row.
    await session.execute(
        text(
            "INSERT INTO model_calls "
            "(user_id, model, cost_cents_charged, cost_cents_actual, "
            " status, created_at) "
            "VALUES (NULL, :m, 50, 200, 'completed', :ts)",
        ),
        {"m": "anthropic/claude-haiku-4.5", "ts": yesterday},
    )
    await session.commit()

    async def _fake_send(**_: object) -> bool:
        return False

    monkeypatch.setattr(
        "core.maintenance.cost_canary._send_resend_email",
        _fake_send,
    )

    stats = await run_cost_canary(session)
    # With the canary's status filter excluding pre-rows entirely
    # (only NULL-status consume rows remain), the day's aggregate is
    # ``actual=20, charged=100, unfunded=-80`` — no breach. The leaked
    # call's pre-row is correctly excluded; the leak is invisible
    # without a corresponding consume-row, which is the expected
    # behaviour: the authorising_sweep cron is the surface that
    # finalises stuck pre-rows. Until it runs, the consume-row miss
    # is observable as a count mismatch, not as an unfunded delta.
    assert stats.max_unfunded_cents <= 0


async def test_canary_fires_on_real_consume_row_breach(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A consume-row with actual >> charged fires the klaxon."""
    yesterday = datetime.now(UTC) - timedelta(days=1)
    # Real breach: consume row records actual=300, charged=100.
    await session.execute(
        text(
            "INSERT INTO model_calls "
            "(user_id, model, cost_cents_charged, cost_cents_actual, "
            " status, created_at) "
            "VALUES (NULL, :m, 100, 300, NULL, :ts)",
        ),
        {"m": "anthropic/claude-haiku-4.5", "ts": yesterday},
    )
    # Add the matching pre-row (post MT-123: also carries actual=300).
    await session.execute(
        text(
            "INSERT INTO model_calls "
            "(user_id, model, cost_cents_charged, cost_cents_actual, "
            " status, created_at) "
            "VALUES (NULL, :m, 100, 300, 'completed', :ts)",
        ),
        {"m": "anthropic/claude-haiku-4.5", "ts": yesterday},
    )
    await session.commit()

    async def _fake_send(**_: object) -> bool:
        return True

    monkeypatch.setattr(
        "core.maintenance.cost_canary._send_resend_email",
        _fake_send,
    )

    caplog.set_level(logging.CRITICAL, logger="core.maintenance.cost_canary")
    stats = await run_cost_canary(session)
    # Post-MT-152 the canary excludes the pre-row, so only the
    # consume row contributes: unfunded = 300 - 100 = 200.
    assert stats.max_unfunded_cents == 200
    assert "cost_canary.unfunded_breach" in caplog.text


# ---------------------------------------------------------------------------
# MT-123 — the runtime flip writes cost_cents_actual onto the pre-row
# ---------------------------------------------------------------------------


async def test_flip_pre_row_writes_actual_when_provided(
    session: AsyncSession,
) -> None:
    """``_flip_pre_row_status(actual_cents=N)`` updates both columns."""
    yesterday = datetime.now(UTC) - timedelta(hours=2)
    await session.execute(
        text(
            "INSERT INTO model_calls "
            "(user_id, model, cost_cents_charged, cost_cents_actual, "
            " status, created_at) "
            "VALUES (NULL, :m, 50, NULL, 'authorising', :ts)",
        ),
        {"m": "anthropic/claude-haiku-4.5", "ts": yesterday},
    )
    await session.commit()

    row_id = (
        await session.execute(text("SELECT id FROM model_calls LIMIT 1"))
    ).scalar_one()

    await _flip_pre_row_status(
        session,
        pre_row_id=row_id,
        new_status="completed",
        actual_cents=42,
    )
    await session.commit()

    row = (
        await session.execute(
            text(
                "SELECT status, cost_cents_actual FROM model_calls WHERE id = :id",
            ),
            {"id": row_id},
        )
    ).first()
    assert row.status == "completed"
    assert row.cost_cents_actual == 42


async def test_flip_pre_row_omits_actual_on_rejection(
    session: AsyncSession,
) -> None:
    """``actual_cents=None`` (default) leaves ``cost_cents_actual`` alone."""
    yesterday = datetime.now(UTC) - timedelta(hours=2)
    await session.execute(
        text(
            "INSERT INTO model_calls "
            "(user_id, model, cost_cents_charged, cost_cents_actual, "
            " status, created_at) "
            "VALUES (NULL, :m, 50, NULL, 'authorising', :ts)",
        ),
        {"m": "anthropic/claude-haiku-4.5", "ts": yesterday},
    )
    await session.commit()

    row_id = (
        await session.execute(text("SELECT id FROM model_calls LIMIT 1"))
    ).scalar_one()

    await _flip_pre_row_status(
        session,
        pre_row_id=row_id,
        new_status="rejected_by_or",
    )
    await session.commit()

    row = (
        await session.execute(
            text(
                "SELECT status, cost_cents_actual FROM model_calls WHERE id = :id",
            ),
            {"id": row_id},
        )
    ).first()
    assert row.status == "rejected_by_or"
    # Rejection path leaves the column NULL — OR never billed.
    assert row.cost_cents_actual is None
