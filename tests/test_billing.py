"""Billing: disabled defaults, plans, entitlements, wallet, signatures, referrals.

The suite runs against the migrated schema as the non-superuser application role,
so row-level security is exercised for real. It never reaches a provider: the
configured provider is the deterministic fake, and the LemonSqueezy adapter is
only driven through an httpx mock transport to prove its failure is reported
instead of a fake success.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.db import close_database, configure_database
from app.main import create_app
from app.routes.billing import router as billing_router
from app.services import billing
from app.services.billing import BillingConfig, BillingError
from test_identity_db import identity_database as identity_database  # noqa: F401
from test_identity_db import postgres_database as postgres_database  # noqa: F401

SECRET = "whsec_synthetic_billing_secret"


@pytest.fixture
async def billing_database(identity_database: str) -> AsyncIterator[str]:
    await close_database()
    configure_database(identity_database, runtime_role="hireex_app")
    try:
        yield identity_database
    finally:
        await close_database()


def _config(**overrides: Any) -> BillingConfig:
    values: dict[str, Any] = {
        "provider": "fake",
        "webhook_secret": SECRET,
        "topup_amounts_cents": (500, 1000, 2000),
        "referrals_enabled": False,
        "referral_payout_cents": 0,
        "quarterly_enabled": False,
    }
    values.update(overrides)
    return BillingConfig(**values)


def _app(url: str, data_dir: Path, config: BillingConfig | None = None) -> Any:
    app = create_app(
        Settings(database_url=url, local_single_user=True),
        require_web=False,
        data_dir=data_dir,
    )
    app.state.billing = config or BillingConfig()
    app.include_router(billing_router)
    return app


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    )


def _user_ref(user_id: UUID, *, owner: bool = False) -> Any:
    """A detached identity for direct service calls.

    Reading another account through a plain session is impossible under
    row-level security by design, so service-level tests construct the identity
    the verifier would have produced.
    """

    from app.tables.identity import User

    return User(id=user_id, is_owner=owner, role="member", status="active")


async def _seed_user(url: str, email: str) -> UUID:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            row = (
                await connection.execute(
                    text(
                        "INSERT INTO users (email, role) VALUES (:email, 'member') "
                        "RETURNING id"
                    ),
                    {"email": email},
                )
            ).one()
            return row.id
    finally:
        await engine.dispose()


def _sign(body: bytes, secret: str = SECRET) -> dict[str, str]:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return {"x-signature": digest}


def _event(
    name: str,
    event_id: str,
    user_id: UUID,
    *,
    plan_key: str | None = None,
    resource_id: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    custom: dict[str, Any] = {"user_id": str(user_id)}
    if plan_key is not None:
        custom["plan_key"] = plan_key
    return {
        "meta": {"event_name": name, "webhook_id": event_id, "custom_data": custom},
        "data": {"id": resource_id or event_id, "type": "events", "attributes": attributes or {}},
    }


async def _deliver(client: httpx.AsyncClient, payload: dict[str, Any], secret: str = SECRET) -> Any:
    body = json.dumps(payload).encode("utf-8")
    return await client.post(
        "/api/billing/webhook", content=body, headers=_sign(body, secret)
    )


PIUS = {
    "key": "plus",
    "name": "Plus",
    "description": "Synthetic $9 plan",
    "price_cents": 900,
    "credit_cents": 500,
    "features": ["scores", "discovery"],
    "limits": {"discovery_runs": 10},
    "provider_variant_id": "variant_plus",
    "sort_order": 1,
}
PRO = {
    "key": "pro",
    "name": "Pro",
    "description": "Synthetic $29 plan",
    "price_cents": 2900,
    "credit_cents": 2500,
    "features": ["scores", "discovery", "automation"],
    "limits": {"discovery_runs": 100},
    "provider_variant_id": "variant_pro",
    "sort_order": 2,
}


async def _configure_plans(client: httpx.AsyncClient, plans: list[dict[str, Any]]) -> None:
    response = await client.put("/api/admin/billing/plans", json={"plans": plans})
    assert response.status_code == 200, response.text


async def test_default_installation_reports_not_configured(
    billing_database: str, tmp_path: Path
) -> None:
    app = _app(billing_database, tmp_path)
    async with _client(app) as client:
        pricing = await client.get("/api/pricing")
        assert pricing.status_code == 200
        body = pricing.json()
        assert body["enabled"] is False
        assert body["provider"] == "none"
        assert body["reason"] == "provider_not_configured"
        assert body["plans"] == []

        status = await client.get("/api/billing/status")
        assert status.status_code == 200
        assert status.json()["enabled"] is False
        assert status.json()["entitlements"]["plan_key"] == "free"

        checkout = await client.post("/api/billing/checkout", json={"plan_key": "plus"})
        assert checkout.status_code == 404
        assert checkout.json()["detail"] == "billing is not configured"

        topup = await client.post("/api/billing/topup", json={"amount_cents": 500})
        assert topup.status_code == 404

        webhook = await _deliver(
            client, _event("order_created", "evt-disabled", UUID(int=1))
        )
        assert webhook.status_code == 404


async def test_plan_configuration_is_public_read_and_admin_only_write(
    billing_database: str, tmp_path: Path
) -> None:
    app = _app(billing_database, tmp_path, _config())
    async with _client(app) as client:
        await _configure_plans(client, [PRO, PIUS])

        pricing = (await client.get("/api/pricing")).json()
        assert pricing["enabled"] is True
        assert [plan["key"] for plan in pricing["plans"]] == ["plus", "pro"]
        assert [(plan["price_cents"], plan["credit_cents"]) for plan in pricing["plans"]] == [
            (900, 500),
            (2900, 2500),
        ]
        assert pricing["quarterly_enabled"] is False

        invalid = await client.put(
            "/api/admin/billing/plans",
            json={"plans": [{**PIUS, "key": "Bad Key"}]},
        )
        assert invalid.status_code == 422

        duplicate = await client.put(
            "/api/admin/billing/plans", json={"plans": [PIUS, PIUS]}
        )
        assert duplicate.status_code == 422
        assert duplicate.json()["detail"] == "plan keys must be unique"

    member = await _seed_user(billing_database, "member@example.test")
    member_row = _user_ref(member)
    with pytest.raises(BillingError) as refused:
        await billing.configure_plans(member_row, _config(), [billing.PlanConfig(**PIUS)])
    assert refused.value.status_code == 403


async def test_checkout_and_portal_use_the_configured_provider(
    billing_database: str, tmp_path: Path
) -> None:
    app = _app(billing_database, tmp_path, _config())
    async with _client(app) as client:
        await _configure_plans(client, [PIUS, {**PIUS, "key": "quarterly", "interval": "quarter"}])

        checkout = await client.post("/api/billing/checkout", json={"plan_key": "plus"})
        assert checkout.status_code == 200
        assert checkout.json()["url"].startswith("https://checkout.fake-billing.test/plus")

        unknown = await client.post("/api/billing/checkout", json={"plan_key": "nope"})
        assert unknown.status_code == 404
        assert unknown.json()["detail"] == "unknown plan"

        quarterly = await client.post(
            "/api/billing/checkout", json={"plan_key": "quarterly"}
        )
        assert quarterly.status_code == 409

        portal = await client.post("/api/billing/portal")
        assert portal.status_code == 200
        assert portal.json()["url"].startswith("https://portal.fake-billing.test/")

        topup = await client.post("/api/billing/topup", json={"amount_cents": 750})
        assert topup.status_code == 422
        allowed = await client.post("/api/billing/topup", json={"amount_cents": 1000})
        assert allowed.status_code == 200


async def test_lemon_squeezy_failure_is_reported_and_never_faked(
    billing_database: str, tmp_path: Path
) -> None:
    unconfigured = _config(provider="lemonsqueezy", api_key=None, store_id=None)
    app = _app(billing_database, tmp_path, unconfigured)
    async with _client(app) as client:
        await _configure_plans(client, [PIUS])
        checkout = await client.post("/api/billing/checkout", json={"plan_key": "plus"})
        assert checkout.status_code == 404
        pricing = (await client.get("/api/pricing")).json()
        assert pricing["enabled"] is False
        assert pricing["provider"] == "lemonsqueezy"

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"errors": [{"detail": "upstream down"}]})

    configured = _config(provider="lemonsqueezy", api_key="ls_test", store_id="42")
    app = _app(billing_database, tmp_path, configured)
    app.state.billing_transport = httpx.MockTransport(failing)
    async with _client(app) as client:
        checkout = await client.post("/api/billing/checkout", json={"plan_key": "plus"})
        assert checkout.status_code == 502
        assert checkout.json()["detail"] == "billing provider rejected the request"

    def working(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer ls_test"
        return httpx.Response(
            201,
            json={"data": {"attributes": {"url": "https://hireex.lemonsqueezy.com/checkout/1"}}},
        )

    app.state.billing_transport = httpx.MockTransport(working)
    async with _client(app) as client:
        checkout = await client.post("/api/billing/checkout", json={"plan_key": "plus"})
        assert checkout.status_code == 200
        assert checkout.json()["url"] == "https://hireex.lemonsqueezy.com/checkout/1"


async def test_webhook_signature_entitlements_wallet_rollover_and_refund(
    billing_database: str, tmp_path: Path
) -> None:
    app = _app(billing_database, tmp_path, _config())
    async with _client(app) as client:
        await _configure_plans(client, [PIUS, PRO])
        account = (await client.get("/api/account")).json()
        user_id = UUID(account["id"])

        forged = await _deliver(
            client,
            _event("subscription_created", "evt-forged", user_id, plan_key="plus"),
            secret="not-the-secret",
        )
        assert forged.status_code == 401

        created = _event(
            "subscription_created",
            "sub_1",
            user_id,
            plan_key="plus",
            attributes={"created_at": "2026-12-01T00:00:00Z", "renews_at": "2027-01-01T00:00:00Z"},
        )
        first = await _deliver(client, created)
        assert first.status_code == 200, first.text
        assert first.json()["status"] == "processed"
        replay = await _deliver(client, created)
        assert replay.json()["status"] == "duplicate"

        status = (await client.get("/api/billing/status")).json()
        assert status["plan_key"] == "plus"
        assert status["plan_status"] == "active"
        assert status["credit_cents"] == 500
        assert status["entitlements"]["features"] == ["scores", "discovery"]

        # Same period re-delivered under a new event id must not grant twice.
        same_period = _event(
            "subscription_updated",
            "sub_1_update",
            user_id,
            plan_key="plus",
            resource_id="sub_1",
            attributes={"created_at": "2026-12-01T00:00:00Z"},
        )
        assert (await _deliver(client, same_period)).json()["status"] == "processed"
        assert (await client.get("/api/billing/status")).json()["credit_cents"] == 500

        for index, month in enumerate(("2026-12-02", "2026-12-03", "2026-12-04"), start=1):
            renewal = _event(
                "subscription_updated",
                f"sub_1_renewal_{index}",
                user_id,
                plan_key="plus",
                resource_id="sub_1",
                attributes={"created_at": f"{month}T00:00:00Z"},
            )
            assert (await _deliver(client, renewal)).json()["status"] == "processed"

        # 3 x $5 rollover cap, never more.
        assert (await client.get("/api/billing/status")).json()["credit_cents"] == 1500

        order = _event("order_created", "order_7", user_id, attributes={"total": 1000})
        assert (await _deliver(client, order)).json()["status"] == "processed"
        assert (await _deliver(client, order)).json()["status"] == "duplicate"
        assert (await client.get("/api/billing/status")).json()["wallet_cents"] == 1000

        # Credit is consumed before wallet.
        owner = _user_ref(user_id, owner=True)
        wallet_part = await billing.charge_usage(owner, 1800, "usage:run:1")
        assert wallet_part == 300
        account_view = (await client.get("/api/billing/account")).json()
        assert account_view["credit_cents"] == 0
        assert account_view["wallet_cents"] == 700
        assert account_view["receipts"][0]["kind"] == "usage"

        refunded = await billing.refund_usage(owner, "usage:run:1")
        assert refunded == 1800
        assert await billing.refund_usage(owner, "usage:run:1") == 0
        restored = (await client.get("/api/billing/status")).json()
        assert restored["credit_cents"] == 1500
        assert restored["wallet_cents"] == 1000

        refund_event = _event(
            "order_refunded",
            "order_7_refund",
            user_id,
            resource_id="order_7",
            attributes={"total": 1000},
        )
        assert (await _deliver(client, refund_event)).json()["status"] == "processed"
        assert (await _deliver(client, refund_event)).json()["status"] == "duplicate"
        assert (await client.get("/api/billing/status")).json()["wallet_cents"] == 0

        ignored = await _deliver(
            client, _event("license_key_created", "evt-unknown", user_id)
        )
        assert ignored.json()["status"] == "ignored"


async def test_second_user_wallet_and_plan_stay_isolated(
    billing_database: str, tmp_path: Path
) -> None:
    app = _app(billing_database, tmp_path, _config())
    other = await _seed_user(billing_database, "other@example.test")
    async with _client(app) as client:
        await _configure_plans(client, [PIUS])
        owner = UUID((await client.get("/api/account")).json()["id"])
        await _deliver(
            client,
            _event(
                "subscription_created",
                "sub_owner",
                owner,
                plan_key="plus",
                attributes={"created_at": "2026-12-01T00:00:00Z"},
            ),
        )

    other_row = _user_ref(other)
    other_status = await billing.status(other_row, _config())
    assert other_status.plan_key is None
    assert other_status.credit_cents == 0
    assert other_status.wallet_cents == 0

    with pytest.raises(BillingError) as refused:
        await billing.charge_usage(other_row, 100, "usage:other:1")
    assert refused.value.status_code == 402


async def test_referrals_are_disabled_by_default_and_pay_only_when_configured(
    billing_database: str, tmp_path: Path
) -> None:
    second = await _seed_user(billing_database, "referred@example.test")
    app = _app(billing_database, tmp_path, _config())
    async with _client(app) as client:
        view = (await client.get("/api/billing/referrals")).json()
        assert view["enabled"] is False
        referrer_code = view["code"]
        owner_id = UUID((await client.get("/api/account")).json()["id"])

    referrer = _user_ref(owner_id, owner=True)
    referred = _user_ref(second)

    with pytest.raises(BillingError) as disabled:
        await billing.redeem_referral(referred, _config(), referrer_code)
    assert disabled.value.status_code == 409

    enabled = _config(referrals_enabled=True, referral_payout_cents=0)
    view = await billing.redeem_referral(referred, enabled, referrer_code)
    assert view.enabled is True
    assert view.redeemed is True
    assert (await billing.status(referrer, enabled)).credit_cents == 0

    with pytest.raises(BillingError) as duplicate:
        await billing.redeem_referral(referred, enabled, referrer_code)
    assert duplicate.value.status_code == 409
    with pytest.raises(BillingError) as own:
        await billing.redeem_referral(referrer, enabled, referrer_code)
    assert own.value.status_code == 409
    with pytest.raises(BillingError) as unknown:
        await billing.redeem_referral(referrer, enabled, "HXNOTREAL")
    assert unknown.value.status_code == 404

    third = await _seed_user(billing_database, "third@example.test")
    third_row = _user_ref(third)
    paid = _config(referrals_enabled=True, referral_payout_cents=300)
    await billing.redeem_referral(third_row, paid, referrer_code)
    assert (await billing.status(referrer, paid)).credit_cents == 300


async def test_admin_billing_view_reports_configuration_without_secrets(
    billing_database: str, tmp_path: Path
) -> None:
    app = _app(billing_database, tmp_path, _config())
    async with _client(app) as client:
        await _configure_plans(client, [PIUS])
        overview = await client.get("/api/admin/billing")
        assert overview.status_code == 200
        body = overview.json()
        assert body["configured"] is True
        assert body["webhook_secret_configured"] is True
        assert body["webhook_header"] == "x-signature"
        assert SECRET not in overview.text
        assert [plan["key"] for plan in body["plans"]] == ["plus"]

        owner = UUID((await client.get("/api/account")).json()["id"])
        await _deliver(
            client,
            _event("order_created", "order_admin", owner, attributes={"total": 500}),
        )
        events = (await client.get("/api/admin/billing/webhooks")).json()
        assert events[0]["event_name"] == "order_created"
        assert events[0]["provider"] == "fake"

    member = await _seed_user(billing_database, "viewer@example.test")
    member_row = _user_ref(member)
    with pytest.raises(BillingError) as refused:
        await billing.webhook_events(member_row)
    assert refused.value.status_code == 403
