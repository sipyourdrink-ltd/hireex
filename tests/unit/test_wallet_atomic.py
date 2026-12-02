"""MT-16: wallet atomicity + accounting invariants.

Uses an in-memory sqlite database with a minimal schema — enough to
exercise :func:`core.billing.wallet.quote_call` and
:func:`core.billing.wallet.consume_call`. Sqlite lacks ``SELECT ... FOR
UPDATE``; the wallet helper falls through to a plain SELECT so the
test still validates the math (decrement order, ledger rows,
cost_cents_charged accounting).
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
    InsufficientFunds,
    PlanCapExceeded,
    PlanGated,
    consume_call,
    quote_call,
    topup,
)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """In-memory sqlite session with the wallet schema bootstrapped."""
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
    pro_used: int = 0,
) -> UUID:
    uid = uuid4()
    await session.execute(
        text(
            "INSERT INTO users "
            "(id, plan, wallet_balance_cents, monthly_credit_cents,"
            " pro_taster_quota_used_in_cycle) "
            "VALUES (:id, :p, :b, :m, :u)",
        ),
        {"id": str(uid), "p": plan, "b": balance, "m": monthly, "u": pro_used},
    )
    await session.commit()
    return uid


async def test_quote_free_model_zero_charged(session: AsyncSession) -> None:
    uid = await _seed_user(session, plan="free", balance=0)
    quote = await quote_call(
        session=session,
        user_id=uid,
        model="inclusionai/ling-2.6-flash:free",
    )
    assert quote.charged_cents == 0
    assert quote.affordable is True


async def test_quote_paid_model_below_balance_unaffordable(
    session: AsyncSession,
) -> None:
    uid = await _seed_user(session, plan="plus", balance=0, monthly=0)
    quote = await quote_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
    )
    assert quote.charged_cents == 1
    assert quote.affordable is False


async def test_quote_blocks_pro_for_free_user(session: AsyncSession) -> None:
    uid = await _seed_user(session, plan="free", balance=10_000)
    with pytest.raises(PlanGated):
        await quote_call(
            session=session,
            user_id=uid,
            model="anthropic/claude-sonnet-4.6",
        )


async def test_pro_taster_quota_blocks_after_10(session: AsyncSession) -> None:
    """Plus user at the cycle-1 quota cannot quote another Pro call.

    MT-74: enforcement reads the canonical
    ``users.pro_taster_quota_used_in_cycle`` counter (which the refill
    cron resets) — not the legacy ``model_calls`` row count which never
    reset and silently re-bit users on every cycle. Cycle-1 default
    quota is 30 (per ``BillingSettings.plus_pro_taster_decay``).
    """
    uid = await _seed_user(session, plan="plus", balance=10_000, pro_used=30)
    with pytest.raises(PlanCapExceeded):
        await quote_call(
            session=session,
            user_id=uid,
            model="anthropic/claude-sonnet-4.6",
        )


async def test_pro_taster_counter_resets_admit_new_call(
    session: AsyncSession,
) -> None:
    """MT-74: after the refill cron zeroes the counter the user is admitted.

    Stale ``model_calls`` rows from the prior cycle MUST NOT bite — the
    enforcement is counter-based, not row-count based.
    """
    uid = await _seed_user(session, plan="plus", balance=10_000, pro_used=0)
    # Plant stale rows from a prior cycle to prove they no longer drive
    # the enforcement decision.
    for _ in range(50):
        await session.execute(
            text(
                "INSERT INTO model_calls "
                "(user_id, model, cost_cents_charged, tier_min) "
                "VALUES (:uid, 'anthropic/claude-sonnet-4.6', 2, 'pro')",
            ),
            {"uid": str(uid)},
        )
    await session.commit()
    quote = await quote_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-sonnet-4.6",
    )
    assert quote.affordable is True
    assert quote.tier_min == "pro"


async def test_consume_decrements_monthly_credit_first(
    session: AsyncSession,
) -> None:
    uid = await _seed_user(session, plan="plus", balance=100, monthly=50)
    receipt = await consume_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
        prompt_tokens=10,
        completion_tokens=20,
        or_generation_id=None,
        job_id=None,
    )
    await session.commit()
    # 1¢ charge — comes off monthly credit first.
    assert receipt.charged_cents == 1
    assert receipt.monthly_credit_after_cents == 49
    assert receipt.balance_after_cents == 100


async def test_consume_falls_through_to_balance_when_credit_zero(
    session: AsyncSession,
) -> None:
    uid = await _seed_user(session, plan="plus", balance=10, monthly=0)
    receipt = await consume_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
        prompt_tokens=None,
        completion_tokens=None,
        or_generation_id=None,
        job_id=None,
    )
    await session.commit()
    assert receipt.charged_cents == 1
    assert receipt.balance_after_cents == 9


async def test_consume_records_fractional_rack_actual_as_at_least_1c(
    session: AsyncSession,
) -> None:
    """MT-78: paid-rack rates are sub-cent floats (Sonnet 0.45¢).

    Pre-fix the fallback used ``int(round(...))`` which floored every
    sub-cent rack to 0, polluting ``cost_cents_actual`` with structural
    zeros that masked real margin and silenced the cost canary. The fix
    routes the fallback through ``round_cents_up`` so the audit row
    carries at least 1¢ for any non-zero rack.
    """
    uid = await _seed_user(session, plan="plus", balance=10_000)
    await consume_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-sonnet-4.6",
        prompt_tokens=None,
        completion_tokens=None,
        # No gen_id → fallback path through ``round_cents_up`` fires.
        or_generation_id=None,
        job_id=None,
    )
    await session.commit()
    res = await session.execute(
        text(
            "SELECT cost_cents_actual FROM model_calls WHERE user_id = :u",
        ),
        {"u": str(uid)},
    )
    actual = int(res.scalar() or 0)
    assert actual >= 1, "Sub-cent rack rate must round UP to at least 1¢, not down to 0"


async def test_consume_debits_actual_when_above_catalog_floor(
    session: AsyncSession,
) -> None:
    """MT-560: ``charged_cents_per_call`` is a FLOOR, not a ceiling.

    Large-payload calls (auto-profile, settings, extract) can cost the
    OR-reported ``cost_cents_actual`` 5-50x the typical scoring shape.
    Pre-fix the ledger still debited the static catalog cents, leaking
    the delta into the cost canary's ``unfunded`` aggregate forever.
    Post-fix the debit equals ``max(catalog_floor, actual)`` so the
    canary delta is zero in the happy path and the wallet stays honest.
    """
    uid = await _seed_user(session, plan="pro", balance=10_000)
    receipt = await consume_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-sonnet-4.6",  # catalog floor = 2¢
        prompt_tokens=4000,
        completion_tokens=1000,
        or_generation_id="gen-large",
        job_id=None,
        cost_cents_actual=50,  # 50¢ for a 4000-token call
    )
    await session.commit()

    # Wallet was debited the actual cost, not the static 2¢ floor.
    assert receipt.charged_cents == 50
    assert receipt.actual_cents == 50
    assert receipt.balance_after_cents == 9_950

    # The ledger row reflects the actual debit so the canary delta
    # nets to zero (sum(actual) - sum(charged) = 0 on a happy call).
    res = await session.execute(
        text(
            "SELECT amount_cents, balance_after_cents FROM wallet_ledger "
            "WHERE user_id = :u",
        ),
        {"u": str(uid)},
    )
    rows = res.all()
    assert rows == [(-50, 9_950)]

    # ``model_calls`` audit row carries the full debit too.
    res = await session.execute(
        text(
            "SELECT cost_cents_actual, cost_cents_charged FROM model_calls "
            "WHERE user_id = :u",
        ),
        {"u": str(uid)},
    )
    row = res.first()
    assert row == (50, 50)


async def test_consume_holds_floor_when_actual_below_catalog(
    session: AsyncSession,
) -> None:
    """MT-560: actual < floor → wallet still bills the catalog floor.

    Tiny calls that round below the floor still earn the floor — the
    catalog defends our minimum-margin contract. Only the floor → actual
    gap closes; the floor → 0 case is excluded by the ``max`` clamp.
    """
    uid = await _seed_user(session, plan="plus", balance=100)
    receipt = await consume_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",  # catalog floor = 1¢
        prompt_tokens=10,
        completion_tokens=5,
        or_generation_id="gen-tiny",
        job_id=None,
        cost_cents_actual=0,
    )
    await session.commit()
    assert receipt.charged_cents == 1
    assert receipt.balance_after_cents == 99


async def test_consume_writes_ledger_row(session: AsyncSession) -> None:
    uid = await _seed_user(session, plan="plus", balance=100)
    await consume_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-haiku-4.5",
        prompt_tokens=None,
        completion_tokens=None,
        or_generation_id="gen-xyz",
        job_id=None,
    )
    await session.commit()
    res = await session.execute(
        text(
            "SELECT kind, amount_cents, balance_after_cents "
            "FROM wallet_ledger WHERE user_id = :u",
        ),
        {"u": str(uid)},
    )
    rows = res.all()
    assert len(rows) == 1
    assert rows[0][0] == "spend"
    assert rows[0][1] == -1


async def test_consume_insufficient_funds_raises(
    session: AsyncSession,
) -> None:
    uid = await _seed_user(session, plan="plus", balance=0, monthly=0)
    with pytest.raises(InsufficientFunds):
        await consume_call(
            session=session,
            user_id=uid,
            model="anthropic/claude-haiku-4.5",
            prompt_tokens=None,
            completion_tokens=None,
            or_generation_id=None,
            job_id=None,
        )


async def test_topup_increments_balance_and_lifetime(
    session: AsyncSession,
) -> None:
    uid = await _seed_user(session, plan="free", balance=200)
    new_balance = await topup(
        session=session,
        user_id=uid,
        amount_cents=500,
        external_order_id="order-1",
    )
    await session.commit()
    assert new_balance == 700
    res = await session.execute(
        text(
            "SELECT wallet_lifetime_topup_cents FROM users WHERE id=:u",
        ),
        {"u": str(uid)},
    )
    assert res.scalar() == 500
    res = await session.execute(
        text(
            "SELECT kind, amount_cents FROM wallet_ledger WHERE user_id=:u",
        ),
        {"u": str(uid)},
    )
    rows = res.all()
    assert rows == [("topup", 500)]


async def test_pro_taster_counter_increments_on_consume(
    session: AsyncSession,
) -> None:
    """MT-74 + MT-121: Plus Pro call bumps the counter via quote_call.

    Production path is :func:`score_and_persist_with_wallet`, which
    calls ``quote_call(write_pre_row=True)`` first (atomically
    increments) and then ``consume_call``. Direct ``consume_call``
    callers no longer re-bump (would double-count).
    """
    uid = await _seed_user(session, plan="plus", balance=10_000)
    await quote_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-sonnet-4.6",
        write_pre_row=True,
    )
    await consume_call(
        session=session,
        user_id=uid,
        model="anthropic/claude-sonnet-4.6",
        prompt_tokens=None,
        completion_tokens=None,
        or_generation_id=None,
        job_id=None,
    )
    await session.commit()
    res = await session.execute(
        text(
            "SELECT pro_taster_quota_used_in_cycle FROM users WHERE id=:u",
        ),
        {"u": str(uid)},
    )
    assert res.scalar() == 1


def test_resolve_taster_quota_returns_cycle_one_for_now() -> None:
    """MT-73: ``plan_started_at = now()`` returns ``decay[0]`` (30).

    Pre-fix the LS handler stamped ``plan_started_at = renews_at`` (≈
    now+30d for a fresh monthly sub), making ``elapsed_days = -30`` and
    ``cycle_index = -30 // 30 == -1``, which Python resolves as
    ``decay[-1] == decay[2] == 10`` (the cycle-3 cliff). Post-fix a
    brand-new Plus user gets the intended cycle-1 cap (30).
    """
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from core.billing.wallet import _resolve_taster_quota

    cfg = SimpleNamespace(plus_pro_taster_decay=(30, 20, 10))
    assert _resolve_taster_quota(cfg, datetime.now(UTC)) == 30


def test_resolve_taster_quota_decay_progression() -> None:
    """MT-73: cycle index grows monotonically across the decay tuple."""
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from core.billing.wallet import _resolve_taster_quota

    cfg = SimpleNamespace(plus_pro_taster_decay=(30, 20, 10))
    now = datetime.now(UTC)
    assert _resolve_taster_quota(cfg, now - timedelta(days=5)) == 30
    assert _resolve_taster_quota(cfg, now - timedelta(days=35)) == 20
    assert _resolve_taster_quota(cfg, now - timedelta(days=120)) == 10
