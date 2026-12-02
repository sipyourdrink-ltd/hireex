"""MT-23 L3 — strict Free × paid invariant tests.

Two scenarios from the ticket §"Defence-in-depth invariant tests":

* test 1 — ``quote_call('free user', 'claude-haiku-4.5')`` raises
  :class:`PlanGated` (= 402 at the route layer) and writes NO
  ``model_calls`` row even when ``write_pre_row=True``. The Free × paid
  rule is structural; wallet balance is irrelevant.

* The pre-row write happens for paid + Plus + affordable calls
  (regression: ``write_pre_row=False`` keeps ``quote_call`` pure-read).

The tests reuse the in-memory sqlite fixture pattern from
``test_wallet_atomic.py`` so the imports + schema stay consistent.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.billing.wallet import (
    PlanGated,
    quote_call,
)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE users ("
                " id TEXT PRIMARY KEY,"
                " plan TEXT NOT NULL,"
                " wallet_balance_cents INTEGER NOT NULL DEFAULT 0,"
                " wallet_lifetime_topup_cents INTEGER NOT NULL DEFAULT 0,"
                " monthly_credit_cents INTEGER NOT NULL DEFAULT 0,"
                " monthly_credit_resets_at TIMESTAMP,"
                " pro_taster_quota_used_in_cycle INTEGER NOT NULL DEFAULT 0,"
                " openrouter_key_hash TEXT,"
                " plan_started_at TIMESTAMP"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE model_calls ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id TEXT NOT NULL,"
                " job_id INTEGER,"
                " model TEXT NOT NULL,"
                " prompt_tokens INTEGER,"
                " completion_tokens INTEGER,"
                " cost_cents_actual INTEGER NOT NULL DEFAULT 0,"
                " cost_cents_charged INTEGER NOT NULL DEFAULT 0,"
                " or_generation_id TEXT,"
                " tier_min TEXT,"
                " status TEXT NOT NULL DEFAULT 'completed',"
                " created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed_user(
    session: AsyncSession,
    *,
    plan: str = "free",
    balance: int = 0,
    monthly: int = 0,
) -> UUID:
    uid = uuid4()
    await session.execute(
        text(
            "INSERT INTO users "
            "(id, plan, wallet_balance_cents, monthly_credit_cents, "
            " pro_taster_quota_used_in_cycle) "
            "VALUES (:id, :p, :b, :m, 0)",
        ),
        {"id": str(uid), "p": plan, "b": balance, "m": monthly},
    )
    await session.commit()
    return uid


async def test_free_user_with_50_wallet_cannot_quote_paid(
    session: AsyncSession,
) -> None:
    """T-1: Free × paid raises PlanGated even with $50 wallet — no DB row."""
    uid = await _seed_user(session, plan="free", balance=5000, monthly=0)

    with pytest.raises(PlanGated):
        await quote_call(
            session=session,
            user_id=uid,
            model="anthropic/claude-haiku-4.5",
            write_pre_row=True,  # Even when asked to pre-row, no row lands.
        )

    # No model_calls row was written — the gate fires before the
    # authorising INSERT path.
    rows = (
        await session.execute(
            text("SELECT count(*) FROM model_calls WHERE user_id=:u"),
            {"u": str(uid)},
        )
    ).scalar() or 0
    assert int(rows) == 0


async def test_plus_user_paid_call_writes_authorising_pre_row(
    session: AsyncSession,
) -> None:
    """Pre-row contract: paid + plan-clean + affordable → authorising row."""
    uid = await _seed_user(session, plan="plus", balance=500, monthly=0)
    quote = await quote_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
        write_pre_row=True,
    )
    assert quote.affordable is True
    assert quote.authorising_call_id is not None
    assert quote.authorising_call_id > 0

    row = (
        await session.execute(
            text(
                "SELECT status, cost_cents_charged FROM model_calls WHERE id=:i",
            ),
            {"i": quote.authorising_call_id},
        )
    ).first()
    assert row is not None
    assert row[0] == "authorising"
    assert int(row[1]) == 1


async def test_plus_user_paid_call_unaffordable_skips_pre_row(
    session: AsyncSession,
) -> None:
    """Unaffordable quote does not write a pre-row (we never reach L4)."""
    uid = await _seed_user(session, plan="plus", balance=0, monthly=0)
    quote = await quote_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
        write_pre_row=True,
    )
    assert quote.affordable is False
    assert quote.authorising_call_id is None
    rows = (
        await session.execute(
            text("SELECT count(*) FROM model_calls WHERE user_id=:u"),
            {"u": str(uid)},
        )
    ).scalar() or 0
    assert int(rows) == 0


async def test_quote_without_write_pre_row_stays_pure_read(
    session: AsyncSession,
) -> None:
    """Default ``write_pre_row=False`` preserves the legacy pure-read shape."""
    uid = await _seed_user(session, plan="plus", balance=500, monthly=0)
    quote = await quote_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
    )
    assert quote.affordable is True
    assert quote.authorising_call_id is None

    rows = (
        await session.execute(
            text("SELECT count(*) FROM model_calls WHERE user_id=:u"),
            {"u": str(uid)},
        )
    ).scalar() or 0
    assert int(rows) == 0
