"""Unit tests for the Lemon Squeezy webhook plumbing (MT-09).

Three concerns, no real LS API calls:

1. **Signature verification** — HMAC-SHA256 over the raw body. Valid
   signatures pass; tampered bodies and wrong secrets fail.
2. **Event dispatch** — each LS event name lands the right side-effect
   on a fake ``AsyncSession``. Subscription events flip ``users.plan``;
   payment events insert one ``invoice_snapshots``; ``order_created``
   branches on ``meta.custom_data.kind``.
3. **Inbox idempotency** — re-delivering the same event id is a no-op.

The fake session is the smallest shim that satisfies the dispatcher:
``add`` queues a row, ``flush`` assigns it an id, ``execute(select…)``
returns the user lookup. No real Postgres needed.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any
from uuid import UUID, uuid4

import pytest

from core.billing import lemonsqueezy as ls
from core.billing.lemonsqueezy import BillingSignatureError
from core.db.models import User

_SECRET = "test-webhook-secret-min-32-bytes-please"


# Local import inside the fixture is intentional — ``core.config`` has a
# module-level TTL cache populated at first :func:`get_settings` call,
# and importing it at module load order matters less than scoping the
# import to the fixture so the linter sees a single test-scoped seam.
from core.config import _clear_user_caches  # noqa: E402


@pytest.fixture(autouse=True)
def _patch_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wire ``LEMONSQUEEZY_*`` env so :func:`ls._settings` returns stubs."""
    monkeypatch.setenv("LEMONSQUEEZY_API_KEY", "test-api-key")
    monkeypatch.setenv("LEMONSQUEEZY_WEBHOOK_SECRET", _SECRET)
    monkeypatch.setenv("LEMONSQUEEZY_STORE_ID", "test-store-1")
    monkeypatch.setenv("LEMONSQUEEZY_PLUS_VARIANT_ID", "1001")
    monkeypatch.setenv("LEMONSQUEEZY_PRO_VARIANT_ID", "1002")
    _clear_user_caches()
    yield
    _clear_user_caches()


# ---------------------------------------------------------------------------
# 1. Signature verification
# ---------------------------------------------------------------------------


def _sign(body: bytes, secret: str = _SECRET) -> str:
    """Produce the lowercase hex digest LS sends in ``X-Signature``."""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_signature_valid_body_passes() -> None:
    # MT-523: a known LS event name without a timestamp now rejects, so
    # this happy-path uses an unknown event name (the lenient
    # short-circuit) to keep asserting "valid HMAC, no freshness data,
    # no event name in catalog → accept".
    body = b'{"meta":{"event_name":"subscription.test_event"}}'
    assert ls.verify_webhook(body, _sign(body)) is True


def test_signature_tampered_body_fails() -> None:
    body = b'{"meta":{"event_name":"subscription.test_event"}}'
    sig = _sign(body)
    tampered = body + b" "  # one byte off → digest no longer matches
    assert ls.verify_webhook(tampered, sig) is False


def test_signature_wrong_secret_fails() -> None:
    body = b'{"x":"y"}'
    sig = _sign(body, secret="not-the-real-secret-not-the-real-secret-32")
    assert ls.verify_webhook(body, sig) is False


def test_signature_missing_header_returns_false() -> None:
    assert ls.verify_webhook(b"x", None) is False
    assert ls.verify_webhook(b"x", "") is False


def test_signature_missing_secret_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEMONSQUEEZY_WEBHOOK_SECRET", "")
    _clear_user_caches()
    with pytest.raises(BillingSignatureError):
        ls.verify_webhook(b"x", "deadbeef")


# ---------------------------------------------------------------------------
# MT-182: Replay protection — freshness window on the LS event timestamp
# ---------------------------------------------------------------------------


