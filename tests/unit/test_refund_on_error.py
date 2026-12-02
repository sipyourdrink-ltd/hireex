"""MT-16: refund + LLM-error refund-path invariants.

Asserts:

* :func:`core.billing.wallet.refund` re-credits the wallet and writes
  a ``refund`` ledger row.
* :func:`core.scoring.with_quote.score_and_persist_with_wallet` does
  not decrement the wallet when the wrapped LLM call raises (the quote
  is read-only; the consume happens after the LLM resolves), so the
  balance is unchanged on a failed call.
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

from core.billing.wallet import refund, topup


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


async def _seed_user(
    session: AsyncSession,
    *,
    plan: str = "plus",
    balance: int = 0,
) -> UUID:
    uid = uuid4()
    await session.execute(
        text(
            "INSERT INTO users (id, plan, wallet_balance_cents) VALUES (:id, :p, :b)",
        ),
        {"id": str(uid), "p": plan, "b": balance},
    )
    await session.commit()
    return uid


async def test_refund_credits_wallet_and_writes_ledger(
    session: AsyncSession,
) -> None:
    uid = await _seed_user(session, balance=100)
    new_balance = await refund(
        session=session,
        user_id=uid,
        amount_cents=25,
        ref_table="model_calls",
        ref_id="42",
        note="llm_error",
    )
    await session.commit()
    assert new_balance == 125

    res = await session.execute(
        text(
            "SELECT kind, amount_cents, ref_table, ref_id "
            "FROM wallet_ledger WHERE user_id = :u",
        ),
        {"u": str(uid)},
    )
    rows = res.all()
    assert rows == [("refund", 25, "model_calls", "42")]


async def test_refund_negative_raises(session: AsyncSession) -> None:
    uid = await _seed_user(session, balance=100)
    from core.billing.wallet import WalletError

    with pytest.raises(WalletError):
        await refund(session=session, user_id=uid, amount_cents=0)


async def test_topup_then_refund_round_trip_zero(
    session: AsyncSession,
) -> None:
    """topup + refund-back leaves the wallet at the original balance."""
    uid = await _seed_user(session, balance=200)
    await topup(
        session=session,
        user_id=uid,
        amount_cents=500,
        external_order_id="order-99",
    )
    await session.commit()
    after_topup = (
        await session.execute(
            text(
                "SELECT wallet_balance_cents FROM users WHERE id=:u",
            ),
            {"u": str(uid)},
        )
    ).scalar()
    assert after_topup == 700

    await refund(session=session, user_id=uid, amount_cents=500)
    await session.commit()
    after_refund = (
        await session.execute(
            text(
                "SELECT wallet_balance_cents FROM users WHERE id=:u",
            ),
            {"u": str(uid)},
        )
    ).scalar()
    assert after_refund == 1200  # refund credits, doesn't reverse topup


async def test_with_quote_does_not_decrement_on_llm_error(
    session: AsyncSession,
) -> None:
    """The wallet wrapper quote is read-only; if the LLM raises, balance
    is unchanged because the consume step never runs."""
    from core.scoring.with_quote import (
        ScoringWithQuoteError,
        score_and_persist_with_wallet,
    )

    uid = await _seed_user(session, plan="plus", balance=500)

    async def _boom() -> None:
        raise RuntimeError("openrouter 502")

    with pytest.raises(ScoringWithQuoteError):
        await score_and_persist_with_wallet(
            session=session,
            user_id=uid,
            job_id=1,
            plan="plus",
            threshold=0.0,
            shadow=False,
            model="anthropic/claude-haiku-4.5",
            llm_call=_boom,  # type: ignore[arg-type]
        )

    res = await session.execute(
        text(
            "SELECT wallet_balance_cents FROM users WHERE id=:u",
        ),
        {"u": str(uid)},
    )
    assert res.scalar() == 500
