"""MT-13 + MT-16 — monthly_credit_refill increments credit with rollover cap.

In-memory sqlite + the minimum ``users`` schema needed by the
``monthly_credit`` job. Asserts:

* users whose ``monthly_credit_resets_at`` is in the past are refilled;
* ``pro_taster_quota_used_in_cycle`` is reset to 0 on refill;
* ``monthly_credit_resets_at`` is advanced 30 days into the future;
* users not yet due are untouched;
* MT-886: ``monthly_credit_cents`` is INCREMENTED by the plan grant
  (unused credit rolls over), capped at 3× the plan allowance;
* a ``wallet_ledger`` row of kind ``monthly_credit_refill`` is written
  per refilled user (boundary test).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.maintenance.monthly_credit import run_monthly_credit_refill


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE users ("
                " id TEXT PRIMARY KEY,"
                " plan TEXT NOT NULL,"
                " pro_taster_quota_used_in_cycle INTEGER NOT NULL DEFAULT 0,"
                " monthly_credit_resets_at TIMESTAMP,"
                " wallet_balance_cents INTEGER NOT NULL DEFAULT 0,"
                " monthly_credit_cents INTEGER NOT NULL DEFAULT 0"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE wallet_ledger ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id TEXT NOT NULL,"
                " kind TEXT NOT NULL,"
                " amount_cents INTEGER NOT NULL,"
                " balance_after_cents INTEGER NOT NULL,"
                " ref_table TEXT,"
                " ref_id TEXT,"
                " note TEXT,"
                " created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


def _to_naive(value: datetime | str | None) -> datetime | None:
    """Normalise sqlite ``TIMESTAMP`` returns (str or datetime) to naive UTC.

    sqlite stamps tz-aware values as ``YYYY-MM-DD HH:MM:SS+00:00`` strings
    on column read-back; postgres returns a ``datetime``. Tests compare
    against naive expected datetimes, so flatten both shapes here.
    """
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if value.tzinfo is not None:
        value = value.replace(tzinfo=None)
    return value


async def _insert_user(
    session: AsyncSession,
    *,
    user_id: str,
    plan: str,
    resets_at: datetime | None,
    quota_used: int = 0,
    wallet_cents: int = 0,
    monthly_cents: int = 0,
) -> None:
    await session.execute(
        text(
            "INSERT INTO users "
            "(id, plan, monthly_credit_resets_at, "
            " pro_taster_quota_used_in_cycle, wallet_balance_cents, "
            " monthly_credit_cents) "
            "VALUES (:id, :p, :r, :q, :w, :m)",
        ),
        {
            "id": user_id,
            "p": plan,
            "r": resets_at,
            "q": quota_used,
            "w": wallet_cents,
            "m": monthly_cents,
        },
    )


async def test_refill_resets_quota_and_advances_window(
    session: AsyncSession,
) -> None:
    """A Plus user past their reset date is refilled and their quota cleared."""
    now = datetime.now(UTC)
    await _insert_user(
        session,
        user_id="alice",
        plan="plus",
        resets_at=now - timedelta(days=1),
        quota_used=7,
        wallet_cents=100,
        monthly_cents=12,  # leftover credit; gets replaced (use-it-or-lose-it)
    )
    await session.commit()

    stats = await run_monthly_credit_refill(session, now=now)
    await session.commit()

    assert not stats.skipped
    assert stats.rows_touched == 1

    res = await session.execute(
        text(
            "SELECT pro_taster_quota_used_in_cycle, monthly_credit_resets_at,"
            " wallet_balance_cents, monthly_credit_cents "
            "FROM users WHERE id='alice'",
        ),
    )
    row = res.first()
    assert row is not None
    assert row[0] == 0  # quota reset.
    # ``monthly_credit_resets_at`` advanced ~30d.
    assert row[1] is not None
    # Wallet untouched.
    assert row[2] == 100
    # MT-886: unused 12c rolls over — 12 + 500 = 512.
    assert row[3] == 512


async def test_user_not_due_left_alone(session: AsyncSession) -> None:
    """A user whose reset is in the future is not touched."""
    now = datetime.now(UTC)
    await _insert_user(
        session,
        user_id="bob",
        plan="plus",
        resets_at=now + timedelta(days=10),
        quota_used=3,
        wallet_cents=0,
        monthly_cents=300,
    )
    await session.commit()

    stats = await run_monthly_credit_refill(session, now=now)
    await session.commit()

    assert stats.rows_touched == 0
    res = await session.execute(
        text(
            "SELECT pro_taster_quota_used_in_cycle, monthly_credit_cents "
            "FROM users WHERE id='bob'",
        ),
    )
    row = res.first()
    assert row is not None
    assert row[0] == 3  # untouched
    assert row[1] == 300  # untouched


async def test_no_ledger_row_when_update_skipped_for_malformed_reset(
    session: AsyncSession,
) -> None:
    """MT-572: a malformed reset_at must NOT mint a ledger row.

    Pre-fix the ledger insert iterated every SELECT row, including ones
    whose ``old_reset`` parse failed and whose UPDATE was ``continue``-d.
    The user's cycle clock never advanced, so the SELECT picked the row
    up every cron tick and inserted another ledger row — the books
    inflated forever while the wallet never got credited.

    Plant a tz-aware row past the cutoff so the SELECT picks it up,
    then mutate the column in-DB to a bad ISO string so the per-row
    parser raises ``ValueError``. Assert: zero ledger rows, no UPDATE.
    """
    now = datetime.now(UTC)
    await _insert_user(
        session,
        user_id="bad-reset-user",
        plan="plus",
        resets_at=now - timedelta(days=1),
        quota_used=0,
        wallet_cents=200,
        monthly_cents=0,
    )
    # Stomp a malformed string in place — sqlite stores TIMESTAMP as
    # text, so this round-trips back as a string the parser cannot
    # ``fromisoformat``.
    await session.execute(
        text(
            "UPDATE users "
            "   SET monthly_credit_resets_at = '0001-99-99 not-a-time' "
            " WHERE id = 'bad-reset-user'",
        ),
    )
    await session.commit()

    stats = await run_monthly_credit_refill(session, now=now)
    await session.commit()

    assert stats.rows_touched == 0
    # No ledger row was written for the malformed user.
    rows = (
        await session.execute(
            text(
                "SELECT count(*) FROM wallet_ledger WHERE user_id = 'bad-reset-user'",
            ),
        )
    ).scalar()
    assert rows == 0
    # And the malformed value was NOT silently overwritten — the
    # operator can spot it in-DB and fix it manually.
    raw = (
        await session.execute(
            text(
                "SELECT monthly_credit_resets_at FROM users WHERE id = "
                "'bad-reset-user'",
            ),
        )
    ).scalar()
    assert raw == "0001-99-99 not-a-time"


async def test_skip_when_column_missing() -> None:
    """When ``monthly_credit_resets_at`` doesn't exist, the job is a no-op."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text("CREATE TABLE users (id TEXT PRIMARY KEY, plan TEXT)"),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        stats = await run_monthly_credit_refill(s)

    assert stats.skipped is True
    assert stats.rows_touched == 0
    await engine.dispose()


