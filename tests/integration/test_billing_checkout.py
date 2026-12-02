"""Integration tests for ``POST /billing/{checkout,portal}`` (MT-09).

The Lemon Squeezy REST API is fully stubbed via ``respx`` — per the
ticket's "no real LS API calls in tests" prohibition. The auth dep is
overridden with a synthetic ``User`` so the route's ``current_user``
arrives without a real JWT.

Covered:

* ``POST /billing/checkout`` — happy path returns the LS-supplied URL.
* ``POST /billing/checkout`` — invalid plan_or_topup token → 422.
* ``POST /billing/checkout`` — missing variant id → 503.
* ``POST /billing/checkout`` — already-on-plan → 409.
* ``POST /billing/portal``   — no billing_customer_id → 409.
* ``POST /billing/portal``   — happy path returns LS portal URL with
  the operator's return_url appended.
* ``POST /webhooks/billing`` — bad signature → 400; valid signature on
  an unknown event → 200 ``deduped: false``.
"""

from __future__ import annotations

from collections.abc import Iterator
import hashlib
import hmac
import json
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
import respx

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.routes.billing import router as billing_router
from api.routes.billing_webhook import router as webhook_router
from core.config import _clear_user_caches
from core.db.models import User


# Billing is off by default (HIREEX_BILLING__PROVIDER=none); these tests exercise the Lemon Squeezy routes.
pytestmark = pytest.mark.usefixtures("billing_lemonsqueezy")

_WEBHOOK_SECRET = "test-webhook-secret-min-32-bytes-please"


@pytest.fixture(autouse=True)
def _patch_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Wire the LS env vars + clear the per-user settings TTL cache."""
    monkeypatch.setenv("LEMONSQUEEZY_API_KEY", "test-api-key")
    monkeypatch.setenv("LEMONSQUEEZY_WEBHOOK_SECRET", _WEBHOOK_SECRET)
    monkeypatch.setenv("LEMONSQUEEZY_STORE_ID", "test-store-1")
    monkeypatch.setenv("LEMONSQUEEZY_PLUS_VARIANT_ID", "1001")
    monkeypatch.setenv("LEMONSQUEEZY_PRO_VARIANT_ID", "1002")
    monkeypatch.setenv("LEMONSQUEEZY_NERD_PACK_VARIANT_ID", "")  # not seeded
    _clear_user_caches()
    yield
    _clear_user_caches()


def _free_user() -> User:
    return User(
        id=uuid4(),
        email="alice@example.com",
        plan="free",
    )


def _plus_user() -> User:
    return User(
        id=uuid4(),
        email="bob@example.com",
        plan="plus",
        billing_customer_id="cust_77",
    )


@pytest.fixture
def app() -> FastAPI:
    """Mount the billing routers with auth + DB stubbed in."""
    test_app = FastAPI()
    test_app.include_router(billing_router)
    test_app.include_router(webhook_router)

    async def _fake_db() -> Any:
        # The webhook test that exercises ``insert_inbox_event`` will
        # supply its own session via dependency_overrides; checkout /
        # portal don't actually touch the DB.
        class _N:
            async def execute(self, *_a: Any, **_k: Any) -> Any:
                class _R:
                    def fetchone(self) -> Any:
                        return None

                    def first(self) -> Any:
                        return None

                return _R()

            async def commit(self) -> None: ...
            async def rollback(self) -> None: ...
            def add(self, _o: Any) -> None: ...
            async def flush(self) -> None: ...

        yield _N()

    test_app.dependency_overrides[get_db] = _fake_db
    return test_app


def _override_user(app: FastAPI, user: User) -> None:
    """Pin ``get_current_user`` to ``user`` for this app instance."""
    app.dependency_overrides[get_current_user] = lambda: user


def test_checkout_happy_path_returns_ls_url(app: FastAPI) -> None:
    user = _free_user()
    _override_user(app, user)
    with respx.mock(assert_all_called=True) as mock:
        mock.post("https://api.lemonsqueezy.com/v1/checkouts").mock(
            return_value=httpx.Response(
                201,
                json={
                    "data": {
                        "type": "checkouts",
                        "id": "ck_xyz",
                        "attributes": {
                            "url": "https://pay.example.com/checkout/abc123",
                        },
                    },
                },
            ),
        )
        with TestClient(app) as client:
            r = client.post(
                "/billing/checkout",
                json={"plan_or_topup": "plus"},
            )
    assert r.status_code == 200, r.text
    assert r.json()["url"] == "https://pay.example.com/checkout/abc123"


def test_checkout_rejects_unknown_token(app: FastAPI) -> None:
    _override_user(app, _free_user())
    with TestClient(app) as client:
        r = client.post(
            "/billing/checkout",
            json={"plan_or_topup": "lifetime"},
        )
    assert r.status_code == 422


def test_checkout_returns_503_when_variant_unset(app: FastAPI) -> None:
    """Operator hasn't run the seed script → 503, not a 500 stack trace."""
    _override_user(app, _free_user())
    with TestClient(app) as client:
        r = client.post(
            "/billing/checkout",
            json={"plan_or_topup": "nerd_pack"},
        )
    assert r.status_code == 503
    assert "seed_lemonsqueezy" in r.json()["detail"]


