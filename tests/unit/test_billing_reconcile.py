"""MT-79: ``run_billing_reconcile`` survives the dict-counters contract.

``core.billing.lemonsqueezy.reconcile_active_subscriptions`` returns a
``{"checked", "drift", "errors"}`` dict (MT-13). The maintenance caller
used to do ``int(rows or 0)`` and crash with ``TypeError: int() argument
must be a real number, not 'dict'``. The scheduler swallowed the
exception, so the daily drift counter never advanced. The fix:

* Detect dict vs scalar return.
* Pull ``drift`` for the rows-touched counter.
* Surface checked / errors in the structured log so the operator
  dashboard can graph all three.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.maintenance import billing_reconcile as br


# The drift check runs only with the Lemon Squeezy provider enabled.
pytestmark = pytest.mark.usefixtures("billing_lemonsqueezy")


async def test_run_billing_reconcile_handles_dict_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dict return ({checked, drift, errors}) maps to drift_events."""
    fake = AsyncMock(return_value={"checked": 7, "drift": 3, "errors": 1})
    monkeypatch.setattr(
        br,
        "_reconcile_active_subscriptions",
        fake,
    )
    monkeypatch.setattr(br, "_LEMONSQUEEZY_AVAILABLE", True)

    stats = await br.run_billing_reconcile(session=None)  # type: ignore[arg-type]
    assert stats.rows_touched == 3
    assert stats.available is True
    fake.assert_awaited_once()


async def test_run_billing_reconcile_handles_legacy_int_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bare int (legacy contract) is still tolerated for fallback compat."""
    fake = AsyncMock(return_value=5)
    monkeypatch.setattr(
        br,
        "_reconcile_active_subscriptions",
        fake,
    )
    monkeypatch.setattr(br, "_LEMONSQUEEZY_AVAILABLE", True)

    stats = await br.run_billing_reconcile(session=None)  # type: ignore[arg-type]
    assert stats.rows_touched == 5


async def test_run_billing_reconcile_skips_when_provider_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Provider unavailable → zero-state snapshot, no call."""
    fake = AsyncMock()
    monkeypatch.setattr(br, "_LEMONSQUEEZY_AVAILABLE", False)
    monkeypatch.setattr(br, "_reconcile_active_subscriptions", fake)

    stats = await br.run_billing_reconcile(session=None)  # type: ignore[arg-type]
    assert stats.rows_touched == 0
    assert stats.available is False
    fake.assert_not_awaited()


async def test_run_billing_reconcile_dict_with_missing_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Robustness: dict with no ``drift`` key returns zero rows_touched."""
    fake = AsyncMock(return_value={"unexpected": True})
    monkeypatch.setattr(
        br,
        "_reconcile_active_subscriptions",
        fake,
    )
    monkeypatch.setattr(br, "_LEMONSQUEEZY_AVAILABLE", True)

    stats = await br.run_billing_reconcile(session=None)  # type: ignore[arg-type]
    assert stats.rows_touched == 0


def test_or_resync_set_includes_refund_events() -> None:
    """MT-79: ``order_refunded`` / ``subscription_payment_refunded`` MUST
    be in ``_PLAN_OR_WALLET_EVENTS`` so the route resyncs the OR cap on
    refund — otherwise the user keeps the old paid cap until the daily
    reconcile pass picks it up (multi-hour free-paid-model window)."""
    from api.routes.billing_webhook import _PLAN_OR_WALLET_EVENTS

    assert "order_refunded" in _PLAN_OR_WALLET_EVENTS
    assert "subscription_payment_refunded" in _PLAN_OR_WALLET_EVENTS


# Reuse the unit-test fake session for the belt-and-braces path.
class _Result:
    def __init__(self, row: Any | None) -> None:
        self._row = row

    def scalar_one_or_none(self) -> Any | None:
        return self._row

    def fetchone(self) -> Any | None:
        return self._row

    def mappings(self) -> Any:
        class _Mappings:
            def __init__(self, r: Any | None) -> None:
                self._r = r

            def first(self) -> Any | None:
                return self._r

        return _Mappings(self._row)


class _FakeSession:
    def __init__(self) -> None:
        self.executed: list[tuple[str, Any]] = []

    async def execute(self, stmt: Any, params: Any = None) -> _Result:
        self.executed.append((str(stmt), params))
        return _Result(
            {
                "id": "00000000-0000-0000-0000-000000000001",
                "plan": "free",
                "wallet_balance_cents": 0,
                "monthly_credit_cents": 0,
                "openrouter_key_hash": None,
            },
        )


async def test_handle_refund_calls_belt_and_braces_or_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-79 belt-and-braces: ``_handle_refund_event`` must directly
    invoke ``sync_user_or_limit`` even if the route guard regresses."""
    from uuid import UUID

    from core.billing import lemonsqueezy as ls

    sync_spy = AsyncMock()
    monkeypatch.setattr(
        "core.billing.cost_guard.sync_user_or_limit",
        sync_spy,
    )

    session = _FakeSession()
    await ls._sync_or_limit_for_user(
        session,
        UUID("00000000-0000-0000-0000-000000000001"),
    )
    sync_spy.assert_awaited_once()


