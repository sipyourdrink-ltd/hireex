"""MT-888: low-balance gate for the payment-grace banner.

Pre-MT-888 a Plus / Pro user whose wallet + monthly_credit drained
to zero hit ``InsufficientFunds`` per row in the scoring flow with
no UI breadcrumb — the user saw a generic "scoring failed" toast
and silently bounced. The fix surfaces the wallet-empty state via
:func:`core.billing.wallet.is_wallet_empty_for_paid` (read by both
the backend log and the front-end banner gate) and writes a
CRITICAL log line on every InsufficientFunds raise so the cost-
canary dashboard sees the silent batch.

These tests cover the gate helper + the new log line on the
:func:`consume_call` path.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import logging
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.billing.wallet import (
    InsufficientFunds,
    consume_call,
    is_wallet_empty_for_paid,
)

# ---------------------------------------------------------------------------
# is_wallet_empty_for_paid — pure-function gate
# ---------------------------------------------------------------------------


def test_is_wallet_empty_for_paid_free_user_never_triggers() -> None:
    """Free users hit a plan-gated 402 long before wallet matters; the
    banner stays quiet for them."""
    assert is_wallet_empty_for_paid(
        plan="free",
        wallet_balance_cents=0,
        monthly_credit_cents=0,
    ) is False


def test_is_wallet_empty_for_paid_plus_with_zero_balance_triggers() -> None:
    """Plus user with no spendable cents triggers the banner gate."""
    assert is_wallet_empty_for_paid(
        plan="plus",
        wallet_balance_cents=0,
        monthly_credit_cents=0,
    ) is True


def test_is_wallet_empty_for_paid_pro_with_zero_balance_triggers() -> None:
    """Pro users get the same surface — paid-tier scoring is the
    operator's primary upsell hook."""
    assert is_wallet_empty_for_paid(
        plan="pro",
        wallet_balance_cents=0,
        monthly_credit_cents=0,
    ) is True


def test_is_wallet_empty_for_paid_plus_with_remaining_credit_silent() -> None:
    """A Plus user with a non-zero monthly credit can still complete
    the next paid call; suppress the topup nag."""
    assert is_wallet_empty_for_paid(
        plan="plus",
        wallet_balance_cents=0,
        monthly_credit_cents=240,
    ) is False


def test_is_wallet_empty_for_paid_plus_with_wallet_topup_silent() -> None:
    """A Plus user who topped up but has no monthly credit (cycle
    rolled, refill cron lagged) still has spendable cents — no nag.
    """
    assert is_wallet_empty_for_paid(
        plan="plus",
        wallet_balance_cents=500,
        monthly_credit_cents=0,
    ) is False


def test_is_wallet_empty_for_paid_handles_none_inputs() -> None:
    """An older /auth/me payload missing the wallet fields must not
    false-positive — defaults to ``not empty`` so the WalletDrawer's
    explicit topup CTA stays the surface."""
    assert is_wallet_empty_for_paid(
        plan=None,
        wallet_balance_cents=None,
        monthly_credit_cents=None,
    ) is False


def test_is_wallet_empty_for_paid_unknown_plan_silent() -> None:
    """Defensive — an unknown plan slug (legacy enum value) does not
    trip the gate; only ``plus`` / ``pro`` do."""
    assert is_wallet_empty_for_paid(
        plan="enterprise",
        wallet_balance_cents=0,
        monthly_credit_cents=0,
    ) is False


# ---------------------------------------------------------------------------
# consume_call — CRITICAL log on InsufficientFunds
# ---------------------------------------------------------------------------


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """In-memory sqlite session matching the wallet schema fixtures."""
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
                " status TEXT,"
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


async def _seed_user(
    session: AsyncSession,
    *,
    plan: str = "plus",
    balance: int = 0,
    monthly: int = 0,
) -> UUID:
    uid = uuid4()
    await session.execute(
        text(
            "INSERT INTO users "
            "(id, plan, wallet_balance_cents, monthly_credit_cents) "
            "VALUES (:id, :p, :b, :m)",
        ),
        {"id": str(uid), "p": plan, "b": balance, "m": monthly},
    )
    await session.commit()
    return uid


async def test_insufficient_funds_emits_critical_log(
    session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """MT-888: the InsufficientFunds path emits a CRITICAL log line
    so the cost-canary dashboard / Resend page can alert the operator
    before more rows in the batch silently fail."""
    uid = await _seed_user(session, plan="plus", balance=0, monthly=0)

    with (
        caplog.at_level(logging.CRITICAL, logger="core.billing.wallet"),
        pytest.raises(InsufficientFunds),
    ):
        await consume_call(
            session=session,
            user_id=uid,
            model="anthropic/claude-haiku-4.5",
            prompt_tokens=10,
            completion_tokens=20,
            or_generation_id=None,
            job_id=None,
        )

    matched = [
        r
        for r in caplog.records
        if r.levelno == logging.CRITICAL
        and "wallet.insufficient_funds.batch_silent" in r.message
    ]
    assert matched, "expected one CRITICAL wallet.insufficient_funds log line"
    record = matched[0]
    # ``user_id=...`` and ``model=anthropic/claude-haiku-4.5`` must
    # appear so the operator can pivot from the dashboard alert
    # straight into the offending user row.
    assert str(uid) in record.message
    assert "claude-haiku-4.5" in record.message


async def test_consume_call_no_critical_log_when_funds_present(
    session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The CRITICAL line MUST NOT fire on the happy path — it's a
    klaxon, not a heartbeat."""
    uid = await _seed_user(session, plan="plus", balance=100, monthly=0)
    with caplog.at_level(logging.CRITICAL, logger="core.billing.wallet"):
        receipt = await consume_call(
            session=session,
            user_id=uid,
            model="anthropic/claude-haiku-4.5",
            prompt_tokens=10,
            completion_tokens=20,
            or_generation_id=None,
            job_id=None,
        )
    assert receipt.charged_cents == 1
    matched = [
        r
        for r in caplog.records
        if r.levelno == logging.CRITICAL
        and "wallet.insufficient_funds.batch_silent" in r.message
    ]
    assert not matched, "happy path must not page the operator"
