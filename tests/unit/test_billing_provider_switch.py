"""Billing is opt-in: ``HIREEX_BILLING__PROVIDER`` defaults to ``none``.

With the default, no payment processor is built, the checkout / portal /
top-up routes answer 404 "billing disabled" and both webhook routes
reject deliveries. Lemon Squeezy needs the operator's own store id.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.routes.billing import router as billing_router
from api.routes.billing.webhook import router as processor_webhook_router
from api.routes.billing_webhook import router as ls_webhook_router
from api.routes.wallet import router as wallet_router
from core.billing.processors import registry
from core.billing.provider import billing_enabled, billing_provider
from core.config import BillingSettings
from core.db.models import User

_BILLING_ENV = (
    "HIREEX_BILLING__PROVIDER",
    "LEMONSQUEEZY_STORE_ID",
    "HIREEX_BILLING__STORE_ID",
)


@pytest.fixture(autouse=True)
def _billing_off(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run every test from the shipped default (no provider configured)."""
    for name in _BILLING_ENV:
        monkeypatch.delenv(name, raising=False)
    registry.clear_cache()
    yield
    registry.clear_cache()


@pytest.fixture
def app() -> FastAPI:
    """Mount every billing-facing router with auth + DB stubbed."""
    test_app = FastAPI()
    test_app.include_router(billing_router)
    test_app.include_router(ls_webhook_router)
    test_app.include_router(processor_webhook_router)
    test_app.include_router(wallet_router)

    class _UntouchableSession:
        """Any use fails the test: disabled routes must not query the DB."""

        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"billing-disabled route used session.{name}")

    async def _no_db() -> Any:
        yield _UntouchableSession()

    user = User(id=uuid4(), email="alice@example.com", plan="free")
    test_app.dependency_overrides[get_db] = _no_db
    test_app.dependency_overrides[get_current_user] = lambda: user
    return test_app


def test_provider_defaults_to_none() -> None:
    cfg = BillingSettings()
    assert cfg.provider == "none"
    assert cfg.enabled is False
    assert cfg.store_id == ""
    assert billing_provider() == "none"
    assert billing_enabled() is False


def test_lemonsqueezy_requires_store_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIREEX_BILLING__PROVIDER", "lemonsqueezy")
    with pytest.raises(ValidationError, match="LEMONSQUEEZY_STORE_ID"):
        BillingSettings()
    monkeypatch.setenv("LEMONSQUEEZY_STORE_ID", "operator-store")
    cfg = BillingSettings()
    assert cfg.provider == "lemonsqueezy"
    assert cfg.store_id == "operator-store"


def test_store_id_not_required_for_other_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HIREEX_BILLING__PROVIDER", "manual")
    assert BillingSettings().store_id == ""


def test_provider_value_is_normalised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIREEX_BILLING__PROVIDER", "  NONE ")
    assert BillingSettings().provider == "none"
    monkeypatch.setenv("HIREEX_BILLING__PROVIDER", "stripe")
    with pytest.raises(ValidationError):
        BillingSettings()


def test_registry_builds_no_processor_when_disabled() -> None:
    with pytest.raises(registry.BillingDisabled):
        registry.get("manual")
    assert isinstance(registry.BillingDisabled("x"), registry.PaymentProcessorNotFound)


def test_registry_builds_processor_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HIREEX_BILLING__PROVIDER", "manual")
    assert registry.get("manual").slug == "manual"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "/billing/checkout", {"plan_or_topup": "plus"}),
        ("post", "/billing/portal", {}),
        ("post", "/wallet/topup", {"amount_usd": 10}),
        ("post", "/webhooks/billing", None),
        ("post", "/billing/webhook/lemonsqueezy", None),
        ("post", "/billing/webhook/manual", None),
    ],
)
def test_billing_routes_disabled_by_default(
    app: FastAPI,
    method: str,
    path: str,
    body: dict[str, Any] | None,
) -> None:
    with TestClient(app) as client:
        if body is None:
            resp = getattr(client, method)(path, content=b"{}")
        else:
            resp = getattr(client, method)(path, json=body)
    assert resp.status_code == 404, resp.text
    assert "disabled" in resp.json()["detail"].lower()