def test_checkout_attaches_existing_customer_relationship(app: FastAPI) -> None:
    """MT-529: when ``user.billing_customer_id`` is set, the LS payload
    must include ``relationships.customer`` so a returning shopper does
    not pile up a fresh LS customer record per checkout click."""
    user = User(
        id=uuid4(),
        email="returning@example.com",
        plan="free",
        billing_customer_id="cust_existing_42",
    )
    _override_user(app, user)
    captured: list[dict[str, Any]] = []

    def _capture(request: httpx.Request) -> httpx.Response:
        import json as _json

        captured.append(_json.loads(request.content))
        return httpx.Response(
            201,
            json={
                "data": {
                    "type": "checkouts",
                    "id": "ck_xyz",
                    "attributes": {
                        "url": "https://pay.example.com/checkout/abc",
                    },
                },
            },
        )

    with respx.mock(assert_all_called=True) as mock:
        mock.post(
            "https://api.lemonsqueezy.com/v1/checkouts",
        ).mock(side_effect=_capture)
        with TestClient(app) as client:
            r = client.post(
                "/billing/checkout",
                json={"plan_or_topup": "plus"},
            )
    assert r.status_code == 200, r.text
    assert captured, "respx never captured the LS request"
    rels = captured[0]["data"]["relationships"]
    assert "customer" in rels, (
        "MT-529: a user with billing_customer_id must attach the "
        "customer relationship so LS does not create a duplicate record"
    )
    assert rels["customer"]["data"] == {
        "type": "customers",
        "id": "cust_existing_42",
    }


def test_checkout_omits_customer_when_none_recorded(app: FastAPI) -> None:
    """First-time user (no billing_customer_id) → no customer relationship
    in the LS payload (LS creates a new customer keyed by email)."""
    user = User(id=uuid4(), email="first@example.com", plan="free")
    _override_user(app, user)
    captured: list[dict[str, Any]] = []

    def _capture(request: httpx.Request) -> httpx.Response:
        import json as _json

        captured.append(_json.loads(request.content))
        return httpx.Response(
            201,
            json={
                "data": {
                    "type": "checkouts",
                    "id": "ck_first",
                    "attributes": {"url": "https://pay.example.com/checkout/x"},
                },
            },
        )

    with respx.mock(assert_all_called=True) as mock:
        mock.post(
            "https://api.lemonsqueezy.com/v1/checkouts",
        ).mock(side_effect=_capture)
        with TestClient(app) as client:
            r = client.post(
                "/billing/checkout",
                json={"plan_or_topup": "plus"},
            )
    assert r.status_code == 200, r.text
    rels = captured[0]["data"]["relationships"]
    assert "customer" not in rels, (
        "first-time user must not include a customer relationship — "
        "LS creates the customer record from the email field"
    )


