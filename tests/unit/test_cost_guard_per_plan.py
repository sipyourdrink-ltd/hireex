"""MT-23 — invariants for ``compute_user_or_limit`` and ``sync_user_or_limit``.

Covers the test-matrix called out in the ticket §"Defence-in-depth
invariant tests", with the 2026-04-25 amendment to the Free row:
OR rejects every call (including ``:free`` slugs at $0/call) on a
$0-limit sub-key, so Free now collapses to a symbolic $1 floor (100¢)
regardless of wallet/monthly. The wallet pre-quote at L3 still binds
Free × paid-model attempts to ``insufficient_credit``, so the floor
is purely a "let OR's API not 403 on $0" workaround.

* T-2 (was: Free × $50 → 0¢) — Free × $50 → 100¢ structural floor.
* T-3 — plan upgrade syncs OR limit (positive cents).
* T-4 — plan downgrade to Free patches OR limit to $0.01.

Plus a handful of guard-rail rows for the plan ceilings + the cache
mirroring contract. No real OR HTTP calls — :func:`set_user_limit` is
patched on the cost-guard module.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.billing.cost_guard import (
    PLAN_LIMIT_CEILING_CENTS,
    compute_user_or_limit,
    sync_user_or_limit,
)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """In-memory sqlite session with the minimum users schema."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE users ("
                " id TEXT PRIMARY KEY,"
                " plan TEXT NOT NULL,"
                " wallet_balance_cents INTEGER NOT NULL DEFAULT 0,"
                " monthly_credit_cents INTEGER NOT NULL DEFAULT 0,"
                " openrouter_key_hash TEXT,"
                " openrouter_limit_cents INTEGER NOT NULL DEFAULT 0"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


def _user(
    *,
    plan: str = "free",
    wallet: int = 0,
    monthly: int = 0,
    key_hash: str | None = None,
    user_id: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=user_id or str(uuid4()),
        plan=plan,
        wallet_balance_cents=wallet,
        monthly_credit_cents=monthly,
        openrouter_key_hash=key_hash,
    )


# --------------------------------------------------------------------------
# compute_user_or_limit — pure-Python invariants.
# --------------------------------------------------------------------------


def test_free_user_with_50_wallet_returns_floor() -> None:
    """T-2: Free × $50 wallet → 100¢ floor (OR rejects on $0 limit)."""
    user = _user(plan="free", wallet=5000, monthly=0)
    assert compute_user_or_limit(user) == 100


def test_free_user_with_monthly_credit_still_returns_floor() -> None:
    """Free plan stays pinned at the $1 floor regardless of monthly."""
    user = _user(plan="free", wallet=0, monthly=10000)
    assert compute_user_or_limit(user) == 100


def test_plus_user_returns_wallet_plus_monthly_capped_at_5000() -> None:
    """Plus ceiling = 5000¢ ($50)."""
    user = _user(plan="plus", wallet=300, monthly=500)
    assert compute_user_or_limit(user) == 800

    flush = _user(plan="plus", wallet=99999, monthly=99999)
    assert compute_user_or_limit(flush) == 5000


def test_pro_user_returns_wallet_plus_monthly_capped_at_20000() -> None:
    """Pro ceiling = 20000¢ ($200)."""
    user = _user(plan="pro", wallet=2500, monthly=2500)
    assert compute_user_or_limit(user) == 5000

    flush = _user(plan="pro", wallet=999999, monthly=0)
    assert compute_user_or_limit(flush) == 20000


def test_unknown_plan_falls_back_to_zero() -> None:
    """Defensive: unknown plan slug → 0 (safest default)."""
    user = _user(plan="enterprise", wallet=99999)
    assert compute_user_or_limit(user) == 0


def test_plan_ceilings_match_ticket_table() -> None:
    """Snapshot the plan ceiling map against the MT-23 §L4 table."""
    assert PLAN_LIMIT_CEILING_CENTS == {
        "free": 100,  # 2026-04-25: $1 symbolic floor; OR 403s on $0 limit
        "plus": 5000,
        "pro": 20000,
    }


# --------------------------------------------------------------------------
# sync_user_or_limit — DB cache mirroring + OR PATCH dispatch.
# --------------------------------------------------------------------------


async def _seed_user(
    session: AsyncSession,
    *,
    user_id: str,
    plan: str,
    wallet: int = 0,
    monthly: int = 0,
    key_hash: str | None = None,
) -> None:
    await session.execute(
        text(
            "INSERT INTO users "
            "(id, plan, wallet_balance_cents, monthly_credit_cents, "
            " openrouter_key_hash) "
            "VALUES (:id, :p, :b, :m, :k)",
        ),
        {
            "id": user_id,
            "p": plan,
            "b": wallet,
            "m": monthly,
            "k": key_hash,
        },
    )
    await session.commit()


async def test_sync_upgrades_to_plus_with_positive_cents(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-3: upgrade Free → Plus sets the OR limit + cache to wallet+credit."""
    uid = str(uuid4())
    await _seed_user(
        session,
        user_id=uid,
        plan="plus",
        wallet=300,
        monthly=500,
        key_hash="hash-abc",
    )
    spy = AsyncMock()
    monkeypatch.setattr(
        "core.billing.cost_guard.set_user_limit",
        spy,
    )

    user = _user(
        plan="plus",
        wallet=300,
        monthly=500,
        key_hash="hash-abc",
        user_id=uid,
    )
    cents = await sync_user_or_limit(session, user)
    await session.commit()

    assert cents == 800
    spy.assert_awaited_once_with("hash-abc", 8.0)
    cached = (
        await session.execute(
            text("SELECT openrouter_limit_cents FROM users WHERE id = :id"),
            {"id": uid},
        )
    ).scalar_one()
    assert int(cached) == 800


async def test_sync_downgrade_to_free_floors_or_limit(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-4: downgrade to Free patches OR with $0.01 floor + caches 100¢."""
    uid = str(uuid4())
    await _seed_user(
        session,
        user_id=uid,
        plan="free",
        wallet=5000,
        monthly=2500,
        key_hash="hash-xyz",
    )
    spy = AsyncMock()
    monkeypatch.setattr(
        "core.billing.cost_guard.set_user_limit",
        spy,
    )

    user = _user(
        plan="free",
        wallet=5000,
        monthly=2500,
        key_hash="hash-xyz",
        user_id=uid,
    )
    cents = await sync_user_or_limit(session, user)
    await session.commit()

    assert cents == 100
    spy.assert_awaited_once_with("hash-xyz", 1.0)
    cached = (
        await session.execute(
            text("SELECT openrouter_limit_cents FROM users WHERE id = :id"),
            {"id": uid},
        )
    ).scalar_one()
    assert int(cached) == 100


async def test_sync_no_key_hash_skips_or_patch(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """User without an OR key yet → skip the PATCH, still cache the cents."""
    uid = str(uuid4())
    await _seed_user(
        session,
        user_id=uid,
        plan="plus",
        wallet=200,
        monthly=300,
        key_hash=None,
    )
    spy = AsyncMock()
    monkeypatch.setattr(
        "core.billing.cost_guard.set_user_limit",
        spy,
    )

    user = _user(
        plan="plus",
        wallet=200,
        monthly=300,
        key_hash=None,
        user_id=uid,
    )
    cents = await sync_user_or_limit(session, user)
    await session.commit()

    assert cents == 500
    spy.assert_not_awaited()
    cached = (
        await session.execute(
            text("SELECT openrouter_limit_cents FROM users WHERE id = :id"),
            {"id": uid},
        )
    ).scalar_one()
    assert int(cached) == 500
