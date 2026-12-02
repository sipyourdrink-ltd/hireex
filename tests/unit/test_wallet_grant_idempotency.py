"""MT-882: admin wallet-grant route idempotency by Idempotency-Key header.

The route delegates to :func:`core.billing.wallet.topup` with
``external_order_id=f"admin_grant:<key>"`` so the primitive's
``(kind='topup', ref_id)`` dedup gate (MT-527) catches double-clicks.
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

from core.billing.wallet import topup


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """In-memory sqlite session with the minimal wallet schema."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(text(
            "CREATE TABLE users (id TEXT PRIMARY KEY, plan TEXT NOT NULL,"
            " wallet_balance_cents INTEGER NOT NULL DEFAULT 0,"
            " wallet_lifetime_topup_cents INTEGER NOT NULL DEFAULT 0,"
            " monthly_credit_cents INTEGER NOT NULL DEFAULT 0,"
            " monthly_credit_resets_at TIMESTAMP,"
            " pro_taster_quota_used_in_cycle INTEGER NOT NULL DEFAULT 0,"
            " openrouter_key_hash TEXT, plan_started_at TIMESTAMP)",
        ))
        await conn.execute(text(
            "CREATE TABLE wallet_ledger (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " user_id TEXT NOT NULL, kind TEXT NOT NULL,"
            " amount_cents INTEGER NOT NULL,"
            " balance_after_cents INTEGER NOT NULL, ref_table TEXT,"
            " ref_id TEXT, note TEXT,"
            " created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
        ))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed(s: AsyncSession) -> UUID:
    uid = uuid4()
    await s.execute(
        text("INSERT INTO users (id, plan) VALUES (:id, 'plus')"),
        {"id": str(uid)},
    )
    await s.commit()
    return uid


async def _topup_rows(s: AsyncSession, uid: UUID) -> list[tuple[int, str]]:
    rows = await s.execute(
        text(
            "SELECT amount_cents, ref_id FROM wallet_ledger"
            " WHERE user_id = :u AND kind = 'topup' ORDER BY id ASC",
        ),
        {"u": str(uid)},
    )
    return [(int(r[0]), str(r[1])) for r in rows.all()]


async def _grant(s: AsyncSession, uid: UUID, amount: int, ref: str) -> int:
    return await topup(
        session=s, user_id=uid, amount_cents=amount,
        external_order_id=ref, note="admin_wallet_grant",
    )


async def test_double_post_same_key_does_not_double_credit(
    session: AsyncSession,
) -> None:
    """MT-882: same Idempotency-Key → second call returns existing balance."""
    uid = await _seed(session)
    ref = "admin_grant:" + str(uuid4())
    bal1 = await _grant(session, uid, 1_000, ref)
    bal2 = await _grant(session, uid, 1_000, ref)
    assert bal1 == bal2 == 1_000
    rows = await _topup_rows(session, uid)
    assert len(rows) == 1 and rows[0] == (1_000, ref)


async def test_two_distinct_keys_credit_twice(session: AsyncSession) -> None:
    """Distinct Idempotency-Keys → two grants, two ledger rows."""
    uid = await _seed(session)
    ref_a, ref_b = "admin_grant:" + str(uuid4()), "admin_grant:" + str(uuid4())
    assert await _grant(session, uid, 500, ref_a) == 500
    assert await _grant(session, uid, 500, ref_b) == 1_000
    rows = await _topup_rows(session, uid)
    assert {r[1] for r in rows} == {ref_a, ref_b}


async def test_lifetime_topup_increments_once_per_key(
    session: AsyncSession,
) -> None:
    """Duplicate-key grant must not double-count lifetime metric."""
    uid = await _seed(session)
    ref = "admin_grant:" + str(uuid4())
    await _grant(session, uid, 2_500, ref)
    await _grant(session, uid, 2_500, ref)
    row = (
        await session.execute(
            text(
                "SELECT wallet_balance_cents, wallet_lifetime_topup_cents"
                " FROM users WHERE id = :u",
            ),
            {"u": str(uid)},
        )
    ).first()
    assert row is not None
    assert int(row[0]) == 2_500, "balance double-credited"
    assert int(row[1]) == 2_500, "lifetime topup double-counted"