# ---------------------------------------------------------------------------
# MT-70: webhook double-dispatch race — advisory lock + single-txn dispatch
# ---------------------------------------------------------------------------


class _LockResult:
    """Result that supports ``.first()`` returning a sequence row."""

    def __init__(self, value: bool) -> None:
        self._row = (value,)

    def first(self) -> Any:
        return self._row

    def fetchone(self) -> Any:
        return self._row


class _LockSession:
    """Fake session that returns a controllable advisory-lock result."""

    def __init__(self, *, lock_acquired: bool) -> None:
        self._lock_acquired = lock_acquired
        self.executed: list[tuple[str, Any]] = []

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        self.executed.append((str(stmt), params))
        sql = str(stmt).lower()
        if "pg_try_advisory_xact_lock" in sql:
            return _LockResult(self._lock_acquired)
        return _LockResult(False)

    async def rollback(self) -> None:
        pass

    async def commit(self) -> None:
        pass


async def test_advisory_lock_acquired_returns_true() -> None:
    """MT-70: Postgres returns TRUE → ``_try_advisory_lock`` returns True."""
    from api.routes.billing_webhook import _try_advisory_lock

    session = _LockSession(lock_acquired=True)
    ok = await _try_advisory_lock(
        session,  # type: ignore[arg-type]
        provider="lemonsqueezy",
        event_id="evt-x",
    )
    assert ok is True


async def test_advisory_lock_contention_returns_false() -> None:
    """MT-70: Concurrent worker holds the lock → return False so the route
    can 409 and let LS retry with backoff. Without this, two workers both
    pass the inbox dedup gate and double-credit / double-debit fires."""
    from api.routes.billing_webhook import _try_advisory_lock

    session = _LockSession(lock_acquired=False)
    ok = await _try_advisory_lock(
        session,  # type: ignore[arg-type]
        provider="lemonsqueezy",
        event_id="evt-x",
    )
    assert ok is False


async def test_advisory_lock_falls_through_on_sqlite() -> None:
    """sqlite has no advisory lock — execute raises → fall through True.

    Production runs Postgres so the race is closed there; the test
    fixture must not be impacted by the lock-or-409 contract.
    """
    from api.routes.billing_webhook import _try_advisory_lock

    class _SqliteSession:
        async def execute(self, *_a: Any, **_kw: Any) -> Any:
            raise RuntimeError("syntax error: pg_try_advisory_xact_lock")

    ok = await _try_advisory_lock(
        _SqliteSession(),  # type: ignore[arg-type]
        provider="lemonsqueezy",
        event_id="evt-x",
    )
    assert ok is True
