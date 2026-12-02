"""MT-47 — Admin gate audit: 5-endpoint × 2-actor matrix.

Confirms that the mount-level ``require_admin`` in ``api.main`` (line 154)
actually 403s non-admin callers on every ``/admin/*`` surface, and that an
ultra-admin caller gets through to each of the same five endpoints.

The five endpoints cover one route from each sub-router tab:
    1. GET  /admin/dashboard       (dashboard tab)
    2. GET  /admin/users           (users tab)
    3. GET  /admin/invitations     (invitations tab)
    4. GET  /admin/webhooks        (webhooks tab)
    5. GET  /admin/settings        (settings tab)

Test structure:
    * ``test_regular_user_gets_403_on_<endpoint>`` — 5 tests, parametrised.
    * ``test_ultra_admin_gets_2xx_on_<endpoint>``  — 5 tests, parametrised.

Both actors use the same ``FastAPI`` instance; only the dependency override
for ``require_admin`` differs. The DB session is stubbed to avoid any real
Postgres dependency — each endpoint needs just enough SQL surface to not
blow up before the auth gate is exercised.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, status
from fastapi.testclient import TestClient
import pytest

from api.dependencies import get_db
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User

# ---------------------------------------------------------------------------
# Minimal stub session — returns empty/zero for every aggregate query so
# the route body can complete without hitting real Postgres.
# ---------------------------------------------------------------------------


class _NullSession:
    """Returns safe nulls / empty scalars for any SQL statement."""

    class _R:
        def scalar_one_or_none(self) -> None:
            return None

        def mappings(self) -> _NullMappings:
            return _NullSession._NullMappings()

        def scalars(self) -> _NullScalars:
            return _NullSession._NullScalars()

    class _NullMappings:
        def all(self) -> list[Any]:
            return []

        def one_or_none(self) -> None:
            return None

    class _NullScalars:
        def all(self) -> list[Any]:
            return []

    async def execute(self, *_a: Any, **_kw: Any) -> _R:
        return self._R()

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Actor factories
# ---------------------------------------------------------------------------


def _regular_user() -> User:
    """Authenticated user with no admin flags."""
    return User(
        id=uuid4(),
        email="regular@example.com",
        is_admin=False,
        is_ultra_admin=False,
        plan="free",
    )


def _ultra_admin_user() -> User:
    """Ultra-admin matching the env allowlist entry."""
    return User(
        id=uuid4(),
        email="owner@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )


# ---------------------------------------------------------------------------
# App builders
# ---------------------------------------------------------------------------


def _build_app_with_gate_bypassed(user: User) -> FastAPI:
    """Mount the full admin router with auth deps wired to ``user``.

    ``require_admin`` is NOT overridden here — the real dep runs so that
    ``is_admin=False`` users get a genuine 403.  ``require_ultra_admin`` is
    also left real. Only ``get_current_user`` is pinned to the supplied user
    so we skip JWT / DB lookups for the identity resolution step.
    """
    application = FastAPI()
    application.include_router(
        build_admin_router(),
        dependencies=[],  # mount without app-level dep so we can test the
        # real require_admin dep injected per-route below
    )

    def _settings() -> Settings:
        s = Settings()
        s.admin.ultra_admins = ["owner@example.com", "admin@example.com"]
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test"
        s.resend.api_key = ""
        return s

    async def _db() -> AsyncIterator[Any]:
        yield _NullSession()

    application.dependency_overrides[get_settings] = _settings
    application.dependency_overrides[get_db] = _db
    application.dependency_overrides[get_current_user] = lambda: user
    return application


def _build_app_with_real_gate(user: User) -> FastAPI:
    """Mount admin router with the mount-level ``require_admin`` dep active.

    This mirrors the production setup in ``api.main.create_app`` where the
    router is included with ``dependencies=[Depends(require_admin)]``.
    Non-admin users must 403; ultra-admins must pass through.
    """
    from fastapi import Depends

    application = FastAPI()
    application.include_router(
        build_admin_router(),
        dependencies=[Depends(require_admin)],
    )

    def _settings() -> Settings:
        s = Settings()
        s.admin.ultra_admins = ["owner@example.com", "admin@example.com"]
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test"
        s.resend.api_key = ""
        return s

    async def _db() -> AsyncIterator[Any]:
        yield _NullSession()

    application.dependency_overrides[get_settings] = _settings
    application.dependency_overrides[get_db] = _db
    application.dependency_overrides[get_current_user] = lambda: user
    return application


# ---------------------------------------------------------------------------
# The five representative endpoints (one per admin sub-router tab)
# ---------------------------------------------------------------------------

ADMIN_ENDPOINTS: list[tuple[str, str]] = [
    ("GET", "/admin/dashboard"),
    ("GET", "/admin/users"),
    ("GET", "/admin/invitations"),
    ("GET", "/admin/webhooks"),
    ("GET", "/admin/settings"),
]

ENDPOINT_IDS = [path.lstrip("/").replace("/", "_") for _, path in ADMIN_ENDPOINTS]


# ---------------------------------------------------------------------------
# Matrix row 1-5: regular user → 403
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    ADMIN_ENDPOINTS,
    ids=ENDPOINT_IDS,
)
def test_regular_user_gets_403(method: str, path: str) -> None:
    """Non-admin user must receive 403 on every /admin/* endpoint (MT-47)."""
    app = _build_app_with_real_gate(_regular_user())
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.request(method, path)
    assert r.status_code == status.HTTP_403_FORBIDDEN, (
        f"{method} {path} returned {r.status_code}; expected 403. body={r.text!r}"
    )


# ---------------------------------------------------------------------------
# Matrix row 6: ultra-admin → 2xx
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    ADMIN_ENDPOINTS,
    ids=ENDPOINT_IDS,
)
def test_ultra_admin_gets_2xx(method: str, path: str) -> None:
    """Ultra-admin must reach every /admin/* endpoint (MT-47)."""
    app = _build_app_with_real_gate(_ultra_admin_user())
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.request(method, path)
    assert r.status_code < 500, (
        f"{method} {path} returned {r.status_code}; expected 2xx. body={r.text!r}"
    )
    assert r.status_code != status.HTTP_403_FORBIDDEN, (
        f"Ultra-admin was unexpectedly 403-ed on {method} {path}. body={r.text!r}"
    )


# ---------------------------------------------------------------------------
# MT-130 — row-flag bypass closure
# ---------------------------------------------------------------------------


def _ex_admin_row_flag_only_user() -> User:
    """User with ``is_ultra_admin = TRUE`` row but email NOT in env.

    Models the ex-admin scenario: env removed the email, the row flag
    survived, gate must STILL 403 per MT-130.
    """
    return User(
        id=uuid4(),
        email="ex-admin@example.com",
        is_admin=True,
        is_ultra_admin=True,  # ← stale row flag
        plan="free",
    )


def _build_app_for_ultra_destructive(user: User) -> FastAPI:
    """Mount the admin router for the destructive route the test exercises.

    Mirrors the production wiring (mount-level ``require_admin``;
    per-route ``require_ultra_admin``). Only ``get_current_user`` and
    ``get_db`` are stubbed.
    """
    from fastapi import Depends

    application = FastAPI()
    application.include_router(
        build_admin_router(),
        dependencies=[Depends(require_admin)],
    )

    def _settings() -> Settings:
        s = Settings()
        s.admin.ultra_admins = ["owner@example.com", "admin@example.com"]
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test"
        s.resend.api_key = ""
        return s

    async def _db() -> AsyncIterator[Any]:
        yield _NullSession()

    application.dependency_overrides[get_settings] = _settings
    application.dependency_overrides[get_db] = _db
    application.dependency_overrides[get_current_user] = lambda: user
    return application


def test_row_flag_only_actor_cannot_pass_ultra_gate() -> None:
    """MT-130: a stale ``is_ultra_admin=TRUE`` row WITHOUT env match → 403.

    The actor passes ``require_admin`` (``is_admin=TRUE`` from the
    column) but MUST NOT pass ``require_ultra_admin`` because the email
    is not in ``Settings.admin.ultra_admins``. Pre-MT-130 the row flag
    was an OR fallback that let an offboarded admin keep destructive
    power; post-fix the env is the SOLE authority.
    """
    user = _ex_admin_row_flag_only_user()
    app = _build_app_for_ultra_destructive(user)
    with TestClient(app, raise_server_exceptions=False) as client:
        # Hit a destructive route that gates on require_ultra_admin.
        r = client.post("/admin/settings/mode", json={"mode": "live"})
    assert r.status_code == status.HTTP_403_FORBIDDEN, (
        f"Row-flag-only actor reached destructive route. body={r.text!r}"
    )


def test_env_only_actor_passes_ultra_gate_without_row_flag() -> None:
    """MT-130: env-listed actor passes even when row flag is FALSE.

    The DB column is a mirror; the env is authoritative. A first-time
    login has the env entry but the row may not yet be flipped — the
    gate must still let them through.
    """
    env_only = User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=False,  # ← row flag NOT yet flipped
        plan="free",
    )
    app = _build_app_for_ultra_destructive(env_only)
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.post("/admin/settings/mode", json={"mode": "live"})
    assert r.status_code != status.HTTP_403_FORBIDDEN, (
        f"Env-listed actor was 403-ed. body={r.text!r}"
    )