async def test_next_reset_anchored_on_old_reset_no_drift(
    session: AsyncSession,
) -> None:
    """MT-75: ``next_reset = old_reset + 30d``, NOT ``eval_now + 30d``.

    The cron fires hourly at minute :05 — using ``eval_now`` compounded
    cron jitter into the cycle clock and silently shaved minutes off
    every refill window. Anchoring on each row's prior ``old_reset``
    keeps the cycle cadence exact across many cycles regardless of the
    cron's wall-clock drift.
    """
    eval_now = datetime(2026, 1, 2, 3, 33, tzinfo=UTC)
    old_reset = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)
    await _insert_user(
        session,
        user_id="anchor",
        plan="plus",
        resets_at=old_reset,
        wallet_cents=0,
    )
    await session.commit()

    await run_monthly_credit_refill(session, now=eval_now)
    await session.commit()

    res = await session.execute(
        text("SELECT monthly_credit_resets_at FROM users WHERE id='anchor'"),
    )
    new_reset = res.scalar()
    expected = (old_reset + timedelta(days=30)).replace(tzinfo=None)
    actual = _to_naive(new_reset)
    assert actual == expected, (
        f"Expected next_reset = {expected} (old_reset + 30d), "
        f"got {actual} (would suggest eval_now + 30d drift)."
    )


