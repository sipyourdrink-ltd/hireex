"""Unit tests for the ``POST /billing/webhook/{slug}`` route (MT-947 P2).

Coverage:

* Unknown slug → 404 ``unknown_processor``.
* Bad signature → 401 ``bad_signature``.
* Adapter ignores the event (parse_event → None) → 204.
* Happy path → 200 + ``dispatch_normalised_event`` invoked once.

Strategy: the test mounts a fresh :class:`FastAPI` app that ONLY hosts
the new webhook router so ``conftest``'s shared-app overrides do not
leak in. We override the route's registry lookup + dispatch helper so
no real DB or processor adapter is touched. The :class:`ManualAdapter`
serves as a stub that always passes ``verify_webhook`` and returns a
parsed event (or ``None``) depending on the request body — perfect for
hitting the 204 / 200 branches without provider mocking.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import json
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api.dependencies import get_db
from api.routes.billing.webhook import router as webhook_router
from core.billing import processor_dispatch as _pd
from core.billing.processors import registry as _registry
from core.billing.processors.adapters.manual import ManualAdapter


# Billing is off by default; the webhook route rejects every delivery until a provider is set.
pytestmark = pytest.mark.usefixtures("billing_manual")

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class _StubSession:
    """Minimal ``AsyncSession`` shim — the route only calls ``commit``."""

    def __init__(self) -> None:
        self.committed = 0

    async def commit(self) -> None:
        self.committed += 1

    async def rollback(self) -> None:
        return None

    async def close(self) -> None:
        return None


@pytest.fixture
def stub_session() -> _StubSession:
    return _StubSession()


@pytest.fixture
def app(
    stub_session: _StubSession,
    monkeypatch: pytest.MonkeyPatch,
) -> FastAPI:
    """Bare app hosting only the webhook router with stubbed deps.

    A fresh app (NOT ``api.main.app``) avoids the conftest auto-fixture
    that overrides ``get_current_user`` on the shared instance — this
    route has no auth dep anyway, but reusing the shared app risks
    pulling in unrelated state for other parametrised runs.
    """
    test_app = FastAPI()
    test_app.include_router(webhook_router)

    async def _get_db_override() -> AsyncIterator[Any]:
        yield stub_session

    test_app.dependency_overrides[get_db] = _get_db_override

    # Prevent the real dispatcher (which writes SQL) from running — we
    # assert the route reaches it on the happy path via a counter.
    state: dict[str, Any] = {"calls": []}

    async def _fake_dispatch(session: Any, event: Any, slug: str) -> dict[str, Any]:
        state["calls"].append({
            "session": session,
            "event_kind": getattr(event, "kind", None),
            "slug": slug,
        })
        return {"kind": getattr(event, "kind", None), "ok": True}

    monkeypatch.setattr(
        "api.routes.billing.webhook.dispatch_normalised_event",
        _fake_dispatch,
    )

    # Stash the call log on app.state so tests can read it.
    test_app.state.dispatch_calls = state["calls"]
    return test_app


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. Unknown processor → 404
# ---------------------------------------------------------------------------


def test_webhook_unknown_processor_returns_404(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unknown ``processor_slug`` → 404 ``unknown_processor``.

    The registry's ``get_by_slug`` raises :class:`PaymentProcessorNotFound`;
    the route maps that to 404 so an operator typo on a webhook URL
    surfaces fast instead of silently 200-ing the delivery.
    """
    async def _raise(_session: Any, _slug: str) -> Any:
        raise _registry.PaymentProcessorNotFound("no row")

    monkeypatch.setattr(
        "api.routes.billing.webhook.get_by_slug",
        _raise,
    )
    resp = client.post("/billing/webhook/nonexistent_provider", content=b"{}")
    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"] == "unknown_processor"


# ---------------------------------------------------------------------------
# 2. Bad signature → 401
# ---------------------------------------------------------------------------