def test_checkout_409_when_already_on_plan(app: FastAPI) -> None:
    _override_user(app, _plus_user())
    with TestClient(app) as client:
        r = client.post(
            "/billing/checkout",
            json={"plan_or_topup": "plus"},
        )
    assert r.status_code == 409


def test_portal_409_when_no_customer(app: FastAPI) -> None:
    _override_user(app, _free_user())
    with TestClient(app) as client:
        r = client.post("/billing/portal", json={})
    assert r.status_code == 409


def test_portal_happy_path(app: FastAPI) -> None:
    user = _plus_user()
    _override_user(app, user)
    with respx.mock(assert_all_called=True) as mock:
        mock.get(
            f"https://api.lemonsqueezy.com/v1/customers/{user.billing_customer_id}",
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "data": {
                        "type": "customers",
                        "id": user.billing_customer_id,
                        "attributes": {
                            "urls": {
                                "customer_portal": "https://pay.example.com/billing/p/secret",
                            },
                        },
                    },
                },
            ),
        )
        with TestClient(app) as client:
            r = client.post("/billing/portal", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["url"].startswith("https://pay.example.com/billing/p/secret")
    assert "return_url=" in body["url"]


def _sign(body: bytes) -> str:
    return hmac.new(_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()


def _now_iso() -> str:
    """MT-523: emit a fresh ISO-8601 ``created_at`` for webhook fixtures.

    The freshness gate now rejects KNOWN LS event names without a
    parseable timestamp, so test bodies dispatching real LS event names
    must include one inside the 5 min freshness window.
    """
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def test_webhook_invalid_signature_returns_400(app: FastAPI) -> None:
    payload = {"meta": {"event_name": "subscription_created"}}
    body = json.dumps(payload).encode()
    with TestClient(app) as client:
        r = client.post(
            "/webhooks/billing",
            content=body,
            headers={"X-Signature": "deadbeef" * 8, "content-type": "application/json"},
        )
    assert r.status_code == 400


def test_webhook_unknown_event_returns_200_no_dispatch(app: FastAPI) -> None:
    """Valid signature but no event_id → handler accepts and treats as ignored.

    The dispatcher returns ``{"ignored": True}`` for an unknown event
    name; the route surfaces it as a 200 because the LS retry policy is
    "200 = stop retrying". Ignored ≠ failure.
    """
    payload = {"meta": {"event_name": "subscription.test"}, "data": {}}
    body = json.dumps(payload).encode()
    with TestClient(app) as client:
        r = client.post(
            "/webhooks/billing",
            content=body,
            headers={"X-Signature": _sign(body), "content-type": "application/json"},
        )
    assert r.status_code == 200, r.text
    assert r.json()["received"] is True


def test_webhook_redelivery_resumes_when_prior_attempt_unprocessed(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Crash-recovery path: an inbox row with ``processed_at IS NULL`` must
    cause re-dispatch on redelivery, not a silent ``deduped: True`` no-op.

    Without this check a server crash between the inbox insert and the
    handler completion permanently drops the side effects on retry.
    """
    from core.billing import lemonsqueezy as ls

    # Simulate an existing-but-unprocessed inbox row: ``insert_inbox_event``
    # returns False (conflict) and ``is_inbox_processed`` returns False.
    async def _fake_insert(*_a: Any, **_k: Any) -> bool:
        return False

    async def _fake_is_processed(*_a: Any, **_k: Any) -> bool:
        return False

    process_calls: list[dict[str, Any]] = []

    async def _fake_process(event: dict[str, Any], _session: Any) -> dict[str, Any]:
        process_calls.append(event)
        return {"replayed": True}

    async def _fake_mark(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(ls, "insert_inbox_event", _fake_insert)
    monkeypatch.setattr(ls, "is_inbox_processed", _fake_is_processed)
    monkeypatch.setattr(ls, "process_event", _fake_process)
    monkeypatch.setattr(ls, "mark_inbox_processed", _fake_mark)

    payload = {
        "meta": {
            "event_name": "subscription_created",
            "webhook_id": "wh_redelivery_xyz",
        },
        "data": {"id": "sub_1", "attributes": {"created_at": _now_iso()}},
    }
    body = json.dumps(payload).encode()
    with TestClient(app) as client:
        r = client.post(
            "/webhooks/billing",
            content=body,
            headers={
                "X-Signature": _sign(body),
                "content-type": "application/json",
            },
        )
    assert r.status_code == 200, r.text
    # Critical: the handler ran (NOT a deduped no-op).
    assert len(process_calls) == 1
    assert r.json().get("result") == {"replayed": True}


def test_webhook_redelivery_skips_when_already_processed(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A truly-finished prior delivery → ``deduped: True`` and no re-dispatch."""
    from core.billing import lemonsqueezy as ls

    async def _fake_insert(*_a: Any, **_k: Any) -> bool:
        return False

    async def _fake_is_processed(*_a: Any, **_k: Any) -> bool:
        return True

    process_calls: list[dict[str, Any]] = []

    async def _fake_process(event: dict[str, Any], _session: Any) -> dict[str, Any]:
        process_calls.append(event)
        return {"unexpected": True}

    monkeypatch.setattr(ls, "insert_inbox_event", _fake_insert)
    monkeypatch.setattr(ls, "is_inbox_processed", _fake_is_processed)
    monkeypatch.setattr(ls, "process_event", _fake_process)

    payload = {
        "meta": {
            "event_name": "subscription_created",
            "webhook_id": "wh_already_done",
        },
        "data": {"id": "sub_2", "attributes": {"created_at": _now_iso()}},
    }
    body = json.dumps(payload).encode()
    with TestClient(app) as client:
        r = client.post(
            "/webhooks/billing",
            content=body,
            headers={
                "X-Signature": _sign(body),
                "content-type": "application/json",
            },
        )
    assert r.status_code == 200, r.text
    assert r.json() == {"received": True, "deduped": True}
    assert process_calls == []


def test_webhook_lock_contention_returns_409(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-70: Concurrent worker holds the advisory lock → 409 + no dispatch.

    Pre-fix: two concurrent identical deliveries both passed the inbox
    dedup gate (one inserted; the other read processed_at IS NULL and
    re-dispatched), causing a plan change to apply twice or the refund
    handler to run twice. The advisory lock now serialises them; the
    second worker bails fast with 409 and LS retries with backoff after
    the first has committed processed_at.
    """
    from api.routes import billing_webhook as wh
    from core.billing import lemonsqueezy as ls

    process_calls: list[dict[str, Any]] = []

    async def _fake_process(event: dict[str, Any], _session: Any) -> dict[str, Any]:
        process_calls.append(event)
        return {"shouldnt_run": True}

    async def _fake_lock(_session: Any, *, provider: str, event_id: str) -> bool:
        return False  # simulate the contention case

    monkeypatch.setattr(ls, "process_event", _fake_process)
    monkeypatch.setattr(wh, "_try_advisory_lock", _fake_lock)

    payload = {
        "meta": {
            "event_name": "subscription_created",
            "webhook_id": "wh_concurrent_xyz",
        },
        "data": {"id": "sub_lock", "attributes": {"created_at": _now_iso()}},
    }
    body = json.dumps(payload).encode()
    with TestClient(app) as client:
        r = client.post(
            "/webhooks/billing",
            content=body,
            headers={
                "X-Signature": _sign(body),
                "content-type": "application/json",
            },
        )
    assert r.status_code == 409, r.text
    assert process_calls == []  # critical: NO double-dispatch