async def test_long_cron_outage_resets_to_now(
    session: AsyncSession,
) -> None:
    """MT-75: a >2-cycle cron outage skips catch-up; re-anchor on now."""
    eval_now = datetime(2026, 6, 1, 0, 0, tzinfo=UTC)
    # Old reset 90 days ago — way past the 2-cycle catch-up window.
    old_reset = eval_now - timedelta(days=90)
    await _insert_user(
        session,
        user_id="late",
        plan="plus",
        resets_at=old_reset,
        wallet_cents=0,
    )
    await session.commit()

    await run_monthly_credit_refill(session, now=eval_now)
    await session.commit()

    res = await session.execute(
        text("SELECT monthly_credit_resets_at FROM users WHERE id='late'"),
    )
    new_reset = res.scalar()
    actual = _to_naive(new_reset)
    expected = (eval_now + timedelta(days=30)).replace(tzinfo=None)
    assert actual == expected


async def test_ledger_row_written_per_refill(session: AsyncSession) -> None:
    """Each refilled user gets a ``monthly_credit_refill`` ledger row."""
    now = datetime.now(UTC)
    await _insert_user(
        session,
        user_id="alice",
        plan="plus",
        resets_at=now - timedelta(days=1),
        wallet_cents=200,
    )
    await _insert_user(
        session,
        user_id="dave",
        plan="pro",
        resets_at=now - timedelta(days=2),
        wallet_cents=0,
    )
    await session.commit()

    await run_monthly_credit_refill(session, now=now)
    await session.commit()

    res = await session.execute(
        text(
            "SELECT user_id, kind, amount_cents, balance_after_cents "
            "FROM wallet_ledger ORDER BY user_id",
        ),
    )
    rows = res.all()
    assert len(rows) == 2
    by_uid = {r[0]: r for r in rows}
    assert by_uid["alice"][1] == "monthly_credit_refill"
    assert by_uid["alice"][2] == 500  # plus grant (started at 0, so actual_added=500)
    # balance_after = wallet (200) + new_mc (500) = 700
    assert by_uid["alice"][3] == 700
    assert by_uid["dave"][2] == 2500  # pro grant (started at 0, so actual_added=2500)
    assert by_uid["dave"][3] == 2500


# ---------------------------------------------------------------------------
# MT-528 — taster preservation + capped catch-up across missed cycles
# ---------------------------------------------------------------------------


async def test_one_cycle_lag_back_fills_two_cycles_credits(
    session: AsyncSession,
) -> None:
    """MT-528: a 35d lag (one missed cycle) credits 2× allowance, capped.

    The user paid for two cycles but the cron only fires once. We
    catch up by setting ``monthly_credit_cents`` to ``2 × allowance``
    and bumping ``monthly_credit_resets_at`` by 60d so the next refill
    lands on the right cadence.
    """
    eval_now = datetime(2026, 6, 5, 12, 0, tzinfo=UTC)
    old_reset = eval_now - timedelta(days=35)  # one missed cycle.
    await _insert_user(
        session,
        user_id="lag1",
        plan="plus",
        resets_at=old_reset,
        quota_used=20,
        wallet_cents=0,
    )
    await session.commit()

    await run_monthly_credit_refill(session, now=eval_now)
    await session.commit()

    res = await session.execute(
        text(
            "SELECT pro_taster_quota_used_in_cycle, monthly_credit_cents,"
            "       monthly_credit_resets_at "
            "  FROM users WHERE id='lag1'",
        ),
    )
    row = res.first()
    assert row is not None
    # Taster preserved: lag > 1 cycle keeps the decay cliff biting.
    assert row[0] == 20
    # Catch-up: 2× the Plus allowance (500c) == 1000c.
    assert row[1] == 1000
    # next reset = old_reset + 60d (two cycles fast-forwarded together).
    actual_next = _to_naive(row[2])
    expected_next = (old_reset + timedelta(days=60)).replace(tzinfo=None)
    assert actual_next == expected_next


