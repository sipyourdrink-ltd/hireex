"""MT-929 — quarterly Pro: feature gate + active-row read + eligibility."""

from __future__ import annotations

from collections.abc import AsyncIterator
import json
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """Sqlite skeleton — quarterly_offers + users + app_settings."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE quarterly_offers ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " slug TEXT NOT NULL UNIQUE,"
                " is_active INTEGER NOT NULL DEFAULT 0,"
                " discount_pct INTEGER NOT NULL DEFAULT 25,"
                " banner_copy TEXT,"
                " updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                " updated_by TEXT"
                ")",
            ),
        )
        await conn.execute(
            text(
                "INSERT INTO quarterly_offers (slug, is_active, discount_pct, "
                "                              banner_copy) "
                "VALUES ('pro_quarterly_25', 0, 25, "
                "        'Pay quarterly, save 25%.')",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE users ("
                " id TEXT PRIMARY KEY,"
                " plan TEXT NOT NULL DEFAULT 'free',"
                " payment_grace_until TIMESTAMP"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE app_settings ("
                " key TEXT PRIMARY KEY,"
                " value TEXT NOT NULL,"
                " updated_at TIMESTAMP,"
                " updated_by TEXT"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _flag_on(session: AsyncSession) -> None:
    await session.execute(
        text(
            "INSERT INTO app_settings (key, value) "
            "VALUES (:k, :v) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        ).bindparams(k="quarterly_pro_enabled", v=json.dumps(True)),
    )


@pytest.mark.asyncio
async def test_get_active_offer_none_when_flag_off(
    session: AsyncSession,
) -> None:
    """Flag off ⇒ no offer is published even if the row is active."""
    from core.growth.quarterly_pro_offer import get_active_offer

    await session.execute(
        text("UPDATE quarterly_offers SET is_active = 1 WHERE slug = :s")
        .bindparams(s="pro_quarterly_25"),
    )
    offer = await get_active_offer(session)
    assert offer is None


@pytest.mark.asyncio
async def test_set_offer_active_publishes_row(session: AsyncSession) -> None:
    """``set_offer_active`` flips the seeded slug + flag-on returns it."""
    from core.growth.quarterly_pro_offer import (
        get_active_offer,
        set_offer_active,
    )

    await _flag_on(session)
    await set_offer_active(session, is_active=True, actor_user_id=None)
    offer = await get_active_offer(session)
    assert offer is not None
    assert offer.is_active is True
    assert offer.discount_pct == 25
    assert offer.banner_copy == "Pay quarterly, save 25%."


@pytest.mark.asyncio
async def test_is_user_eligible_blocked_during_dunning(
    session: AsyncSession,
) -> None:
    """A user inside payment_grace window is filtered out."""
    from core.growth.quarterly_pro_offer import (
        is_user_eligible,
        set_offer_active,
    )

    await _flag_on(session)
    await set_offer_active(session, is_active=True, actor_user_id=None)
    uid = str(uuid4())
    # Future grace timer ⇒ active dunning failure.
    await session.execute(
        text(
            "INSERT INTO users (id, plan, payment_grace_until) "
            "VALUES (:i, 'pro', datetime('now', '+3 days'))",
        ).bindparams(i=uid),
    )
    eligible = await is_user_eligible(session, uid)  # type: ignore[arg-type]
    assert eligible is False


@pytest.mark.asyncio
async def test_set_offer_active_unknown_slug_raises(
    session: AsyncSession,
) -> None:
    """Mis-typed slug surfaces as ValueError so the route returns 404."""
    from core.growth.quarterly_pro_offer import set_offer_active

    with pytest.raises(ValueError, match="bogus"):
        await set_offer_active(
            session,
            is_active=True,
            actor_user_id=None,
            slug="bogus",
        )
