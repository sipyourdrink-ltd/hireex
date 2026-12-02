"""MT-23 — webhook + scoring integration: OR limit sync + L4 klaxon.

Two integration scenarios that don't depend on real OR / Resend:

* :func:`test_billing_webhook_subscription_updated_calls_set_user_limit`
  — a ``subscription_updated`` event flows through the LS dispatcher and
  triggers ``set_user_limit`` against the OR Management API. This pins
  the L4 sync hook into the webhook code path.

* :func:`test_or_402_credit_limit_logs_critical_and_flips_pre_row`
  — when ``score_and_persist_with_wallet`` sees an OR error containing
  "credit limit", it (a) emits a CRITICAL log line tagged
  ``cost_runaway.l4_rejection`` and (b) flips the ``model_calls``
  pre-row to ``status='rejected_by_or'``. (Ticket invariant #5.)

Real network is mocked: :func:`core.billing.openrouter.set_user_limit`
is patched on the ``cost_guard`` module side; the LLM scoring call is a
plain ``AsyncMock`` raising ``OpenRouterManagementError``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import logging
from types import SimpleNamespace
from typing import Never
from unittest.mock import AsyncMock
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
    """In-memory sqlite + minimum schema for both scenarios."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        # Full superset of columns the User SQLModel sweeps with a SELECT.
        # Sqlite doesn't enforce CHECK constraints we don't add.
        await conn.execute(
            text(
                "CREATE TABLE users ("
                " id TEXT PRIMARY KEY,"
                " email TEXT NOT NULL DEFAULT '',"
                " display_name TEXT,"
                " is_admin INTEGER NOT NULL DEFAULT 0,"
                " plan TEXT NOT NULL,"
                " org_id TEXT,"
                " billing_customer_id TEXT,"
                " billing_subscription_id TEXT,"
                " plan_started_at TIMESTAMP,"
                " plan_renews_at TIMESTAMP,"
                " pro_taster_quota_used_in_cycle INTEGER NOT NULL DEFAULT 0,"
                " openrouter_key_hash TEXT,"
                " openrouter_key_id TEXT,"
                " wallet_balance_cents INTEGER NOT NULL DEFAULT 0,"
                " wallet_lifetime_topup_cents INTEGER NOT NULL DEFAULT 0,"
                " monthly_credit_cents INTEGER NOT NULL DEFAULT 0,"
                " monthly_credit_resets_at TIMESTAMP,"
                " openrouter_limit_cents INTEGER NOT NULL DEFAULT 0,"
                " created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                " last_active_at TIMESTAMP,"
                " profile_embedding TEXT"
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


# --------------------------------------------------------------------------
# Webhook path — subscription_updated → cost_guard.sync_user_or_limit.
# --------------------------------------------------------------------------


async def test_subscription_updated_syncs_or_limit(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-3 contract: a Plus-subscription event PATCHes the OR sub-key."""
    from api.routes.billing_webhook import _sync_or_limit_for_event

    uid = str(uuid4())
    await session.execute(
        text(
            "INSERT INTO users "
            "(id, email, plan, wallet_balance_cents, monthly_credit_cents, "
            " openrouter_key_hash) "
            "VALUES (:id, 'a@a', 'plus', 200, 500, 'hash-plus')",
        ),
        {"id": uid},
    )
    await session.commit()

    spy = AsyncMock()
    monkeypatch.setattr(
        "core.billing.cost_guard.set_user_limit",
        spy,
    )

    payload = {
        "meta": {
            "event_name": "subscription_updated",
            "custom_data": {"user_id": uid, "kind": "subscription"},
            "webhook_id": "evt-1",
        },
        "data": {"id": "sub_1", "attributes": {}},
    }
    result = {"user_id": uid, "plan": "plus"}

    await _sync_or_limit_for_event(session, payload, result)
    await session.commit()

    spy.assert_awaited_once_with("hash-plus", 7.0)


async def test_unrelated_event_does_not_sync(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-plan / non-wallet events (e.g. customer_created) are no-op."""
    from api.routes.billing_webhook import _sync_or_limit_for_event

    spy = AsyncMock()
    monkeypatch.setattr(
        "core.billing.cost_guard.set_user_limit",
        spy,
    )
    payload = {
        "meta": {
            "event_name": "customer_created",
            "custom_data": {"user_id": str(uuid4())},
        },
    }
    await _sync_or_limit_for_event(session, payload, {})
    spy.assert_not_awaited()


# --------------------------------------------------------------------------
# Scoring path — OR 402 (credit limit reached) → CRITICAL log + audit flip.
# --------------------------------------------------------------------------


async def test_or_402_credit_limit_logs_critical_and_flips_pre_row(
    session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T-5: an OR 402 error containing 'credit limit' raises the klaxon.

    Asserts:
        * ``cost_runaway.l4_rejection`` line at CRITICAL level,
        * the ``model_calls`` pre-row flips to ``rejected_by_or``,
        * :class:`ScoringWithQuoteError` re-raises so callers map to 502.
    """
    from core.billing.openrouter import OpenRouterManagementError
    from core.scoring.with_quote import (
        ScoringWithQuoteError,
        score_and_persist_with_wallet,
    )

    uid = str(uuid4())
    await session.execute(
        text(
            "INSERT INTO users "
            "(id, email, plan, wallet_balance_cents, monthly_credit_cents) "
            "VALUES (:id, 'b@b', 'plus', 1000, 0)",
        ),
        {"id": uid},
    )
    await session.commit()

    async def _raising_score_and_persist(*_a, **_kw) -> Never:
        raise OpenRouterManagementError("OR 402 credit limit reached")

    monkeypatch.setattr(
        "core.scoring.with_quote.score_and_persist",
        _raising_score_and_persist,
    )

    caplog.set_level(logging.CRITICAL, logger="core.scoring.with_quote")

    async def _llm_call() -> SimpleNamespace:
        # Never actually called — score_and_persist raises first.
        return SimpleNamespace()

    with pytest.raises(ScoringWithQuoteError):
        await score_and_persist_with_wallet(
            session,
            user_id=uid,  # type: ignore[arg-type]
            job_id=1,
            plan="plus",
            threshold=0.0,
            shadow=False,
            model="anthropic/claude-haiku-4.5",
            llm_call=_llm_call,
        )

    # Pre-row should be flipped to rejected_by_or.
    rows = (
        await session.execute(
            text(
                "SELECT status FROM model_calls WHERE user_id=:u "
                "ORDER BY id DESC LIMIT 1",
            ),
            {"u": uid},
        )
    ).all()
    assert rows
    assert rows[0][0] == "rejected_by_or"

    # CRITICAL log line was emitted.
    klaxon = [
        rec
        for rec in caplog.records
        if rec.levelno >= logging.CRITICAL
        and "cost_runaway.l4_rejection" in rec.getMessage()
    ]
    assert klaxon, (
        f"Expected CRITICAL klaxon line; got {[r.getMessage() for r in caplog.records]}"
    )