async def test_lag_capped_at_two_cycles_for_long_outage(
    session: AsyncSession,
) -> None:
    """MT-528: a 65d lag credits at most 2 cycles, not 3+.

    The cap bounds the make-good so a long cron outage cannot mint
    arbitrarily large credit. (Operator can issue manual top-ups for
    longer gaps via wallet.topup.)
    """
    eval_now = datetime(2026, 6, 5, 12, 0, tzinfo=UTC)
    # 65d lag is in the catch-up window (≤2 cycles == 60d). The +5
    # over the boundary tests the floor-divide guarding the cap.
    old_reset = eval_now - timedelta(days=65)
    await _insert_user(
        session,
        user_id="lag2",
        plan="plus",
        resets_at=old_reset,
        quota_used=10,
        wallet_cents=0,
    )
    await session.commit()

    await run_monthly_credit_refill(session, now=eval_now)
    await session.commit()

    res = await session.execute(
        text(
            "SELECT pro_taster_quota_used_in_cycle, monthly_credit_cents "
            "  FROM users WHERE id='lag2'",
        ),
    )
    row = res.first()
    assert row is not None
    assert row[0] == 10  # taster preserved
    assert row[1] == 1000  # capped at 2× plus allowance


async def test_long_outage_re_anchors_and_caps_credit(
    session: AsyncSession,
) -> None:
    """MT-528: a 120d outage re-anchors next_reset on now AND caps credit.

    Combines the MT-75 long-outage re-anchor with the MT-528 capped
    make-good. The taster counter survives so the user does not get
    a free cycle-1 reset.
    """
    eval_now = datetime(2026, 6, 5, 12, 0, tzinfo=UTC)
    old_reset = eval_now - timedelta(days=120)
    await _insert_user(
        session,
        user_id="lag3",
        plan="plus",
        resets_at=old_reset,
        quota_used=15,
        wallet_cents=0,
    )
    await session.commit()

    await run_monthly_credit_refill(session, now=eval_now)
    await session.commit()

    res = await session.execute(
        text(
            "SELECT pro_taster_quota_used_in_cycle, monthly_credit_cents,"
            "       monthly_credit_resets_at "
            "  FROM users WHERE id='lag3'",
        ),
    )
    row = res.first()
    assert row is not None
    assert row[0] == 15  # preserved
    assert row[1] == 1000  # capped 2×
    # Re-anchor → next reset is eval_now + 30d (MT-75 long-outage path).
    actual_next = _to_naive(row[2])
    expected_next = (eval_now + timedelta(days=30)).replace(tzinfo=None)
    assert actual_next == expected_next


async def test_on_time_refill_zeros_taster_and_grants_one_cycle(
    session: AsyncSession,
) -> None:
    """MT-528: lag <= 1 cycle keeps the historical behaviour.

    The taster counter zeros and the credit is exactly one cycle's
    worth; only multi-cycle lag triggers preservation + catch-up.
    """
    eval_now = datetime(2026, 6, 5, 12, 0, tzinfo=UTC)
    old_reset = eval_now - timedelta(days=2)  # just past a clean cycle.
    await _insert_user(
        session,
        user_id="ontime",
        plan="plus",
        resets_at=old_reset,
        quota_used=4,
        wallet_cents=0,
    )
    await session.commit()

    await run_monthly_credit_refill(session, now=eval_now)
    await session.commit()

    res = await session.execute(
        text(
            "SELECT pro_taster_quota_used_in_cycle, monthly_credit_cents "
            "  FROM users WHERE id='ontime'",
        ),
    )
    row = res.first()
    assert row is not None
    assert row[0] == 0  # zeroed on a clean cycle
    assert row[1] == 500  # exactly one cycle of credit


