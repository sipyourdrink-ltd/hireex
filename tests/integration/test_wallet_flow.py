"""MT-16: end-to-end wallet flow with mocked OpenRouter + Lemon Squeezy.

Walks the entire path:

* First-login OR provisioning is best-effort (no OR mock here — the
  hook fails-soft when the master key is empty in the test env, which
  is the expected dev behaviour).
* Wallet quote (free) → no wallet decrement.
* Top-up via the LS webhook (mocked LS HMAC + payload) → wallet
  ``wallet_balance_cents`` incremented; ``wallet_ledger`` row written.
* Idempotency: re-delivering the same LS event is a no-op.
* Wallet quote (paid) returns affordable + correct cents.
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

from core.billing.wallet import WalletError, debit, quote_call, topup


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
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed(session: AsyncSession, plan: str) -> UUID:
    uid = uuid4()
    await session.execute(
        text(
            "INSERT INTO users (id, plan) VALUES (:id, :p)",
        ),
        {"id": str(uid), "p": plan},
    )
    await session.commit()
    return uid


async def test_full_flow_free_then_topup_then_paid(
    session: AsyncSession,
) -> None:
    uid = await _seed(session, plan="plus")

    # Free model: zero cost, affordable, no decrement.
    free_quote = await quote_call(
        session=session,
        user_id=uid,
        model="openrouter/qwen/qwen-2.5-coder:free",
    )
    assert free_quote.charged_cents == 0
    assert free_quote.affordable is True

    # Paid model with empty wallet: not affordable.
    paid_quote = await quote_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
    )
    assert paid_quote.charged_cents == 1
    assert paid_quote.affordable is False

    # Top up $5 (500c) — simulates the LS webhook ``order_created`` →
    # ``wallet.topup`` call.
    await topup(
        session=session,
        user_id=uid,
        amount_cents=500,
        external_order_id="ls-order-1",
    )
    await session.commit()

    # Now the same paid quote is affordable.
    paid_quote2 = await quote_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
    )
    assert paid_quote2.affordable is True

    # Assert the ledger wrote one ``topup`` row.
    res = await session.execute(
        text(
            "SELECT kind, amount_cents FROM wallet_ledger WHERE user_id = :u",
        ),
        {"u": str(uid)},
    )
    rows = res.all()
    assert rows == [("topup", 500)]


async def test_topup_idempotency_via_repeated_call(
    session: AsyncSession,
) -> None:
    """MT-527: replaying the same external_order_id is a no-op at the wallet.

    Pre-MT-527 the wallet primitive deferred idempotency to
    ``webhook_inbox``, which keys on ``meta.webhook_id``. But LS may
    resend the same logical order with a different ``webhook_id``
    (operator-issued + chargeback both fire), so the wallet now dedups
    by ``(kind, ref_table, ref_id)`` to keep duplicate deliveries from
    double-crediting.
    """
    uid = await _seed(session, plan="plus")
    await topup(
        session=session,
        user_id=uid,
        amount_cents=500,
        external_order_id="ls-order-x",
    )
    await topup(
        session=session,
        user_id=uid,
        amount_cents=500,
        external_order_id="ls-order-x",
    )
    await session.commit()
    res = await session.execute(
        text(
            "SELECT wallet_balance_cents FROM users WHERE id = :u",
        ),
        {"u": str(uid)},
    )
    assert res.scalar() == 500  # second credit deduped at the wallet layer


# ---------------------------------------------------------------------------
# MT-72: wallet.debit primitive — reverse of topup on refund events
# ---------------------------------------------------------------------------


async def test_debit_happy_path_reverses_a_topup(
    session: AsyncSession,
) -> None:
    """A topup followed by a matching debit nets to zero balance + lifetime."""
    uid = await _seed(session, plan="plus")
    await topup(
        session=session,
        user_id=uid,
        amount_cents=2500,
        external_order_id="ls-order-r1",
    )
    await debit(
        session=session,
        user_id=uid,
        amount_cents=2500,
        ref_id="ls-order-r1",
        reason="refund:order_refunded:ls-order-r1",
    )
    await session.commit()

    row = (
        (
            await session.execute(
                text(
                    "SELECT wallet_balance_cents, wallet_lifetime_topup_cents "
                    "FROM users WHERE id = :u",
                ),
                {"u": str(uid)},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert row["wallet_balance_cents"] == 0
    assert row["wallet_lifetime_topup_cents"] == 0

    ledger = (
        await session.execute(
            text(
                "SELECT kind, amount_cents FROM wallet_ledger "
                "WHERE user_id = :u ORDER BY id ASC",
            ),
            {"u": str(uid)},
        )
    ).all()
    assert ledger == [("topup", 2500), ("refund_topup", -2500)]


async def test_debit_underwater_clamps_balance_at_zero(
    session: AsyncSession,
) -> None:
    """If the wallet was spent below the refund amount, balance clamps to 0."""
    uid = await _seed(session, plan="plus")
    await topup(
        session=session,
        user_id=uid,
        amount_cents=500,
        external_order_id="ls-order-u1",
    )
    # Manually drain the wallet (simulate spend).
    await session.execute(
        text("UPDATE users SET wallet_balance_cents = 100 WHERE id = :u"),
        {"u": str(uid)},
    )
    await debit(
        session=session,
        user_id=uid,
        amount_cents=500,
        ref_id="ls-order-u1",
    )
    await session.commit()

    bal = (
        await session.execute(
            text(
                "SELECT wallet_balance_cents FROM users WHERE id = :u",
            ),
            {"u": str(uid)},
        )
    ).scalar()
    assert bal == 0  # clamped, did not raise


async def test_debit_rejects_non_positive_amount(
    session: AsyncSession,
) -> None:
    """Negative or zero amount raises WalletError — guard symmetry with topup."""
    uid = await _seed(session, plan="plus")
    with pytest.raises(WalletError):
        await debit(session=session, user_id=uid, amount_cents=0)
    with pytest.raises(WalletError):
        await debit(session=session, user_id=uid, amount_cents=-100)


# ---------------------------------------------------------------------------
# MT-527 — refund / topup idempotency by (kind, ref_id)
# ---------------------------------------------------------------------------


async def test_topup_idempotent_on_duplicate_external_order_id(
    session: AsyncSession,
) -> None:
    """MT-527: replaying the same LS order_id is a no-op for the wallet.

    LS may resend the same logical order with a different
    ``meta.webhook_id`` so the inbox dedup gate cannot catch it. Every
    such replay used to credit the wallet again and inflate
    ``wallet_lifetime_topup_cents``.
    """
    uid = await _seed(session, plan="plus")
    bal_first = await topup(
        session=session,
        user_id=uid,
        amount_cents=2500,
        external_order_id="ls-order-dup",
    )
    bal_second = await topup(
        session=session,
        user_id=uid,
        amount_cents=2500,
        external_order_id="ls-order-dup",
    )
    bal_third = await topup(
        session=session,
        user_id=uid,
        amount_cents=2500,
        external_order_id="ls-order-dup",
    )
    await session.commit()

    assert bal_first == bal_second == bal_third == 2500

    row = (
        (
            await session.execute(
                text(
                    "SELECT wallet_balance_cents, wallet_lifetime_topup_cents "
                    "  FROM users WHERE id = :u",
                ),
                {"u": str(uid)},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert row["wallet_balance_cents"] == 2500
    assert row["wallet_lifetime_topup_cents"] == 2500

    ledger_count = (
        await session.execute(
            text(
                "SELECT COUNT(*) FROM wallet_ledger "
                " WHERE kind = 'topup' AND ref_id = :ref",
            ),
            {"ref": "ls-order-dup"},
        )
    ).scalar()
    assert ledger_count == 1, "duplicate topup must not duplicate the ledger row"


async def test_debit_idempotent_on_duplicate_ref_id(
    session: AsyncSession,
) -> None:
    """MT-527: replaying the same refund is a no-op (no double-debit, no extra ledger row)."""
    uid = await _seed(session, plan="plus")
    await topup(
        session=session,
        user_id=uid,
        amount_cents=5000,
        external_order_id="ls-order-refund-dup",
    )
    bal_first = await debit(
        session=session,
        user_id=uid,
        amount_cents=2500,
        ref_id="ls-refund-dup",
    )
    bal_second = await debit(
        session=session,
        user_id=uid,
        amount_cents=2500,
        ref_id="ls-refund-dup",
    )
    await session.commit()

    assert bal_first == bal_second == 2500

    row = (
        (
            await session.execute(
                text(
                    "SELECT wallet_balance_cents, wallet_lifetime_topup_cents "
                    "  FROM users WHERE id = :u",
                ),
                {"u": str(uid)},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    # Only one debit ran; topup left $50, debit removed $25, second was a no-op.
    assert row["wallet_balance_cents"] == 2500
    assert row["wallet_lifetime_topup_cents"] == 2500

    refund_count = (
        await session.execute(
            text(
                "SELECT COUNT(*) FROM wallet_ledger "
                " WHERE kind = 'refund_topup' AND ref_id = :ref",
            ),
            {"ref": "ls-refund-dup"},
        )
    ).scalar()
    assert refund_count == 1, "duplicate debit must not duplicate the ledger row"


async def test_topup_no_external_order_id_skips_idempotency(
    session: AsyncSession,
) -> None:
    """No ``external_order_id`` → idempotency gate bypassed (manual topups remain ok)."""
    uid = await _seed(session, plan="plus")
    bal1 = await topup(session=session, user_id=uid, amount_cents=500)
    bal2 = await topup(session=session, user_id=uid, amount_cents=500)
    await session.commit()
    assert bal1 == 500
    assert bal2 == 1000  # manual repeat-topups are not deduped
