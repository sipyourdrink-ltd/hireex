"""MT-550 — donor-reuse short-circuit must NOT decrement the wallet.

The wallet wrapper :func:`core.scoring.with_quote.score_and_persist_with_wallet`
inspects the ``origin`` returned by :func:`score_and_persist`. When it
starts with ``"copied_from_user_"`` the LLM thunk was skipped — the
wrapper must:

* return ``receipt = None`` (no consume_call invoked);
* leave the wallet ledger untouched;
* mark the L3 pre-row ``'orphaned'`` so the cost canary doesn't flag it.

This unit test stubs out :func:`score_and_persist` so we can drive the
wrapper deterministically without a live Postgres / OR client.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.scoring.per_user import ScorePayload


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """SQLite session with the minimum schema the wrapper touches."""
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
                " model TEXT NOT NULL,"
                " cost_cents_actual INTEGER,"
                " cost_cents_charged INTEGER,"
                " tier_min TEXT,"
                " status TEXT NOT NULL DEFAULT 'completed',"
                " or_generation_id TEXT,"
                " job_id INTEGER,"
                " created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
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
        await conn.execute(
            text(
                "CREATE TABLE job_scores ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id TEXT NOT NULL,"
                " job_id INTEGER NOT NULL,"
                " match_score REAL,"
                " unified_score REAL,"
                " score_origin TEXT,"
                " score_origin_similarity REAL,"
                " model_used TEXT,"
                " prompt_tokens INTEGER,"
                " completion_tokens INTEGER,"
                " cost_cents_actual INTEGER,"
                " cost_cents_charged INTEGER"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed_pro_user(
    session: AsyncSession,
    *,
    balance: int = 1000,
) -> UUID:
    uid = uuid4()
    await session.execute(
        text(
            "INSERT INTO users (id, plan, wallet_balance_cents) "
            "VALUES (:id, 'pro', :b)",
        ),
        {"id": str(uid), "b": balance},
    )
    await session.commit()
    return uid


def _make_payload(unified: float = 65.0) -> ScorePayload:
    return ScorePayload(
        match_score=80,
        unified_score=unified,
        role_fit=8.0,
    )


async def test_donor_origin_skips_consume_call(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ``score_and_persist`` returns a donor origin, ``consume_call``
    must NOT fire and ``receipt`` is ``None``."""
    from core.scoring import with_quote as wq

    uid = await _seed_pro_user(session, balance=1000)
    donor_origin = f"copied_from_user_{uuid4()}"

    fake_persist = AsyncMock(return_value=(_make_payload(), donor_origin))
    consume_spy = AsyncMock()

    monkeypatch.setattr(wq, "score_and_persist", fake_persist)
    monkeypatch.setattr(wq._wallet, "consume_call", consume_spy)

    _payload, origin, receipt = await wq.score_and_persist_with_wallet(
        session=session,
        user_id=uid,
        job_id=42,
        plan="pro",
        threshold=0.99,
        shadow=False,
        model="anthropic/claude-haiku-4.5",
        llm_call=AsyncMock(return_value=_make_payload()),
    )
    await session.commit()

    assert origin == donor_origin
    assert receipt is None, (
        "donor short-circuit must return receipt=None — the LLM was skipped"
    )
    consume_spy.assert_not_awaited()

    # Wallet stays at the seeded balance.
    bal = (
        await session.execute(
            text("SELECT wallet_balance_cents FROM users WHERE id = :i"),
            {"i": str(uid)},
        )
    ).scalar()
    assert int(bal) == 1000


async def test_llm_origin_does_decrement(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The LLM path (``origin = 'llm'``) still calls ``consume_call``.

    Locks down the symmetric expectation: the donor branch is the only
    one that skips the wallet — the LLM path retains the pre-MT-550
    consume contract.
    """
    from core.scoring import with_quote as wq

    uid = await _seed_pro_user(session, balance=1000)

    fake_persist = AsyncMock(return_value=(_make_payload(), "llm"))
    consume_spy = AsyncMock(
        return_value=type(
            "_Receipt",
            (),
            {
                "actual_cents": 10,
                "charged_cents": 10,
                "ledger_id": 1,
                "balance_after_cents": 990,
            },
        )(),
    )

    monkeypatch.setattr(wq, "score_and_persist", fake_persist)
    monkeypatch.setattr(wq._wallet, "consume_call", consume_spy)

    _payload, origin, receipt = await wq.score_and_persist_with_wallet(
        session=session,
        user_id=uid,
        job_id=42,
        plan="pro",
        threshold=0.99,
        shadow=False,
        model="anthropic/claude-haiku-4.5",
        llm_call=AsyncMock(return_value=_make_payload()),
    )
    await session.commit()

    assert origin == "llm"
    assert receipt is not None
    consume_spy.assert_awaited_once()
