"""MT-970 — POST /admin/users/{uid}/send-login-link contract."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, status
from fastapi.testclient import TestClient
import pytest

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router, users as users_route
from core.admin.email_client import GotrueSendResult
from core.config import Settings, get_settings
from core.db.models import User

_NULL_COLS = (
    "display_name nerd_pack_until org_id deleted_at billing_customer_id "
    "billing_subscription_id plan_started_at plan_renews_at "
    "payment_grace_until openrouter_key_hash openrouter_key_id "
    "monthly_credit_resets_at created_at last_active_at profile_embedding"
).split()
_DEFAULTS: dict[str, Any] = {  # min shape ``_resolve_target`` reads.
    **dict.fromkeys(_NULL_COLS),
    "is_admin": False, "is_ultra_admin": False, "plan": "free",
    "has_nerd_pack": False, "pro_taster_quota_used_in_cycle": 0,
    "wallet_balance_cents": 0, "wallet_lifetime_topup_cents": 0,
    "monthly_credit_cents": 0, "openrouter_limit_cents": 0,
}


class _Sess:
    def __init__(self, target_uid: UUID | None = None,
                 email: str = "target@example.com") -> None:
        self.calls: list[dict[str, Any]] = []
        self._row = ({"id": target_uid, "email": email, **_DEFAULTS}
                     if target_uid else None)

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> Any:
        sql = str(stmt)
        params = getattr(stmt, "compile", lambda: None)()
        self.calls.append(
            {"sql": sql, "params": dict(params.params) if params else {}})
        rows = [self._row] if self._row and "FROM users WHERE id" in sql else []
        return type("_R", (), {"mappings": lambda _s=None: type("_M", (), {
            "all": lambda _x=None: list(rows),
            "one_or_none": lambda _x=None: rows[0] if rows else None})()})()

    async def commit(self) -> None: ...
    async def close(self) -> None: ...


def _app(sess: _Sess, *, ultra: bool = True,
         helper: GotrueSendResult | None = None,
         capture: dict[str, Any] | None = None) -> FastAPI:
    app = FastAPI(); app.include_router(build_admin_router())
    user = User(id=uuid4(), email="admin@example.com",
                is_admin=True, is_ultra_admin=True, plan="free")

    def _settings() -> Settings:
        s = Settings(); s.admin.ultra_admins = ["admin@example.com"]; return s

    async def _db() -> AsyncIterator[Any]: yield sess

    def _ultra() -> User:
        if not ultra: raise HTTPException(status.HTTP_403_FORBIDDEN, "denied")
        return user

    app.dependency_overrides.update({
        get_settings: _settings, get_db: _db, get_current_user: lambda: user,
        require_admin: lambda: user, require_ultra_admin: _ultra})

    async def _stub(*_a: Any, **kw: Any) -> GotrueSendResult:
        if capture is not None: capture.update(kw)
        return helper or GotrueSendResult(
            ok=True, reason="ok", status_code=200, attempts=1)

    users_route.send_admin_gotrue_magic_link = _stub  # type: ignore[assignment]
    return app


def _audit(sess: _Sess) -> dict[str, Any]:
    return next(c for c in sess.calls if "INSERT INTO admin_audit" in c["sql"])


def test_default_falls_back_to_target_email() -> None:
    uid = uuid4(); sess = _Sess(uid); cap: dict[str, Any] = {}
    with TestClient(_app(sess, capture=cap)) as c:
        r = c.post(f"/admin/users/{uid}/send-login-link", json={})
    assert r.status_code == 200
    assert r.json()["destination"] == "target@example.com"
    assert cap["email"] == "target@example.com"
    a = _audit(sess)
    assert a["params"]["action"] == "send_login_link"
    assert '"override_used": false' in a["params"]["payload"]


def test_override_lands_on_gotrue_and_audit() -> None:
    uid = uuid4(); sess = _Sess(uid, email="old@example.com"); cap: dict[str, Any] = {}
    with TestClient(_app(sess, capture=cap)) as c:
        r = c.post(f"/admin/users/{uid}/send-login-link",
                    json={"destination_email": "new@example.com"})
    assert r.status_code == 200 and cap["email"] == "new@example.com"
    p = _audit(sess)["params"]["payload"]
    assert '"destination_email": "new@example.com"' in p
    assert f'"target_user_id": "{uid}"' in p
    assert '"override_used": true' in p


def test_non_ultra_403_no_audit() -> None:
    sess = _Sess()
    with TestClient(_app(sess, ultra=False)) as c:
        r = c.post(f"/admin/users/{uuid4()}/send-login-link",
                    json={"destination_email": "n@e.com"})
    assert r.status_code == 403
    assert not any("INSERT INTO admin_audit" in c["sql"] for c in sess.calls)


def test_malformed_override_422() -> None:
    sess = _Sess()
    with TestClient(_app(sess)) as c:
        r = c.post(f"/admin/users/{uuid4()}/send-login-link",
                    json={"destination_email": "not-an-email"})
    assert r.status_code == 422 and sess.calls == []


@pytest.mark.parametrize(("reason", "retry"),
                          [("rate_limited", 60), ("suppressed", None),
                           ("upstream_error", None)])
def test_gotrue_failure_surfaces_reason(reason: str, retry: int | None) -> None:
    uid = uuid4(); sess = _Sess(uid)
    helper = GotrueSendResult(
        ok=False, reason=reason,  # type: ignore[arg-type]
        status_code=429 if reason == "rate_limited" else 0,
        retry_after_s=retry, attempts=1)
    with TestClient(_app(sess, helper=helper)) as c:
        r = c.post(f"/admin/users/{uid}/send-login-link", json={})
    body = r.json()
    assert r.status_code == 200 and body["status"] == "failed"
    assert body["reason"] == reason and body["retry_after_s"] == retry
    assert any("INSERT INTO admin_audit" in c["sql"] for c in sess.calls)