def test_webhook_bad_signature_returns_401(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Adapter's ``verify_webhook`` returns ``False`` → 401.

    We monkeypatch the ``ManualAdapter`` instance's bound method instead
    of subclassing — the registry's ``__init_subclass__`` hook would
    refuse a second class with ``slug="manual"``.
    """
    adapter = ManualAdapter({})

    async def _reject(*, headers: dict[str, str], raw_body: bytes) -> bool:
        del headers, raw_body
        return False

    adapter.verify_webhook = _reject  # type: ignore[method-assign]

    async def _get(_session: Any, _slug: str) -> Any:
        return adapter

    monkeypatch.setattr("api.routes.billing.webhook.get_by_slug", _get)
    resp = client.post(
        "/billing/webhook/manual",
        content=json.dumps({"kind": "checkout_completed"}).encode(),
    )
    assert resp.status_code == 401, resp.text
    assert resp.json()["detail"] == "bad_signature"


def test_webhook_verify_raise_returns_401(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Adapter ``verify_webhook`` exception → 401 (NOT 500).

    Provider retry semantics: 5xx triggers infinite re-delivery storms.
    A misconfigured secret should be a 401 so the provider stops retrying
    and the operator sees the alert in Sentry.
    """
    adapter = ManualAdapter({})

    async def _boom(*, headers: dict[str, str], raw_body: bytes) -> bool:
        del headers, raw_body
        raise RuntimeError("misconfigured secret")

    adapter.verify_webhook = _boom  # type: ignore[method-assign]

    async def _get(_session: Any, _slug: str) -> Any:
        return adapter

    monkeypatch.setattr("api.routes.billing.webhook.get_by_slug", _get)
    resp = client.post("/billing/webhook/manual", content=b"{}")
    assert resp.status_code == 401, resp.text
    assert resp.json()["detail"] == "verify_failed"


# ---------------------------------------------------------------------------
# 3. Adapter returns None → 204
# ---------------------------------------------------------------------------


def test_webhook_ignored_event_returns_204(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty body → ``parse_event`` returns ``None`` → 204."""

    async def _get(_session: Any, _slug: str) -> Any:
        return ManualAdapter({})

    monkeypatch.setattr("api.routes.billing.webhook.get_by_slug", _get)
    resp = client.post("/billing/webhook/manual", content=b"")
    assert resp.status_code == 204, resp.text
    # 204 carries no body by spec; ensure we did not call dispatch.
    assert client.app.state.dispatch_calls == []


# ---------------------------------------------------------------------------
# 4. Happy path → 200 + dispatch invoked once
# ---------------------------------------------------------------------------


def test_webhook_happy_path_dispatches_and_returns_200(
    client: TestClient,
    stub_session: _StubSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valid signature + parsable body → 200 + commit + dispatch fired."""

    async def _get(_session: Any, _slug: str) -> Any:
        return ManualAdapter({})

    monkeypatch.setattr("api.routes.billing.webhook.get_by_slug", _get)

    body = json.dumps({
        "kind": "subscription_started",
        "user_email": "alice@example.com",
        "external_customer_id": "cust_1",
        "external_order_id": "ord_1",
        "external_subscription_id": "sub_1",
        "hireex_slug": "plus",
        "amount_cents": 1000,
        "currency": "USD",
        "raw_event_id": f"evt_{uuid4().hex}",
        "metadata": {"user_id": str(uuid4())},
    }).encode()
    resp = client.post("/billing/webhook/manual", content=body)
    assert resp.status_code == 200, resp.text
    # Dispatcher fired with the right slug + parsed kind.
    calls = client.app.state.dispatch_calls
    assert len(calls) == 1
    assert calls[0]["slug"] == "manual"
    assert calls[0]["event_kind"] == "subscription_started"
    # Per-route txn boundary committed the dispatcher's writes.
    assert stub_session.committed == 1


def test_webhook_dispatch_module_export_is_route_module_alias() -> None:
    """Sanity: route's ``dispatch_normalised_event`` IS the module export.

    Catches future drift where the route accidentally imports a stale
    name shadow instead of the live module-level helper.
    """
    from api.routes.billing import webhook as _w

    assert _w.dispatch_normalised_event is _pd.dispatch_normalised_event
