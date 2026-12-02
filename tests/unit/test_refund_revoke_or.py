"""MT-883 + MT-884: subscription refund revokes OR sub-key + zeroes wallet."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(text(
            "CREATE TABLE users (id TEXT PRIMARY KEY, plan TEXT NOT NULL,"
            " wallet_balance_cents INTEGER NOT NULL DEFAULT 0,"
            " wallet_lifetime_topup_cents INTEGER NOT NULL DEFAULT 0,"
            " monthly_credit_cents INTEGER NOT NULL DEFAULT 0,"
            " monthly_credit_resets_at TIMESTAMP,"
            " pro_taster_quota_used_in_cycle INTEGER NOT NULL DEFAULT 0,"
            " openrouter_key_hash TEXT, openrouter_key_id TEXT,"
            " openrouter_limit_cents INTEGER NOT NULL DEFAULT 0,"
            " billing_subscription_id TEXT, plan_renews_at TIMESTAMP,"
            " plan_started_at TIMESTAMP)",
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


async def _seed_plus(s: AsyncSession) -> UUID:
    """Plus user with $25 wallet, $5 monthly, OR sub-key minted."""
    uid = uuid4()
    await s.execute(
        text(
            "INSERT INTO users (id, plan, wallet_balance_cents,"
            " wallet_lifetime_topup_cents, monthly_credit_cents,"
            " pro_taster_quota_used_in_cycle, openrouter_key_hash,"
            " openrouter_key_id, openrouter_limit_cents,"
            " billing_subscription_id) VALUES (:id, 'plus', 2500, 2500,"
            " 500, 12, 'orhash-xxxxx', 'or-key-id', 5000, 'sub-1')",
        ),
        {"id": str(uid)},
    )
    await s.commit()
    return uid


def _refund(uid: UUID, *, hireex_slug: str = "plan_plus", amt: int = -900) -> Any:
    return SimpleNamespace(
        kind="refund_issued", user_email="user@example.com",
        external_customer_id="cust-1", external_order_id="order-9001",
        external_subscription_id="sub-1", hireex_slug=hireex_slug,
        amount_cents=amt, currency="USD", raw_event_id="evt-9001",
        occurred_at=datetime.now(UTC), metadata={"user_id": str(uid)},
    )


def _patch_revoke(
    monkeypatch: pytest.MonkeyPatch, sink: list[str] | None = None,
) -> None:
    import core.billing.openrouter as _or

    async def _f(key_hash: str, *, timeout: float = 10.0) -> None:
        del timeout
        if sink is not None:
            sink.append(key_hash)

    monkeypatch.setattr(_or, "revoke_key", _f)


async def _user_row(s: AsyncSession, uid: UUID, cols: str) -> Any:
    row = (
        await s.execute(
            text(f"SELECT {cols} FROM users WHERE id = :u"),
            {"u": str(uid)},
        )
    ).first()
    assert row is not None
    return row


async def test_subscription_refund_revokes_or_and_zeroes_wallet(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-883 + MT-884: revoke OR + zero wallet + plan→free + clear monthly."""
    from core.billing import processor_dispatch as pd

    uid = await _seed_plus(session)
    revoked: list[str] = []
    _patch_revoke(monkeypatch, revoked)

    result = await pd._handle_refund_issued(session, _refund(uid), uid)
    assert revoked == ["orhash-xxxxx"]
    assert result["or_subkey_revoked"] is True
    assert result["plan"] == "free"
    assert result["wallet_debited"] == 2_500

    row = await _user_row(
        session, uid,
        "openrouter_key_hash, openrouter_key_id, openrouter_limit_cents,"
        " plan, wallet_balance_cents, wallet_lifetime_topup_cents,"
        " monthly_credit_cents, pro_taster_quota_used_in_cycle",
    )
    assert row[0] is None and row[1] is None and int(row[2]) == 0
    assert row[3] == "free"
    assert int(row[4]) == 0 and int(row[5]) == 0
    assert int(row[6]) == 0 and int(row[7]) == 0

    refund = (
        await session.execute(
            text(
                "SELECT amount_cents, note FROM wallet_ledger"
                " WHERE user_id = :u AND kind = 'refund_topup'",
            ),
            {"u": str(uid)},
        )
    ).all()
    assert len(refund) == 1 and int(refund[0][0]) == -2_500
    assert "refund:subscription:evt-9001" in str(refund[0][1])


async def test_topup_refund_branch_unchanged(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A topup-slug refund debits wallet only — no OR revoke / no plan flip."""
    from core.billing import processor_dispatch as pd

    uid = await _seed_plus(session)
    revoked: list[str] = []
    _patch_revoke(monkeypatch, revoked)

    result = await pd._handle_refund_issued(
        session, _refund(uid, hireex_slug="topup_25usd", amt=-2_500), uid,
    )
    assert revoked == []
    assert result["wallet_debited"] == 2_500

    row = await _user_row(
        session, uid, "openrouter_key_hash, plan, monthly_credit_cents",
    )
    assert row[0] == "orhash-xxxxx" and row[1] == "plus" and int(row[2]) == 500


async def test_subscription_refund_idempotent_on_redelivery(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redelivered refund event → wallet.debit dedup gate; no double-debit."""
    from core.billing import processor_dispatch as pd

    uid = await _seed_plus(session)
    _patch_revoke(monkeypatch)
    event = _refund(uid)
    await pd._handle_refund_issued(session, event, uid)
    await pd._handle_refund_issued(session, event, uid)

    row = await _user_row(
        session, uid, "wallet_balance_cents, wallet_lifetime_topup_cents",
    )
    assert int(row[0]) == 0 and int(row[1]) == 0
    n = (
        await session.execute(
            text(
                "SELECT COUNT(*) FROM wallet_ledger"
                " WHERE user_id = :u AND kind = 'refund_topup'",
            ),
            {"u": str(uid)},
        )
    ).scalar_one()
    assert int(n) == 1
