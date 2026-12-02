"""Unit tests for ``core.billing.processor_dispatch`` (MT-947 Phase 2).

Coverage matrix:

* Every ``NormalisedEvent.kind`` exercises the right wallet /
  subscription path.
* Unknown ``kind`` logs a WARNING and returns the ignored result
  without side effects.
* A ``refund_issued`` event flips the wallet ledger correctly (negative
  amount → wallet debit when slug is a topup; subscription drop to free
  otherwise).
* Idempotency: a repeat (slug, raw_event_id) short-circuits with
  ``deduped=True``.

The dispatcher is exercised against an in-memory fake session so we
stay clear of the DB layer — we only care about the branch table here.
The integration test owns the end-to-end inbox-dedup contract.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
from typing import Any
from uuid import UUID, uuid4

import pytest

from core.billing import processor_dispatch as pd

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


@dataclass
class _FakeEvent:
    """Duck-typed stand-in for Phase 1's :class:`NormalisedEvent`.

    Only the fields the dispatcher reads are required; any branch that
    reaches for an unset attribute would fail loudly.
    """

    kind: str
    user_email: str | None = "alice@example.com"
    external_customer_id: str = "cust_1"
    external_order_id: str = "ord_1"
    external_subscription_id: str | None = "sub_1"
    hireex_slug: str = "plus"
    amount_cents: int = 0
    currency: str = "USD"
    raw_event_id: str = "evt_1"
    occurred_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    metadata: dict[str, Any] = field(default_factory=dict)


class _FakeResult:
    """Mirror just the SQLAlchemy result API the dispatcher uses."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    def first(self) -> Any:
        return self._rows[0] if self._rows else None


class _FakeSession:
    """In-memory async session shim — captures every SQL call.

    The dispatch helper exercises a tight subset of the SQLAlchemy
    surface (``execute(text(...))`` and the inbox helpers monkeypatched
    out below). The shim records the calls so each test can assert the
    exact branch fired.
    """

    def __init__(self) -> None:
        self.executed: list[dict[str, Any]] = []
        self.bind = None  # ``lock_scope`` checks this for the engine
        self.info: dict[str, Any] = {}
        self._users: dict[UUID, dict[str, Any]] = {}

    def add_user(self, user_id: UUID, email: str = "alice@example.com") -> None:
        self._users[user_id] = {"id": user_id, "email": email}

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> Any:
        text_str = str(stmt)
        self.executed.append({"sql": text_str, "params": params or {}})
        # Mock the user-id resolver SELECT.
        if "FROM users WHERE email" in text_str:
            email = (params or {}).get("em")
            for uid, row in self._users.items():
                if row["email"] == email:
                    return _FakeResult(rows=[(uid,)])
            return _FakeResult(rows=[])
        return _FakeResult(rows=[])

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None


# ---------------------------------------------------------------------------
# Common monkeypatch — bypass the inbox SQL gate so each test can focus
# on the dispatch branch table.
# ---------------------------------------------------------------------------


@pytest.fixture
def patched_inbox(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace the inbox helpers with deterministic in-memory shims."""
    state: dict[str, Any] = {
        "inserted": [],
        "processed": set(),
        "marked": [],
    }

    async def _insert(_session: Any, *, processor_slug: str, raw_event_id: str,
                      kind: str, payload: dict[str, Any]) -> bool:
        key = (processor_slug, raw_event_id)
        if key in {tuple(row[:2]) for row in state["inserted"]}:
            return False
        state["inserted"].append((processor_slug, raw_event_id, kind, payload))
        return True

    async def _is_processed(_session: Any, *, processor_slug: str,
                            raw_event_id: str) -> bool:
        return (processor_slug, raw_event_id) in state["processed"]

    async def _mark(_session: Any, *, processor_slug: str,
                    raw_event_id: str) -> None:
        state["marked"].append((processor_slug, raw_event_id))
        state["processed"].add((processor_slug, raw_event_id))

    monkeypatch.setattr(pd, "_insert_inbox_event", _insert)
    monkeypatch.setattr(pd, "_is_inbox_processed", _is_processed)
    monkeypatch.setattr(pd, "_mark_inbox_processed", _mark)
    return state


@pytest.fixture
def patched_lock_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace ``lock_scope`` with a no-op ctx so tests skip pg-only SQL."""
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _noop(_session: Any) -> Any:
        yield None

    monkeypatch.setattr(pd, "lock_scope", _noop)


# ---------------------------------------------------------------------------
# Branch coverage — every NormalisedEvent.kind
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_subscription_started_flips_plan_to_plus(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
) -> None:
    """``subscription_started`` with a Plus slug must UPDATE users.plan."""
    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)

    event = _FakeEvent(
        kind="subscription_started",
        hireex_slug="plus",
        external_subscription_id="sub_42",
        metadata={"user_id": str(user_id)},
    )
    out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out["kind"] == "subscription_started"
    assert out["plan"] == "plus"
    update_sqls = [c for c in session.executed if "UPDATE users" in c["sql"]]
    assert len(update_sqls) == 1, session.executed
    assert update_sqls[0]["params"]["plan"] == "plus"
    assert update_sqls[0]["params"]["sub_id"] == "sub_42"