def test_signature_replay_stale_event_rejected() -> None:
    """A captured webhook older than 5 minutes must NOT verify.

    Pre-fix: HMAC was the only check; a captured body + signature pair
    stayed valid forever. Now ``verify_webhook`` reads
    ``data.attributes.created_at`` and rejects stamps outside the
    freshness window so a leaked log line / pcap cannot be replayed.
    """
    from datetime import UTC, datetime, timedelta

    stale_stamp = (
        (datetime.now(UTC) - timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
    )
    body = (
        b'{"meta":{"event_name":"order_created"},'
        b'"data":{"attributes":{"created_at":"' + stale_stamp.encode() + b'"}}}'
    )
    assert ls.verify_webhook(body, _sign(body)) is False


def test_signature_fresh_event_passes() -> None:
    """A well-signed event with a timestamp inside the window verifies."""
    from datetime import UTC, datetime

    fresh_stamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    body = (
        b'{"meta":{"event_name":"order_created"},'
        b'"data":{"attributes":{"created_at":"' + fresh_stamp.encode() + b'"}}}'
    )
    assert ls.verify_webhook(body, _sign(body)) is True


def test_signature_payload_without_timestamp_passes_hmac_only() -> None:
    """MT-523: only UNKNOWN event names short-circuit on missing timestamp.

    Synthetic fixtures with an unknown ``event_name`` (or none) keep
    the lenient behaviour so test bodies don't have to embed real
    timestamps. KNOWN LS event names without ``created_at`` now reject
    — the prior bypass let an attacker replay a captured body whose
    ``created_at`` we could not parse (LS schema drift, etc.).
    """
    # Unknown event name → still passes (degradation seam, intentional).
    body = b'{"meta":{"event_name":"subscription.test_event"}}'
    assert ls.verify_webhook(body, _sign(body)) is True


def test_signature_known_event_without_timestamp_rejected() -> None:
    """MT-523 regression: a known LS event name MUST carry a timestamp.

    Without this gate, a captured legitimate payload that genuinely
    lacked ``data.attributes.created_at`` (LS schema drift, future
    event types) would replay forever — the freshness check
    short-circuited to ``return True``.
    """
    body = b'{"meta":{"event_name":"subscription_created"}}'
    assert ls.verify_webhook(body, _sign(body)) is False
    # ``order_created`` is the wallet-credit kind — even more critical.
    body = b'{"meta":{"event_name":"order_created"},"data":{"attributes":{}}}'
    assert ls.verify_webhook(body, _sign(body)) is False


def test_signature_future_skew_within_tolerance_passes() -> None:
    """Clock-skew tolerance: a stamp 30 s in the future still verifies."""
    from datetime import UTC, datetime, timedelta

    future_stamp = (
        (datetime.now(UTC) + timedelta(seconds=30)).isoformat().replace("+00:00", "Z")
    )
    body = (
        b'{"meta":{"event_name":"order_created"},'
        b'"data":{"attributes":{"created_at":"' + future_stamp.encode() + b'"}}}'
    )
    assert ls.verify_webhook(body, _sign(body)) is True


def test_signature_far_future_rejected() -> None:
    """A 5-minute-future stamp is outside the 60s skew → reject."""
    from datetime import UTC, datetime, timedelta

    future_stamp = (
        (datetime.now(UTC) + timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    )
    body = (
        b'{"meta":{"event_name":"order_created"},'
        b'"data":{"attributes":{"created_at":"' + future_stamp.encode() + b'"}}}'
    )
    assert ls.verify_webhook(body, _sign(body)) is False


def test_signature_tampered_body_with_fresh_stamp_rejected() -> None:
    """MT-217: tamper any byte → 401 even if the timestamp is fresh.

    Pins the verify-before-DB-write contract: HMAC is checked first;
    a body that fails HMAC bails before the freshness logic ever runs.
    """
    from datetime import UTC, datetime

    fresh_stamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    body = (
        b'{"meta":{"event_name":"order_created"},'
        b'"data":{"attributes":{"created_at":"' + fresh_stamp.encode() + b'"}}}'
    )
    sig = _sign(body)
    tampered = body + b" "  # one byte off
    assert ls.verify_webhook(tampered, sig) is False


# ---------------------------------------------------------------------------
# Tiny fake AsyncSession — covers what the dispatcher calls
# ---------------------------------------------------------------------------


class _Result:
    def __init__(self, row: Any | None) -> None:
        self._row = row

    def scalar_one_or_none(self) -> Any | None:
        return self._row

    def fetchone(self) -> Any | None:
        return self._row

    def mappings(self) -> Any:
        # Minimal MappingResult shim — the only consumer in the
        # webhook path is ``_sync_or_limit_for_user`` (MT-79) and it
        # only calls ``.first()`` on the returned object. Returning
        # ``None`` here keeps the belt-and-braces sync branch a no-op
        # in the unit-test environment without requiring callers to
        # populate full row mappings.
        class _M:
            def __init__(self, r: Any | None) -> None:
                self._r = r

            def first(self) -> Any | None:
                return (
                    None
                    if self._r is None
                    else {
                        "id": getattr(self._r, "id", None),
                        "plan": getattr(self._r, "plan", "free"),
                        "wallet_balance_cents": getattr(
                            self._r,
                            "wallet_balance_cents",
                            0,
                        ),
                        "monthly_credit_cents": getattr(
                            self._r,
                            "monthly_credit_cents",
                            0,
                        ),
                        "openrouter_key_hash": getattr(
                            self._r,
                            "openrouter_key_hash",
                            None,
                        ),
                    }
                )

        return _M(self._row)


class _FakeSession:
    """In-memory stand-in for ``sqlalchemy.ext.asyncio.AsyncSession``."""

    def __init__(self, user: User | None = None) -> None:
        self.user = user
        self.added: list[Any] = []
        self.executed: list[tuple[str, dict[str, Any] | None]] = []
        # Per-test toggle: simulate ``ON CONFLICT DO NOTHING`` by setting
        # this to ``False`` to make :func:`insert_inbox_event` see a
        # duplicate.
        self.inbox_inserted = True

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        self.executed.append((str(stmt), params))
        sql = str(stmt).lower()
        if sql.startswith("\n        insert into webhook_inbox"):
            return _Result(("new-id",) if self.inbox_inserted else None)
        # MT-889: the resume handler queries SubscriptionSnapshot for the
        # paused snapshot before falling back to user lookups; route the
        # snapshot table early so the User row is not returned in its
        # place (would AttributeError on ``metadata_json``).
        if "from subscription_snapshots" in sql:
            return _Result(None)
        if "from users" in sql or ("select" in sql and "user" in sql):
            return _Result(self.user)
        return _Result(None)

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid4()

    async def commit(self) -> None:
        await self.flush()

    async def refresh(self, _obj: Any) -> None:
        return None


def _make_user(plan: str = "free") -> User:
    return User(
        id=uuid4(),
        email="test@example.com",
        plan=plan,
    )


def _sub_event(
    user_id: UUID,
    *,
    event_name: str,
    status: str = "active",
    variant: str = "Plus",
    sub_id: str = "sub_123",
    customer_id: int = 5550001,
) -> dict[str, Any]:
    """Construct a hand-rolled LS subscription event payload."""
    return {
        "meta": {
            "event_name": event_name,
            "webhook_id": f"wh_{event_name}_{sub_id}",
            "custom_data": {"user_id": str(user_id), "kind": "subscription"},
        },
        "data": {
            "type": "subscriptions",
            "id": sub_id,
            "attributes": {
                "status": status,
                "variant_name": variant,
                "product_name": variant,
                "customer_id": customer_id,
                "renews_at": "2026-05-25T00:00:00Z",
                "ends_at": "2026-06-25T00:00:00Z",
                "cancelled": False,
            },
        },
    }


# ---------------------------------------------------------------------------
# 2. Event dispatch — one test per LS event name we handle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_subscription_created_flips_user_to_plus() -> None:
    user = _make_user(plan="free")
    session = _FakeSession(user=user)
    event = _sub_event(user.id, event_name="subscription_created", variant="Plus")
    result = await ls.process_event(event, session)
    assert result["plan"] == "plus"
    assert user.plan == "plus"
    assert user.billing_subscription_id == "sub_123"
    assert user.billing_customer_id == "5550001"
    # Regression — bughunt R2 (2026-04-25): the webhook MUST seed
    # ``monthly_credit_cents`` and ``monthly_credit_resets_at`` on a
    # plan transition so the refill cron picks the row up next cycle.
    # Without the seed a brand-new Plus user gets $0 of included credit
    # forever (the cron filters on ``resets_at IS NOT NULL``).
    assert user.monthly_credit_cents == 500  # Plus plan allowance
    assert user.monthly_credit_resets_at is not None
    assert user.pro_taster_quota_used_in_cycle == 0
    # Exactly one snapshot row was added.
    assert len(session.added) == 1
    snap = session.added[0]
    assert snap.plan == "plus"
    assert snap.external_subscription_id == "sub_123"


@pytest.mark.asyncio
async def test_subscription_created_invalidates_dispatch_plan_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-570: every plan flip drops the dispatch plan cache.

    Pre-fix the LS webhook updated ``users.plan`` but never called
    ``invalidate_plan_cache``, so a freshly-paid Plus user sat behind
    every Free tick on the wrong RQ priority queue for up to 60 s.
    """
    invalidations: list[str] = []

    def _spy(uid: Any) -> None:
        invalidations.append(str(uid))

    # Patch the symbol the lemonsqueezy module imports lazily so the
    # subscription handler's ``from core.runners.dispatch import ...``
    # picks up the spy.
    from core.runners import dispatch as _dispatch

    monkeypatch.setattr(_dispatch, "invalidate_plan_cache", _spy)

    user = _make_user(plan="free")
    session = _FakeSession(user=user)
    event = _sub_event(
        user.id,
        event_name="subscription_created",
        variant="Plus",
    )
    await ls.process_event(event, session)

    # Exactly one invalidation per plan transition, keyed on the user.
    assert invalidations == [str(user.id)]


@pytest.mark.asyncio
async def test_subscription_cancelled_clears_monthly_credit() -> None:
    """Bughunt R2 regression — cancelling clears the credit window so
    the refill cron stops granting plan-credit to a dropped user."""
    user = _make_user(plan="plus")
    user.monthly_credit_cents = 300
    user.billing_subscription_id = "sub_cancel"
    session = _FakeSession(user=user)
    event = _sub_event(
        user.id,
        event_name="subscription_cancelled",
        status="cancelled",
        variant="Plus",
    )
    await ls.process_event(event, session)
    assert user.plan == "free"
    assert user.monthly_credit_cents == 0
    assert user.monthly_credit_resets_at is None


@pytest.mark.asyncio
async def test_subscription_updated_to_pro() -> None:
    user = _make_user(plan="plus")
    session = _FakeSession(user=user)
    event = _sub_event(user.id, event_name="subscription_updated", variant="Pro")
    await ls.process_event(event, session)
    assert user.plan == "pro"


@pytest.mark.asyncio
async def test_subscription_cancelled_flips_user_to_free() -> None:
    user = _make_user(plan="plus")
    user.billing_subscription_id = "sub_123"
    session = _FakeSession(user=user)
    event = _sub_event(
        user.id,
        event_name="subscription_cancelled",
        status="cancelled",
        variant="Plus",
    )
    await ls.process_event(event, session)
    assert user.plan == "free"
    assert user.billing_subscription_id is None
    assert user.plan_renews_at is None


@pytest.mark.asyncio
async def test_subscription_payment_success_writes_invoice_snapshot() -> None:
    user = _make_user(plan="plus")
    session = _FakeSession(user=user)
    event = {
        "meta": {
            "event_name": "subscription_payment_success",
            "webhook_id": "wh_pay_1",
            "custom_data": {"user_id": str(user.id), "kind": "subscription"},
        },
        "data": {
            "type": "subscription-invoices",
            "id": "inv_001",
            "attributes": {
                "status": "paid",
                "total": 900,
                "currency": "USD",
                "urls": {"invoice_url": "https://example.invoice/x"},
            },
        },
    }
    await ls.process_event(event, session)
    assert len(session.added) == 1
    snap = session.added[0]
    assert snap.amount_paid_cents == 900
    assert snap.currency == "USD"
    assert snap.status == "paid"


@pytest.mark.asyncio
async def test_subscription_payment_failed_records_zero_paid() -> None:
    user = _make_user(plan="plus")
    session = _FakeSession(user=user)
    event = {
        "meta": {
            "event_name": "subscription_payment_failed",
            "webhook_id": "wh_pay_2",
            "custom_data": {"user_id": str(user.id), "kind": "subscription"},
        },
        "data": {
            "id": "inv_002",
            "attributes": {
                "status": "failed",
                "total": 900,
                "currency": "USD",
            },
        },
    }
    await ls.process_event(event, session)
    snap = session.added[0]
    assert snap.amount_paid_cents == 0  # not "success"
    assert snap.status == "failed"


@pytest.mark.asyncio
async def test_subscription_payment_failed_stamps_grace_until() -> None:
    """MT-524: failed renewal sets ``users.payment_grace_until = now()+7d``.

    The webhook still records the invoice snapshot with zero paid; the
    new behaviour is that the user row gets an UPDATE setting
    ``payment_grace_until`` to a non-NULL future timestamp so the UI
    banner can surface "Your last payment failed". The actual demote
    arrives via ``subscription_expired`` after LS exhausts retries.
    """
    user = _make_user(plan="plus")
    session = _FakeSession(user=user)
    event = {
        "meta": {
            "event_name": "subscription_payment_failed",
            "webhook_id": "wh_pay_grace_1",
            "custom_data": {"user_id": str(user.id), "kind": "subscription"},
        },
        "data": {
            "id": "inv_grace_1",
            "attributes": {
                "status": "failed",
                "total": 900,
                "currency": "USD",
            },
        },
    }
    await ls.process_event(event, session)
    grace_updates = [
        params
        for stmt, params in session.executed
        if "update" in stmt.lower() and "payment_grace_until" in stmt.lower()
    ]
    assert grace_updates, (
        "subscription_payment_failed must issue an UPDATE that sets "
        f"payment_grace_until on users (executed: {session.executed})"
    )
    # Captured params either go through the SQLAlchemy execute() params
    # path or live as bind values inside the compiled UPDATE — we accept
    # either shape; the load-bearing assertion is "an UPDATE happened
    # on the column", not the timestamp's exact micro-precision.


@pytest.mark.asyncio
async def test_subscription_payment_success_clears_grace_until() -> None:
    """MT-524: successful renewal clears the grace breadcrumb.

    Mirrors ``..._failed`` from the opposite side: LS retries succeed
    on attempt N → webhook clears ``payment_grace_until`` so the banner
    disappears on the user's next session probe.
    """
    user = _make_user(plan="plus")
    session = _FakeSession(user=user)
    event = {
        "meta": {
            "event_name": "subscription_payment_success",
            "webhook_id": "wh_pay_grace_2",
            "custom_data": {"user_id": str(user.id), "kind": "subscription"},
        },
        "data": {
            "id": "inv_grace_2",
            "attributes": {
                "status": "paid",
                "total": 900,
                "currency": "USD",
            },
        },
    }
    await ls.process_event(event, session)
    clear_updates = [
        stmt
        for stmt, _ in session.executed
        if "update" in stmt.lower() and "payment_grace_until" in stmt.lower()
    ]
    assert clear_updates, (
        "subscription_payment_success must issue the clear UPDATE "
        "(payment_grace_until=NULL)"
    )


@pytest.mark.asyncio
async def test_order_created_subscription_kind_writes_invoice_only() -> None:
    """`kind == 'subscription'` only records an invoice snapshot."""
    user = _make_user(plan="free")
    session = _FakeSession(user=user)
    event = {
        "meta": {
            "event_name": "order_created",
            "webhook_id": "wh_order_1",
            "custom_data": {"user_id": str(user.id), "kind": "subscription"},
        },
        "data": {
            "id": "order_001",
            "attributes": {
                "status": "paid",
                "total": 900,
                "currency": "USD",
            },
        },
    }
    await ls.process_event(event, session)
    assert len(session.added) == 1
    snap = session.added[0]
    assert snap.metadata_json["kind"] == "subscription"
    # Plan stays Free — the subscription_created event owns the flip.
    assert user.plan == "free"


@pytest.mark.asyncio
async def test_order_created_wallet_topup_calls_wallet_topup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`kind == 'wallet_topup'` invokes :func:`core.billing.wallet.topup`
    (MT-16 has shipped — the try/except ImportError scaffold is gone).

    The fake session can't execute raw SQL, so monkeypatch the wallet
    primitive to a stub and assert it was called with the right args.
    """
    from core.billing import wallet as _wallet

    user = _make_user(plan="free")
    session = _FakeSession(user=user)
    captured: dict[str, Any] = {}

    async def _stub_topup(
        *,
        session: Any,
        user_id: UUID,
        amount_cents: int,
        external_order_id: str | None = None,
    ) -> int:
        captured["user_id"] = user_id
        captured["amount_cents"] = amount_cents
        captured["external_order_id"] = external_order_id
        return amount_cents

    monkeypatch.setattr(_wallet, "topup", _stub_topup)

    event = {
        "meta": {
            "event_name": "order_created",
            "webhook_id": "wh_order_topup",
            "custom_data": {"user_id": str(user.id), "kind": "wallet_topup"},
        },
        "data": {
            "id": "order_topup_5",
            "attributes": {"status": "paid", "total": 500, "currency": "USD"},
        },
    }
    result = await ls.process_event(event, session)
    assert result["kind"] == "wallet_topup"
    assert captured["user_id"] == user.id
    assert captured["amount_cents"] == 500
    assert captured["external_order_id"] == "order_topup_5"


@pytest.mark.asyncio
async def test_unknown_event_name_is_a_no_op() -> None:
    session = _FakeSession(user=None)
    result = await ls.process_event(
        {"meta": {"event_name": "subscription.test_event"}, "data": {}},
        session,
    )
    assert result == {"ignored": True, "event_name": "subscription.test_event"}
    assert session.added == []


@pytest.mark.asyncio
async def test_missing_event_name_is_ignored() -> None:
    session = _FakeSession(user=None)
    result = await ls.process_event({"meta": {}, "data": {}}, session)
    assert result["ignored"] is True


@pytest.mark.asyncio
async def test_subscription_event_unknown_user_raises() -> None:
    """User missing from the DB → ValueError so the inbox row records error."""
    session = _FakeSession(user=None)  # lookup returns ``None``
    event = _sub_event(uuid4(), event_name="subscription_created")
    with pytest.raises(ValueError, match="not found"):
        await ls.process_event(event, session)


# ---------------------------------------------------------------------------
# MT-30 — new event handlers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_subscription_resumed_keeps_plan_active() -> None:
    """``subscription_resumed`` re-activates a paused user's plan."""
    user = _make_user(plan="plus")
    session = _FakeSession(user=user)
    event = _sub_event(
        user.id,
        event_name="subscription_resumed",
        status="active",
        variant="Plus",
    )
    result = await ls.process_event(event, session)
    assert result["plan"] == "plus"
    assert user.plan == "plus"


@pytest.mark.asyncio
async def test_subscription_paused_drops_to_free_keeps_sub_id() -> None:
    """MT-521: ``subscription_paused`` drops to Free, preserves sub id.

    Pause is a non-paying state — LS does not collect during pause.
    Keeping the user on Plus/Pro grants free paid service for the pause
    duration (up to 12 months on the LS default). We drop the plan to
    Free and zero the monthly credit + OR cap, but PRESERVE
    ``billing_subscription_id`` so ``subscription_resumed`` (status=
    ``active``) re-applies the prior variant.
    """
    user = _make_user(plan="plus")
    user.billing_subscription_id = "sub_paused_42"
    user.monthly_credit_cents = 500
    user.openrouter_limit_cents = 500
    session = _FakeSession(user=user)
    event = _sub_event(
        user.id,
        event_name="subscription_paused",
        status="paused",
        variant="Plus",
        sub_id="sub_paused_42",
    )
    await ls.process_event(event, session)
    assert user.plan == "free"
    assert user.billing_subscription_id == "sub_paused_42"  # preserved
    assert user.monthly_credit_cents == 0
    assert user.monthly_credit_resets_at is None
    assert user.pro_taster_quota_used_in_cycle == 0
    assert user.openrouter_limit_cents == 0


@pytest.mark.asyncio
async def test_subscription_paused_resumed_cancelled_round_trip() -> None:
    """MT-521: paused → resumed → cancelled lands at the right plan each step."""
    user = _make_user(plan="plus")
    user.billing_subscription_id = "sub_round_trip"
    user.monthly_credit_cents = 500
    session = _FakeSession(user=user)

    # 1) pause: plan→free, sub_id preserved.
    paused = _sub_event(
        user.id,
        event_name="subscription_paused",
        status="paused",
        variant="Plus",
        sub_id="sub_round_trip",
    )
    await ls.process_event(paused, session)
    assert user.plan == "free"
    assert user.billing_subscription_id == "sub_round_trip"

    # 2) resume: plan→plus via variant lookup; LS sends status=active.
    resumed = _sub_event(
        user.id,
        event_name="subscription_resumed",
        status="active",
        variant="Plus",
        sub_id="sub_round_trip",
    )
    await ls.process_event(resumed, session)
    assert user.plan == "plus"
    assert user.billing_subscription_id == "sub_round_trip"

    # 3) cancel: plan→free, sub_id cleared.
    cancelled = _sub_event(
        user.id,
        event_name="subscription_cancelled",
        status="cancelled",
        variant="Plus",
        sub_id="sub_round_trip",
    )
    await ls.process_event(cancelled, session)
    assert user.plan == "free"
    assert user.billing_subscription_id is None
    assert user.openrouter_limit_cents == 0


@pytest.mark.asyncio
async def test_subscription_expired_drops_user_to_free() -> None:
    """``subscription_expired`` (trial ended / grace over) → Free plan."""
    user = _make_user(plan="plus")
    user.billing_subscription_id = "sub_exp"
    session = _FakeSession(user=user)
    event = _sub_event(
        user.id,
        event_name="subscription_expired",
        status="cancelled",  # LS sometimes sends cancelled here
        variant="Plus",
        sub_id="sub_exp",
    )
    await ls.process_event(event, session)
    assert user.plan == "free"
    assert user.billing_subscription_id is None
    assert user.monthly_credit_cents == 0


@pytest.mark.asyncio
async def test_order_refunded_subscription_revokes_plan() -> None:
    """``order_refunded`` on a subscription kind drops user to Free."""
    user = _make_user(plan="plus")
    user.billing_subscription_id = "sub_refund"
    session = _FakeSession(user=user)
    event = {
        "meta": {
            "event_name": "order_refunded",
            "webhook_id": "wh_refund_1",
            "custom_data": {"user_id": str(user.id), "kind": "subscription"},
        },
        "data": {
            "id": "ref_001",
            "attributes": {
                "status": "refunded",
                "total": 900,
                "subtotal": 800,
                "tax": 100,
                "currency": "USD",
            },
        },
    }
    result = await ls.process_event(event, session)
    assert result["kind"] == "subscription"
    assert result["plan"] == "free"
    assert user.plan == "free"
    assert user.monthly_credit_cents == 0
    # Invoice snapshot should have negative amounts (ledger reversal).
    snap = session.added[0]
    assert snap.amount_paid_cents == -800
    assert snap.tax_cents == -100
    assert snap.gross_cents == -900
    assert snap.status == "refunded"


@pytest.mark.asyncio
async def test_subscription_payment_refunded_revokes_plan() -> None:
    """``subscription_payment_refunded`` also revokes the plan."""
    user = _make_user(plan="pro")
    session = _FakeSession(user=user)
    event = {
        "meta": {
            "event_name": "subscription_payment_refunded",
            "webhook_id": "wh_payref_1",
            "custom_data": {"user_id": str(user.id), "kind": "subscription"},
        },
        "data": {
            "id": "ref_002",
            "attributes": {
                "status": "refunded",
                "total": 1900,
                "subtotal": 1700,
                "tax": 200,
                "currency": "USD",
            },
        },
    }
    await ls.process_event(event, session)
    assert user.plan == "free"
    snap = session.added[0]
    assert snap.amount_paid_cents == -1700
    assert snap.gross_cents == -1900


@pytest.mark.asyncio
async def test_payment_success_records_net_tax_gross_split() -> None:
    """``subscription_payment_success`` records net/tax/gross separately."""
    user = _make_user(plan="plus")
    session = _FakeSession(user=user)
    event = {
        "meta": {
            "event_name": "subscription_payment_success",
            "webhook_id": "wh_pay_tax",
            "custom_data": {"user_id": str(user.id), "kind": "subscription"},
        },
        "data": {
            "type": "subscription-invoices",
            "id": "inv_tax_001",
            "attributes": {
                "status": "paid",
                "total": 1080,  # gross
                "subtotal": 900,  # net
                "tax": 180,  # tax
                "currency": "USD",
                "urls": {"invoice_url": "https://example.invoice/t"},
            },
        },
    }
    await ls.process_event(event, session)
    snap = session.added[0]
    assert snap.amount_paid_cents == 900  # net (our revenue)
    assert snap.tax_cents == 180  # LS-remitted
    assert snap.gross_cents == 1080  # customer paid
    assert snap.amount_due_cents == 1080  # gross for reconciliation


@pytest.mark.asyncio
async def test_order_refunded_wallet_topup_debit_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``order_refunded`` on wallet_topup logs and skips if MT-16 lacks debit."""
    from core.billing import wallet as _wallet

    user = _make_user(plan="free")
    session = _FakeSession(user=user)

    # Simulate wallet module present but missing the ``debit`` method.
    if hasattr(_wallet, "debit"):
        monkeypatch.delattr(_wallet, "debit")

    event = {
        "meta": {
            "event_name": "order_refunded",
            "webhook_id": "wh_topup_refund",
            "custom_data": {"user_id": str(user.id), "kind": "wallet_topup"},
        },
        "data": {
            "id": "ref_topup_1",
            "attributes": {
                "status": "refunded",
                "total": 500,
                "subtotal": 500,
                "currency": "USD",
            },
        },
    }
    result = await ls.process_event(event, session)
    # Must not raise; logs and records None for wallet_debited.
    assert result["kind"] == "wallet_topup"
    assert result["wallet_debited"] is None


@pytest.mark.asyncio
async def test_order_created_wallet_topup_captures_customer_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-71: wallet-only top-up must persist ``billing_customer_id``.

    Pre-fix: ``_handle_order_event`` ignored ``customer_id`` so users
    whose first LS purchase was a wallet top-up could never reach the
    portal (Manage billing button hidden, /billing/portal returned 409).
    Fix copies the id via SQL UPDATE so the row is updated even though
    the handler doesn't load the User into the ORM session.
    """
    from core.billing import wallet as _wallet

    user = _make_user(plan="free")
    session = _FakeSession(user=user)

    async def _stub_topup(**_kw: Any) -> int:
        return 0

    monkeypatch.setattr(_wallet, "topup", _stub_topup)

    event = {
        "meta": {
            "event_name": "order_created",
            "webhook_id": "wh_topup_capture",
            "custom_data": {"user_id": str(user.id), "kind": "wallet_topup"},
        },
        "data": {
            "id": "order_topup_capture",
            "attributes": {
                "status": "paid",
                "total": 2500,
                "subtotal": 2500,
                "currency": "USD",
                "customer_id": 6660002,
            },
        },
    }
    await ls.process_event(event, session)

    # The fake session captures every SQL execute; assert the UPDATE
    # for billing_customer_id ran with the LS customer id.
    capture_calls = [
        (sql, params)
        for sql, params in session.executed
        if "billing_customer_id" in sql.lower() and "update" in sql.lower()
    ]
    assert capture_calls, "Expected one UPDATE on billing_customer_id"
    _sql, params = capture_calls[0]
    assert params is not None
    assert params["cid"] == "6660002"
    assert params["uid"] == str(user.id)


@pytest.mark.asyncio
async def test_order_created_subscription_kind_also_captures_customer_id() -> None:
    """MT-71: subscription-kind orders also stamp ``billing_customer_id``.

    The ORM flip lives in ``_handle_subscription_event``; the order
    handler used to just write the snapshot. Now the order handler
    persists the id too so it lands even if a paired subscription
    event is delayed (or never fires for a one-time charge).
    """
    user = _make_user(plan="free")
    session = _FakeSession(user=user)
    event = {
        "meta": {
            "event_name": "order_created",
            "webhook_id": "wh_order_sub_capture",
            "custom_data": {"user_id": str(user.id), "kind": "subscription"},
        },
        "data": {
            "id": "order_sub_capture",
            "attributes": {
                "status": "paid",
                "total": 900,
                "currency": "USD",
                "customer_id": 6660003,
            },
        },
    }
    await ls.process_event(event, session)

    capture_calls = [
        (sql, params)
        for sql, params in session.executed
        if "billing_customer_id" in sql.lower() and "update" in sql.lower()
    ]
    assert capture_calls
    _, params = capture_calls[0]
    assert params is not None
    assert params["cid"] == "6660003"


@pytest.mark.asyncio
async def test_order_refunded_wallet_topup_invokes_wallet_debit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-72: ``order_refunded`` on wallet_topup must call ``wallet.debit``.

    Pre-fix: refund handler called a non-existent ``wallet.debit`` and
    swallowed the AttributeError, leaving the customer with both the
    refund AND the wallet credit. The fix lands ``wallet.debit`` as a
    first-class primitive; this test pins that the handler invokes it
    with the right args.
    """
    from core.billing import wallet as _wallet

    user = _make_user(plan="free")
    session = _FakeSession(user=user)
    captured: dict[str, Any] = {}

    async def _stub_debit(
        *,
        session: Any,
        user_id: UUID,
        amount_cents: int,
        ref_table: str | None = None,
        ref_id: str | None = None,
        reason: str | None = None,
    ) -> int:
        captured["user_id"] = user_id
        captured["amount_cents"] = amount_cents
        captured["ref_table"] = ref_table
        captured["ref_id"] = ref_id
        captured["reason"] = reason
        return 0

    monkeypatch.setattr(_wallet, "debit", _stub_debit)

    event = {
        "meta": {
            "event_name": "order_refunded",
            "webhook_id": "wh_topup_refund_real",
            "custom_data": {"user_id": str(user.id), "kind": "wallet_topup"},
        },
        "data": {
            "id": "ref_topup_real",
            "attributes": {
                "status": "refunded",
                "total": 2500,
                "subtotal": 2500,
                "currency": "USD",
            },
        },
    }
    result = await ls.process_event(event, session)
    assert result["kind"] == "wallet_topup"
    assert result["wallet_debited"] == 2500
    assert captured["user_id"] == user.id
    assert captured["amount_cents"] == 2500
    assert captured["ref_id"] == "ref_topup_real"
    assert captured["ref_table"] == "invoice_snapshots"
    assert "refund:order_refunded:ref_topup_real" in (captured["reason"] or "")


@pytest.mark.asyncio
async def test_subscription_created_uses_created_at_not_renews_at() -> None:
    """MT-73: ``plan_started_at`` reads LS ``created_at``, not ``renews_at``.

    Pre-fix the handler stamped ``plan_started_at = renews_at`` (≈ now+30d
    for a fresh monthly sub), pushing
    :func:`core.billing.wallet._resolve_taster_quota` into negative-index
    territory so a brand-new Plus user got ``decay[-1] == decay[2] == 10``
    (the cycle-3 cliff) instead of the intended cycle-1 cap (30).
    """
    from datetime import UTC, datetime, timedelta

    user = _make_user(plan="free")
    session = _FakeSession(user=user)
    fixed_created = "2026-04-20T12:00:00Z"
    event = _sub_event(user.id, event_name="subscription_created", variant="Plus")
    event["data"]["attributes"]["created_at"] = fixed_created
    await ls.process_event(event, session)

    assert user.plan_started_at is not None
    expected = datetime.fromisoformat(fixed_created.replace("Z", "+00:00"))
    assert user.plan_started_at == expected, (
        f"plan_started_at must match LS created_at, got {user.plan_started_at!r}"
    )

    # Belt-and-braces: a future stamp clamps to ``now()`` so a corrupt
    # LS replay cannot lock the user into the cycle-3 cliff.
    user2 = _make_user(plan="free")
    session2 = _FakeSession(user=user2)
    future_event = _sub_event(
        user2.id,
        event_name="subscription_created",
        variant="Plus",
    )
    future_event["data"]["attributes"]["created_at"] = (
        datetime.now(UTC) + timedelta(days=400)
    ).isoformat()
    await ls.process_event(future_event, session2)
    assert user2.plan_started_at is not None
    assert user2.plan_started_at <= datetime.now(UTC) + timedelta(seconds=5)


# ---------------------------------------------------------------------------
# MT-522 — failure-path inbox INSERT must persist the original payload + kind
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mark_inbox_processed_failure_persists_payload() -> None:
    """MT-522: failure-path INSERT carries original payload + kind, not '{}'.

    Pre-fix: ``mark_inbox_processed(error=…)`` always wrote
    ``payload='{}'::jsonb, kind=NULL`` so an admin retry had nothing to
    dispatch and duplicate-detection was permanently broken for that
    event_id (the dedup row existed but was empty).

    The fix: pass the original ``payload`` + ``kind`` through to the
    failure INSERT so the row stays dispatchable.
    """
    session = _FakeSession(user=None)
    payload = {
        "meta": {"event_name": "subscription_created", "webhook_id": "wh_x"},
        "data": {"id": "sub_1", "attributes": {"variant_name": "Plus"}},
    }
    await ls.mark_inbox_processed(
        session,
        event_id="wh_x",
        provider="lemonsqueezy",
        error="boom",
        kind="subscription",
        payload=payload,
    )
    # Find the INSERT call and assert payload/kind made it onto the bind.
    inserts = [
        params
        for sql, params in session.executed
        if "insert into webhook_inbox" in sql.lower()
    ]
    assert inserts, "failure path must run the upsert INSERT"
    bind = inserts[-1] or {}
    assert bind.get("kind") == "subscription"
    # ``payload`` is JSON-encoded for the JSONB cast; round-trip it back.
    import json as _json

    assert _json.loads(bind["payload"]) == payload
    assert bind.get("error") == "boom"


@pytest.mark.asyncio
async def test_mark_inbox_processed_success_keeps_existing_payload() -> None:
    """Success branch: stamp ``processed_at`` only — never INSERT."""
    session = _FakeSession(user=None)
    await ls.mark_inbox_processed(
        session,
        event_id="wh_y",
        provider="lemonsqueezy",
    )
    sqls = [sql.lower() for sql, _ in session.executed]
    assert any("update webhook_inbox set processed_at" in s for s in sqls)
    assert not any("insert into webhook_inbox" in s for s in sqls)


@pytest.mark.asyncio
async def test_mark_inbox_processed_failure_with_no_payload_defaults_empty() -> None:
    """Backwards-compat: callers without a payload still get an upsert."""
    session = _FakeSession(user=None)
    await ls.mark_inbox_processed(
        session,
        event_id="wh_z",
        provider="lemonsqueezy",
        error="boom",
    )
    inserts = [
        params
        for sql, params in session.executed
        if "insert into webhook_inbox" in sql.lower()
    ]
    assert inserts, "failure path still INSERTs even without payload arg"
    import json as _json

    assert _json.loads(inserts[-1]["payload"]) == {}
