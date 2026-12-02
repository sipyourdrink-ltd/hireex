"""MT-917 — ``/admin/users/{uid}/magic-link`` audit row must be required.

Two guarantees:

1. **Behavioral**: when the ``admin_audit`` INSERT fails the route returns
   5xx and does NOT return a 200 ``{"status": "audited", ...}`` response.
   This prevents the operator from believing a magic-link was sent when
   the audit trail is empty.

2. **Static guard**: every ``@router.post`` / ``@router.delete`` /
   ``@router.patch`` handler in ``api/routes/admin/`` that calls
   ``write_audit`` must pass ``required=True`` — read-side GET routes are
   exempt.  The guard fails if a new mutation endpoint is added without
   the flag.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User


# ---------------------------------------------------------------------------
# Minimal session double — raises on admin_audit INSERT to simulate failure.
# ---------------------------------------------------------------------------


class _Mappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def one_or_none(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _Result:
    def __init__(
        self,
        rows: list[dict[str, Any]] | None = None,
        scalar: Any = None,
    ) -> None:
        self._rows = rows or []
        self._scalar = scalar

    def mappings(self) -> _Mappings:
        return _Mappings(self._rows)

    def scalar_one(self) -> Any:
        return self._scalar

    def scalar_one_or_none(self) -> Any:
        return self._scalar

    def scalar(self) -> Any:
        return self._scalar


class _AuditFailSession:
    """Session double that serves user-lookup rows but raises on audit INSERT."""

    def __init__(self, target_row: dict[str, Any]) -> None:
        self._target = target_row

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _Result:
        sql = str(stmt)
        if "admin_audit" in sql and "INSERT" in sql.upper():
            raise RuntimeError("simulated audit INSERT failure")
        if "FROM users" in sql and "CAST" in sql:
            return _Result(rows=[self._target])
        return _Result()

    async def commit(self) -> None:
        raise RuntimeError("should not reach commit after audit failure")

    async def close(self) -> None:
        pass


def _ultra_admin() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )


def _target_row(uid: Any, email: str = "target@example.com") -> dict[str, Any]:
    return {
        "id": uid,
        "email": email,
        "display_name": None,
        "is_admin": False,
        "is_ultra_admin": False,
        "plan": "free",
        "has_nerd_pack": False,
        "nerd_pack_until": None,
        "org_id": None,
        "deleted_at": None,
        "billing_customer_id": None,
        "billing_subscription_id": None,
        "plan_started_at": None,
        "plan_renews_at": None,
        "pro_taster_quota_used_in_cycle": 0,
        "payment_grace_until": None,
        "openrouter_key_hash": None,
        "openrouter_key_id": None,
        "wallet_balance_cents": 0,
        "wallet_lifetime_topup_cents": 0,
        "monthly_credit_cents": 0,
        "monthly_credit_resets_at": None,
        "openrouter_limit_cents": 0,
        "created_at": None,
        "last_active_at": None,
        "profile_embedding": None,
    }


def _build_app(session: Any, user: User) -> FastAPI:
    app = FastAPI()
    app.include_router(build_admin_router())

    def _settings() -> Settings:
        s = Settings()
        s.admin.ultra_admins = ["admin@example.com"]
        return s

    async def _db() -> AsyncIterator[Any]:
        yield session

    app.dependency_overrides[get_settings] = _settings
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[require_admin] = lambda: user
    app.dependency_overrides[require_ultra_admin] = lambda: user
    return app


# ---------------------------------------------------------------------------
# Behavioral test — MT-917
# ---------------------------------------------------------------------------


def test_magic_link_returns_5xx_when_audit_fails() -> None:
    """POST /magic-link must 5xx when audit INSERT fails (required=True)."""
    target_uid = uuid4()
    actor = _ultra_admin()
    session = _AuditFailSession(_target_row(target_uid))
    app = _build_app(session, actor)

    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post(
            f"/users/{target_uid}/magic-link",
            json={"note": "test"},
            headers={"Authorization": "Bearer fake"},
        )

    assert resp.status_code >= 500, (
        f"Expected 5xx when audit INSERT fails, got {resp.status_code}. "
        "MT-917: write_audit must have required=True so the route rolls back."
    )


# ---------------------------------------------------------------------------
# Static guard — every mutation route must have required=True
# ---------------------------------------------------------------------------

_ADMIN_ROUTES_DIR = (
    pathlib.Path(__file__).parent.parent.parent
    / "api"
    / "routes"
    / "admin"
)

# HTTP method decorators that indicate a mutation endpoint.
_MUTATION_DECORATORS = {"post", "delete", "patch", "put"}

# Read-side routes that intentionally use best-effort audit.
_EXEMPT_ACTIONS = {
    "view_dashboard",         # dashboard.py — explicitly documented best-effort
    "view_users",             # users_search — read-only list
    "view_user",              # users_get_one — read-only detail
    "admin.maintenance.test_send.throttled",  # throttle audit — best-effort by design
}


def _find_write_audit_without_required(source_path: pathlib.Path) -> list[str]:
    """Return list of function names with a write_audit call lacking required=True."""
    tree = ast.parse(source_path.read_text())
    violations: list[str] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef):
            continue

        # Check if this function is decorated with a mutation HTTP method.
        is_mutation = any(
            (
                isinstance(d, ast.Attribute) and d.attr in _MUTATION_DECORATORS
            )
            or (
                isinstance(d, ast.Call)
                and isinstance(d.func, ast.Attribute)
                and d.func.attr in _MUTATION_DECORATORS
            )
            for d in node.decorator_list
        )
        if not is_mutation:
            continue

        # Walk the function body looking for write_audit calls.
        for child in ast.walk(node):
            if not (
                isinstance(child, ast.Call)
                and (
                    (
                        isinstance(child.func, ast.Name)
                        and child.func.id == "write_audit"
                    )
                    or (
                        isinstance(child.func, ast.Attribute)
                        and child.func.attr == "write_audit"
                    )
                )
            ):
                continue

            # Check if required=True is present in keyword args.
            has_required = any(
                kw.arg == "required"
                and isinstance(kw.value, ast.Constant)
                and kw.value.value is True
                for kw in child.keywords
            )
            if not has_required:
                # Check if this is an exempt read-side action.
                action_val: str | None = None
                for kw in child.keywords:
                    if kw.arg == "action" and isinstance(kw.value, ast.Constant):
                        action_val = str(kw.value.value)
                if action_val in _EXEMPT_ACTIONS:
                    continue
                violations.append(
                    f"{source_path.name}:{node.lineno} {node.name}() — "
                    f"write_audit missing required=True (action={action_val!r})"
                )

    return violations


def test_all_mutation_routes_have_required_audit() -> None:
    """Every admin mutation endpoint's write_audit must carry required=True."""
    all_violations: list[str] = []
    for py_file in sorted(_ADMIN_ROUTES_DIR.glob("*.py")):
        if py_file.name.startswith("_"):
            continue
        all_violations.extend(_find_write_audit_without_required(py_file))

    assert not all_violations, (
        "Admin mutation routes are missing required=True on write_audit:\n"
        + "\n".join(f"  • {v}" for v in all_violations)
    )