@pytest.mark.asyncio
async def test_dispatch_subscription_started_pro(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
) -> None:
    """A ``plan_pro``-shaped slug also resolves to ``pro``."""
    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(
        kind="subscription_started",
        hireex_slug="plan_pro",  # legacy "plan_<slug>" shape
        metadata={"user_id": str(user_id)},
    )
    out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out["plan"] == "pro"


@pytest.mark.asyncio
async def test_dispatch_subscription_resumed_flips_to_plus(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
) -> None:
    """``subscription_resumed`` is treated identically to ``started``."""
    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(
        kind="subscription_resumed",
        hireex_slug="plus",
        metadata={"user_id": str(user_id)},
    )
    out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out["plan"] == "plus"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        "subscription_paused",
        "subscription_cancelled",
    ],
)
async def test_dispatch_subscription_inactive_drops_to_free(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
    kind: str,
) -> None:
    """``paused`` / ``cancelled`` flip users.plan to ``free``."""
    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(kind=kind, metadata={"user_id": str(user_id)})
    out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out["plan"] == "free"


@pytest.mark.asyncio
async def test_dispatch_payment_succeeded_topup_calls_wallet_topup(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``payment_succeeded`` with a topup slug calls wallet.topup."""
    captured: dict[str, Any] = {}

    async def _fake_topup(*, session: Any, user_id: UUID, amount_cents: int,
                          external_order_id: str | None = None,
                          note: str | None = None) -> int:
        captured.update(
            user_id=user_id,
            amount=amount_cents,
            ref=external_order_id,
            note=note,
        )
        return 12345  # new balance

    from core.billing import wallet as _w
    monkeypatch.setattr(_w, "topup", _fake_topup)

    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(
        kind="payment_succeeded",
        hireex_slug="topup_10",
        amount_cents=1000,
        external_order_id="ord_xyz",
        metadata={"user_id": str(user_id)},
    )
    out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out["wallet_topup"] == 1000
    assert out["balance_after"] == 12345
    assert captured["amount"] == 1000
    assert captured["ref"] == "ord_xyz"
    assert captured["user_id"] == user_id
    # Note is namespaced by processor_slug so a follow-up reconcile can
    # group ledger rows by provider without joining webhook_inbox.
    assert "stripe" in (captured["note"] or "")


@pytest.mark.asyncio
async def test_dispatch_payment_succeeded_plan_is_noop(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
) -> None:
    """``payment_succeeded`` with a plan slug is a no-op (sub event owns it)."""
    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(
        kind="payment_succeeded",
        hireex_slug="plus",
        amount_cents=1000,
        metadata={"user_id": str(user_id)},
    )
    out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out == {"kind": "payment_succeeded", "noop": True}


@pytest.mark.asyncio
async def test_dispatch_refund_issued_topup_calls_wallet_debit(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A topup-slug refund_issued event debits the wallet (positive amt)."""
    captured: dict[str, Any] = {}

    async def _fake_debit(*, session: Any, user_id: UUID, amount_cents: int,
                          ref_table: str | None = None,
                          ref_id: str | None = None,
                          reason: str | None = None) -> int:
        captured.update(
            user_id=user_id,
            amount=amount_cents,
            ref_table=ref_table,
            ref_id=ref_id,
            reason=reason,
        )
        return 0

    from core.billing import wallet as _w
    monkeypatch.setattr(_w, "debit", _fake_debit)

    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(
        kind="refund_issued",
        hireex_slug="topup_5",
        amount_cents=-500,  # spec says NEGATIVE for refunds
        external_order_id="ord_refund",
        raw_event_id="evt_refund_1",
        metadata={"user_id": str(user_id)},
    )
    out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out["kind"] == "refund_issued"
    assert out["wallet_debited"] == 500
    # The wallet primitive rejects negative amounts; ensure we passed abs().
    assert captured["amount"] == 500
    assert captured["ref_id"] == "ord_refund"
    assert captured["ref_table"] == "invoice_snapshots"


@pytest.mark.asyncio
async def test_dispatch_refund_issued_subscription_drops_plan(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
) -> None:
    """A subscription-slug refund drops the user to free."""
    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(
        kind="refund_issued",
        hireex_slug="plus",
        amount_cents=-2000,
        metadata={"user_id": str(user_id)},
    )
    out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out["plan"] == "free"
    update_sqls = [c for c in session.executed if "UPDATE users" in c["sql"]]
    assert any("plan = 'free'" in c["sql"] for c in update_sqls)


@pytest.mark.asyncio
async def test_dispatch_payment_failed_is_noop(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
) -> None:
    """``payment_failed`` is informational only; no UPDATE/INSERT fires."""
    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(
        kind="payment_failed",
        metadata={"user_id": str(user_id)},
    )
    out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out == {"kind": "payment_failed", "noop": True}


@pytest.mark.asyncio
async def test_dispatch_checkout_completed_is_noop(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
) -> None:
    """``checkout_completed`` is no-op; payment_succeeded does the work."""
    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(
        kind="checkout_completed",
        metadata={"user_id": str(user_id)},
    )
    out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out["kind"] == "checkout_completed"
    assert out.get("noop") is True


# ---------------------------------------------------------------------------
# Unknown kind → WARNING + ignored result
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_unknown_kind_logs_warning_and_returns(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unknown kind emits WARNING + ``ignored=True``; no row mutated."""
    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(
        kind="some_future_event_we_dont_handle_yet",
        metadata={"user_id": str(user_id)},
    )
    with caplog.at_level(logging.WARNING):
        out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out == {
        "ignored": True,
        "reason": "unknown_kind",
        "kind": "some_future_event_we_dont_handle_yet",
    }
    assert any(
        "unknown_kind" in msg for msg in caplog.messages
    ), f"expected unknown_kind warning in {caplog.messages!r}"
    # No UPDATE users SQL fired — guards against drive-by mutation.
    assert not any("UPDATE users" in c["sql"] for c in session.executed)


# ---------------------------------------------------------------------------
# Idempotency — second call for the same (slug, raw_event_id) is a no-op.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_dedup_returns_short_circuit(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
) -> None:
    """A second call for the same (slug, raw_event_id) returns deduped."""
    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(
        kind="subscription_started",
        hireex_slug="plus",
        raw_event_id="evt_only_once",
        metadata={"user_id": str(user_id)},
    )
    out1 = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out1["plan"] == "plus"
    # Second delivery — inbox helper sees the (slug, evt) tuple already
    # processed and short-circuits.
    out2 = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out2 == {"deduped": True, "kind": "subscription_started"}


@pytest.mark.asyncio
async def test_dispatch_dedup_is_per_processor_slug(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
) -> None:
    """Same raw_event_id under DIFFERENT slugs is NOT deduped.

    Spec invariant: dedup key is ``(processor_slug, raw_event_id)`` so
    Stripe and LS can share an event id without colliding.
    """
    session = _FakeSession()
    user_id = uuid4()
    session.add_user(user_id)
    event = _FakeEvent(
        kind="subscription_started",
        hireex_slug="plus",
        raw_event_id="evt_collision",
        metadata={"user_id": str(user_id)},
    )
    out_stripe = await pd.dispatch_normalised_event(session, event, "stripe")
    out_ls = await pd.dispatch_normalised_event(session, event, "lemonsqueezy")
    assert out_stripe["plan"] == "plus"
    assert out_ls["plan"] == "plus"
    assert "deduped" not in out_stripe
    assert "deduped" not in out_ls


# ---------------------------------------------------------------------------
# Missing user → ignored
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_unresolved_user_returns_ignored(
    patched_inbox: dict[str, Any],
    patched_lock_scope: None,
) -> None:
    """Missing user → ``ignored=True, reason=user_unresolved``."""
    session = _FakeSession()
    event = _FakeEvent(
        kind="subscription_started",
        hireex_slug="plus",
        user_email="ghost@example.com",
        metadata={},  # no user_id; email lookup also misses
    )
    out = await pd.dispatch_normalised_event(session, event, "stripe")
    assert out == {
        "ignored": True,
        "reason": "user_unresolved",
        "kind": "subscription_started",
    }
    # Crucially: no UPDATE users fired despite the inbox row landing.
    assert not any("UPDATE users" in c["sql"] for c in session.executed)