# ---------------------------------------------------------------------------
# MT-886 — rollover + cap tests
# ---------------------------------------------------------------------------


async def test_unused_credit_rolls_over(session: AsyncSession) -> None:
    """MT-886: unused monthly_credit_cents carries forward to next cycle."""
    now = datetime.now(UTC)
    await _insert_user(
        session,
        user_id="rollover",
        plan="plus",
        resets_at=now - timedelta(days=1),
        wallet_cents=0,
        monthly_cents=420,  # $4.20 unused
    )
    await session.commit()

    await run_monthly_credit_refill(session, now=now)
    await session.commit()

    res = await session.execute(
        text("SELECT monthly_credit_cents FROM users WHERE id='rollover'"),
    )
    row = res.first()
    assert row is not None
    # 420 unused + 500 grant = 920
    assert row[0] == 920


async def test_rollover_cap_prevents_indefinite_accumulation(
    session: AsyncSession,
) -> None:
    """MT-886: credit cannot exceed 3× the plan grant (1500c for Plus)."""
    now = datetime.now(UTC)
    await _insert_user(
        session,
        user_id="capped",
        plan="plus",
        resets_at=now - timedelta(days=1),
        wallet_cents=0,
        monthly_cents=1400,  # already near the 1500c cap
    )
    await session.commit()

    await run_monthly_credit_refill(session, now=now)
    await session.commit()

    res = await session.execute(
        text("SELECT monthly_credit_cents FROM users WHERE id='capped'"),
    )
    row = res.first()
    assert row is not None
    # 1400 + 500 would be 1900, but cap is 1500
    assert row[0] == 1500


async def test_rollover_cap_ledger_records_actual_added(
    session: AsyncSession,
) -> None:
    """MT-886: ledger amount_cents reflects actual grant added, not full grant."""
    now = datetime.now(UTC)
    await _insert_user(
        session,
        user_id="capledger",
        plan="plus",
        resets_at=now - timedelta(days=1),
        wallet_cents=100,
        monthly_cents=1400,  # near cap
    )
    await session.commit()

    await run_monthly_credit_refill(session, now=now)
    await session.commit()

    res = await session.execute(
        text(
            "SELECT amount_cents, balance_after_cents "
            "FROM wallet_ledger WHERE user_id='capledger'",
        ),
    )
    row = res.first()
    assert row is not None
    # Only 100c was actually added (1400 → 1500, cap hit)
    assert row[0] == 100
    # balance_after = wallet (100) + new_mc (1500) = 1600
    assert row[1] == 1600


async def test_fully_capped_user_gets_no_ledger_row(
    session: AsyncSession,
) -> None:
    """MT-886: a user already at the cap gets 0 added — no ledger noise."""
    now = datetime.now(UTC)
    await _insert_user(
        session,
        user_id="fullcap",
        plan="plus",
        resets_at=now - timedelta(days=1),
        wallet_cents=0,
        monthly_cents=1500,  # exactly at cap
    )
    await session.commit()

    await run_monthly_credit_refill(session, now=now)
    await session.commit()

    count = (
        await session.execute(
            text("SELECT count(*) FROM wallet_ledger WHERE user_id='fullcap'"),
        )
    ).scalar()
    # actual_added == 0 → no ledger row written
    assert count == 0

    mc = (
        await session.execute(
            text("SELECT monthly_credit_cents FROM users WHERE id='fullcap'"),
        )
    ).scalar()
    assert mc == 1500  # unchanged
