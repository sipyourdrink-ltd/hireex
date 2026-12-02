"""Integration tests for ``/admin/maintenance/*`` (MT-370).

The maintenance test-send endpoint bypasses GoTrue and posts a "ping"
directly to Resend. It is the operator's primary triage tool when the
magic-link flow stops delivering email — see the route docstring.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
import respx

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.routes.admin.maintenance import (
    _clear_test_send_cooldown,
    router as maintenance_router,
)
from core.config import Settings, get_settings
from core.db.models import User


@pytest.fixture(autouse=True)
def _wipe_test_send_cooldown() -> None:
    """MT-629 — clear the in-process per-actor cooldown between cases."""
    _clear_test_send_cooldown()
    yield
    _clear_test_send_cooldown()


@pytest.fixture
def app() -> FastAPI:
    """Mount the maintenance router with a stub ultra-admin actor."""
    test_app = FastAPI()
    test_app.include_router(maintenance_router, prefix="/admin")

    actor = User(
        id=uuid4(),
        email="admin@example.com",
        plan="free",
        is_admin=True,
        is_ultra_admin=True,
    )

    def _settings_override() -> Settings:
        s = Settings()
        s.resend.api_key = "re_test_key"
        s.resend.api_base = "http://resend.test"
        # No sender default ships; the operator sets RESEND_FROM.
        s.resend.from_address = "HireEx <no-reply@example.com>"
        return s

    async def _db_override() -> AsyncIterator[Any]:
        class _Stub:
            async def execute(self, *_a: Any, **_kw: Any) -> Any:
                class _R:
                    def fetchall(self) -> list[Any]:
                        return []

                return _R()

            async def commit(self) -> None: ...
            async def rollback(self) -> None: ...
            async def close(self) -> None: ...

        yield _Stub()

    def _admin_override() -> User:
        return actor

    test_app.dependency_overrides[get_settings] = _settings_override
    test_app.dependency_overrides[get_db] = _db_override
    test_app.dependency_overrides[require_ultra_admin] = _admin_override
    return test_app


def test_test_send_2xx_when_resend_accepts(app: FastAPI) -> None:
    """Resend 200 → ``ok=True`` and the audit row lands."""
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://resend.test/emails").mock(
            return_value=httpx.Response(200, json={"id": "abc"}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/admin/maintenance/test-send",
                json={"to": "alice@example.com"},
            )
    body = r.json()
    assert r.status_code == 200, body
    assert body["ok"] is True
    assert body["status_code"] == 200


def test_test_send_4xx_surfaces_error(app: FastAPI) -> None:
    """Resend 401 (bad key) → ``ok=False`` so operator sees the wedge."""
    with respx.mock() as mock:
        mock.post("http://resend.test/emails").mock(
            return_value=httpx.Response(
                401,
                json={"name": "validation_error", "message": "invalid"},
            ),
        )
        with TestClient(app) as client:
            r = client.post(
                "/admin/maintenance/test-send",
                json={"to": "alice@example.com"},
            )
    body = r.json()
    assert r.status_code == 200, body
    assert body["ok"] is False
    assert body["status_code"] == 401


def test_test_send_503_when_api_key_missing() -> None:
    """No ``RESEND_API_KEY`` → 503 with operator-actionable copy."""
    test_app = FastAPI()
    test_app.include_router(maintenance_router, prefix="/admin")

    def _settings_override() -> Settings:
        s = Settings()
        s.resend.api_key = ""  # explicit miss
        return s

    async def _db_override() -> AsyncIterator[Any]:
        class _Stub:
            async def execute(self, *_a: Any, **_kw: Any) -> Any: ...
            async def commit(self) -> None: ...

        yield _Stub()

    actor = User(
        id=uuid4(),
        email="admin@example.com",
        plan="free",
        is_admin=True,
        is_ultra_admin=True,
    )

    def _admin_override() -> User:
        return actor

    test_app.dependency_overrides[get_settings] = _settings_override
    test_app.dependency_overrides[get_db] = _db_override
    test_app.dependency_overrides[require_ultra_admin] = _admin_override

    with TestClient(test_app) as client:
        r = client.post(
            "/admin/maintenance/test-send",
            json={"to": "alice@example.com"},
        )
    assert r.status_code == 503, r.text
    assert "RESEND_API_KEY" in r.json()["detail"]


def test_test_send_second_call_within_cooldown_returns_429(
    app: FastAPI,
) -> None:
    """MT-629 — the same actor inside the cooldown 429s with Retry-After.

    Pre-fix any ultra-admin could run ``for i in $(seq 1 100); do curl
    -X POST …; done`` and exhaust the Resend free tier (100/day) in
    seconds. The cooldown is keyed on ``actor.id`` so cross-actor
    test-sends still land independently. The 429 carries a
    ``Retry-After`` header so the operator UI can render an exact wait.
    """
    with respx.mock(assert_all_called=False) as mock:
        mock.post("http://resend.test/emails").mock(
            return_value=httpx.Response(200, json={"id": "abc"}),
        )
        with TestClient(app) as client:
            first = client.post(
                "/admin/maintenance/test-send",
                json={"to": "alice@example.com"},
            )
            second = client.post(
                "/admin/maintenance/test-send",
                json={"to": "alice@example.com"},
            )
    assert first.status_code == 200, first.text
    assert second.status_code == 429, second.text
    # Retry-After is mandatory per RFC 6585 + the ticket's acceptance.
    retry_after = second.headers.get("Retry-After")
    assert retry_after is not None and int(retry_after) > 0, (
        f"MT-629 regression: 429 missing Retry-After header. "
        f"Headers: {dict(second.headers)}"
    )


def test_test_send_failed_first_call_does_not_arm_cooldown(
    app: FastAPI,
) -> None:
    """MT-629 — a 5xx Resend response does NOT lock the operator out.

    The cooldown is about quota burn; if Resend rejected the call the
    operator's quota was untouched, so they should be able to retry
    immediately to chase a transient. We only stamp the cooldown when
    ``result.ok`` is True (Resend 2xx).
    """
    with respx.mock(assert_all_called=False) as mock:
        mock.post("http://resend.test/emails").mock(
            return_value=httpx.Response(
                502,
                json={"name": "bad_gateway", "message": "transient"},
            ),
        )
        with TestClient(app) as client:
            first = client.post(
                "/admin/maintenance/test-send",
                json={"to": "alice@example.com"},
            )
            second = client.post(
                "/admin/maintenance/test-send",
                json={"to": "alice@example.com"},
            )
    assert first.status_code == 200, first.text
    # Failed first call → no cooldown arming → second call hits Resend
    # again and surfaces the same 502.
    assert second.status_code == 200, second.text
    assert second.json()["ok"] is False
    assert second.json()["status_code"] == 502
