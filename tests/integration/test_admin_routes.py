"""Integration tests for ``/admin/*`` (MT-19).

Runs against a stubbed AsyncSession; GoTrue and Resend are mocked via
``respx``. Covers:

* Bulk-send to N invitations → N GoTrue calls + N audit rows.
* Mode flip writes the audit row + UPSERT to ``app_settings``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
import respx

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User

# ---------------------------------------------------------------------------
# Fake session with row-state machinery for the invitations flow
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, scalar: Any = None, rows: list[Any] | None = None) -> None:
        self._scalar = scalar
        self._rows = rows or []

    def scalar_one_or_none(self) -> Any:
        return self._scalar

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)

    def scalars(self) -> _FakeScalars:
        return _FakeScalars(self._rows)


class _FakeMappings:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)

    def one_or_none(self) -> Any | None:
        return self._rows[0] if self._rows else None


class _FakeScalars:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)


class _BulkFakeSession:
    """In-memory ``pending_invitations`` + ``approved_invitations`` tables."""

    def __init__(self, pending_emails: list[str]) -> None:
        self.rows: dict[str, dict[str, Any]] = {
            str(uuid4()): {"email": e, "status": "pending"} for e in pending_emails
        }
        self.audit_rows: list[dict[str, Any]] = []
        self.approved_emails: list[str] = []
        self.revoked_emails: list[str] = []
        self.deleted_ids: list[str] = []

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _FakeResult:
        sql = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}
        # SELECT id FROM pending_invitations (bulk approve path)
        if "SELECT id FROM pending_invitations" in sql and "WHERE status" not in sql:
            ids = [rid for rid, row in self.rows.items() if row["status"] == "pending"]
            return _FakeResult(rows=ids)
        # UPDATE → revoked (check before → approved, both strings appear in SQL)
        if "UPDATE pending_invitations" in sql and "SET status = 'revoked'" in sql:
            rid = params.get("rid")
            if rid in self.rows and self.rows[rid]["status"] == "approved":
                email = self.rows[rid]["email"]
                self.rows[rid]["status"] = "revoked"
                self.revoked_emails.append(email)
                return _FakeResult(email)
            return _FakeResult(None)
        # UPDATE → approved (approve_one path; WHERE clause has AND status='pending')
        if "UPDATE pending_invitations" in sql and "SET status = 'approved'" in sql:
            rid = params.get("rid")
            if rid in self.rows and self.rows[rid]["status"] == "pending":
                self.rows[rid]["status"] = "approved"
                return _FakeResult(self.rows[rid]["email"])
            return _FakeResult(None)
        # DELETE FROM approved_invitations (revoke cleanup)
        if "DELETE FROM approved_invitations" in sql:
            return _FakeResult(None)
        # DELETE FROM pending_invitations (hard delete)
        if "DELETE FROM pending_invitations" in sql:
            rid = params.get("rid")
            if rid in self.rows and self.rows[rid]["status"] == "pending":
                email = self.rows[rid]["email"]
                self.deleted_ids.append(rid)
                del self.rows[rid]
                return _FakeResult(email)
            return _FakeResult(None)
        # INSERT INTO approved_invitations
        if "INSERT INTO approved_invitations" in sql:
            self.approved_emails.append(params.get("email", ""))
            return _FakeResult(None)
        # INSERT INTO admin_audit
        if "INSERT INTO admin_audit" in sql:
            self.audit_rows.append(
                {
                    "actor": params.get("actor"),
                    "action": params.get("action"),
                    "target": params.get("target"),
                    "payload": params.get("payload"),
                }
            )
            return _FakeResult(None)
        # SELECT email FROM pending_invitations WHERE id = :rid (pre-delete + retry paths)
        if "SELECT email FROM pending_invitations" in sql:
            rid = params.get("rid")
            row = self.rows.get(rid)
            return _FakeResult(row["email"] if row else None)
        return _FakeResult(None)

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# App fixture — mounts admin router with overridden auth/dep contracts
# ---------------------------------------------------------------------------


def _admin_user() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )


@pytest.fixture
def admin_user() -> User:
    return _admin_user()


def _build_app(session: Any, user: User) -> FastAPI:
    app = FastAPI()
    app.include_router(build_admin_router())

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test"
        s.admin.ultra_admins = ["admin@example.com"]
        # Tight chunk + zero pause so the asyncio.sleep call is a no-op
        # in tests; otherwise a 5-row test takes 60s to complete.
        s.admin.bulk_chunk_size = 100
        s.admin.bulk_chunk_pause_seconds = 0
        s.resend.api_key = ""
        return s

    async def _db_override() -> AsyncIterator[Any]:
        yield session

    app.dependency_overrides[get_settings] = _settings_override
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[require_admin] = lambda: user
    app.dependency_overrides[require_ultra_admin] = lambda: user
    return app


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_bulk_send_to_5_invitations_calls_gotrue_5_times(
    admin_user: User,
) -> None:
    """5 ids → 5 GoTrue calls + 5 audit rows + 5 approved entries."""
    pending_emails = [f"u{i}@example.com" for i in range(5)]
    session = _BulkFakeSession(pending_emails)
    invitation_ids = list(session.rows.keys())
    app = _build_app(session, admin_user)
    with respx.mock(assert_all_called=False) as mock:
        otp_route = mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/admin/invitations/bulk-send",
                json={"email_ids": invitation_ids},
            )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    assert body["count"] == 5
    # 5 GoTrue calls.
    assert otp_route.called
    assert otp_route.call_count == 5
    # 5 audit rows.
    send_invite_audit = [
        row for row in session.audit_rows if row["action"] == "send_invite"
    ]
    assert len(send_invite_audit) == 5
    # 5 approved_invitations rows.
    assert len(session.approved_emails) == 5


def test_mode_flip_writes_audit_row(admin_user: User) -> None:
    """``POST /admin/settings/mode`` writes audit + UPSERTs app_settings."""

    class _ModeSession(_BulkFakeSession):
        def __init__(self) -> None:
            super().__init__(pending_emails=[])
            self.mode_writes: list[str] = []

        async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _FakeResult:
            sql = str(stmt)
            params = stmt.compile().params if hasattr(stmt, "compile") else {}
            if "INSERT INTO app_settings" in sql:
                self.mode_writes.append(params.get("v", ""))
                return _FakeResult(None)
            return await super().execute(stmt, *_a, **_kw)

    session = _ModeSession()
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.post("/admin/settings/mode", json={"mode": "live"})
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "live"
    assert any('"live"' in w for w in session.mode_writes), session.mode_writes
    assert any(row["action"] == "flip_mode" for row in session.audit_rows)


def test_invalid_mode_value_returns_422(admin_user: User) -> None:
    """The pydantic Literal blocks anything other than preflight|live."""
    session = _BulkFakeSession([])
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.post("/admin/settings/mode", json={"mode": "wibble"})
    assert r.status_code == 422


def test_mode_flip_rejected_when_env_pinned(
    admin_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-621: env pin in effect → 409, no app_settings UPSERT.

    When ``HIREEX_ADMIN__MODE`` is pinned in the environment, the
    silent UPSERT used to succeed but ``get_mode`` kept reading the
    env value, so the operator's UI lied. The route now rejects the
    write with 409 + ``error=env_pin_active`` so the UI can render
    a clear "ENV PIN ACTIVE — flip from the env config and redeploy"
    chip.
    """
    monkeypatch.setenv("HIREEX_ADMIN__MODE", "preflight")

    class _ModeSession(_BulkFakeSession):
        def __init__(self) -> None:
            super().__init__(pending_emails=[])
            self.mode_writes: list[str] = []

        async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _FakeResult:
            sql = str(stmt)
            params = stmt.compile().params if hasattr(stmt, "compile") else {}
            if "INSERT INTO app_settings" in sql:
                self.mode_writes.append(params.get("v", ""))
                return _FakeResult(None)
            return await super().execute(stmt, *_a, **_kw)

    session = _ModeSession()
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.post("/admin/settings/mode", json={"mode": "live"})
    assert r.status_code == 409, r.text
    body = r.json()
    detail = body["detail"]
    assert detail["error"] == "env_pin_active"
    assert detail["pinned_value"] == "preflight"
    # No UPSERT happened because the route rejected before ``set_mode``.
    assert session.mode_writes == []


def test_revoke_approved_invitation(admin_user: User) -> None:
    """POST /revoke flips status → revoked + removes approved_invitations row + audit."""
    session = _BulkFakeSession(["approved@example.com"])
    # Pre-approve the single row so it's in 'approved' state.
    row_id = next(iter(session.rows))
    session.rows[row_id]["status"] = "approved"
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.post(f"/admin/invitations/{row_id}/revoke")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    assert body["email"] == "approved@example.com"
    # Row must be flipped to 'revoked'.
    assert session.rows[row_id]["status"] == "revoked"
    # Audit row written.
    revoke_audits = [a for a in session.audit_rows if a["action"] == "revoke_invite"]
    assert len(revoke_audits) == 1
    assert revoke_audits[0]["target"] == "approved@example.com"


def test_revoke_nonexistent_invitation_returns_404(admin_user: User) -> None:
    """Revoking an ID that isn't in approved status returns 404."""
    session = _BulkFakeSession(["pending@example.com"])
    row_id = next(iter(session.rows))  # status is still 'pending'
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.post(f"/admin/invitations/{row_id}/revoke")
    assert r.status_code == 404


def test_delete_pending_invitation(admin_user: User) -> None:
    """DELETE /invitations/{id} hard-deletes a pending row + writes audit."""
    session = _BulkFakeSession(["delete_me@example.com"])
    row_id = next(iter(session.rows))
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.delete(f"/admin/invitations/{row_id}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    assert body["email"] == "delete_me@example.com"
    # Row must be gone.
    assert row_id not in session.rows
    # Audit row written before delete.
    delete_audits = [a for a in session.audit_rows if a["action"] == "delete_invite"]
    assert len(delete_audits) == 1
    assert delete_audits[0]["target"] == "delete_me@example.com"


def test_delete_nonpending_invitation_returns_404(admin_user: User) -> None:
    """Deleting a non-pending (e.g. approved) row returns 404."""
    session = _BulkFakeSession(["approved@example.com"])
    row_id = next(iter(session.rows))
    session.rows[row_id]["status"] = "approved"
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.delete(f"/admin/invitations/{row_id}")
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# MT-43 — impersonation routes
# ---------------------------------------------------------------------------


class _ImpersonateSession(_BulkFakeSession):
    """Fake session that knows one target user row.

    MT-628: ``deleted_at`` and ``is_ultra_admin`` are configurable so
    the soft-delete + ultra-admin chain guards can be regression-tested
    without rewriting the stub from scratch.
    """

    def __init__(
        self,
        target_id: str,
        target_email: str,
        *,
        deleted_at: Any = None,
        is_ultra_admin: bool = False,
    ) -> None:
        super().__init__(pending_emails=[])
        self._target_id = target_id
        self._target_email = target_email
        self._target_deleted_at = deleted_at
        self._target_is_ultra_admin = is_ultra_admin

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _FakeResult:
        sql = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}
        if "SELECT * FROM users WHERE id" in sql:
            if str(params.get("uid", "")) == self._target_id:
                return _FakeResult(
                    rows=[
                        {
                            "id": self._target_id,
                            "email": self._target_email,
                            "plan": "free",
                            "is_admin": False,
                            "is_ultra_admin": self._target_is_ultra_admin,
                            "display_name": None,
                            "created_at": None,
                            "last_active_at": None,
                            "deleted_at": self._target_deleted_at,
                            "wallet_balance_cents": 0,
                            "monthly_credit_cents": 0,
                            "billing_customer_id": None,
                            "openrouter_key_id": None,
                            "openrouter_key_hash": None,
                            "plan_renews_at": None,
                            "timezone": None,
                            "pro_taster_quota_used_in_cycle": 0,
                        }
                    ],
                )
            return _FakeResult(rows=[])
        return await super().execute(stmt, *_a, **_kw)


def test_invitations_list_writes_audit_row(
    admin_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-609: GET /admin/invitations writes a list_invitations audit row.

    Mirrors users_list (api/routes/admin/users.py) so every directory
    browse is traceable to the admin who pulled it. The legacy path
    leaked pending applicants' raw emails with zero paper trail.
    """
    pending_emails = ["a@x", "b@y"]
    session = _BulkFakeSession(pending_emails)
    app = _build_app(session, admin_user)

    async def _stub_list_pending(*_a: Any, **_kw: Any) -> list[dict[str, Any]]:
        return [{"id": "1", "email": e} for e in pending_emails]

    from core.admin.invitations import InvitationService

    monkeypatch.setattr(
        InvitationService,
        "list_pending",
        _stub_list_pending,
    )
    with TestClient(app) as client:
        r = client.get("/admin/invitations?status=pending")
    assert r.status_code == 200
    assert {e["email"] for e in r.json()["invitations"]} == set(pending_emails)
    actions = [a["action"] for a in session.audit_rows]
    assert "list_invitations" in actions, (
        "MT-609 regression: GET /admin/invitations skipped the audit row"
    )


def test_invitations_list_rejects_invalid_status(
    admin_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-609: status outside the closed Literal returns 422."""
    session = _BulkFakeSession(pending_emails=[])
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.get("/admin/invitations?status=approved%20OR%201%3D1")
    assert r.status_code == 422


def test_impersonate_sets_cookie_and_writes_audit(admin_user: User) -> None:
    """POST /admin/users/{uid}/impersonate sets the cookie + audit row (MT-43)."""
    target_id = str(uuid4())
    target_email = "target@example.com"
    session = _ImpersonateSession(target_id, target_email)
    app = _build_app(session, admin_user)
    with TestClient(app, raise_server_exceptions=True) as client:
        r = client.post(f"/admin/users/{target_id}/impersonate")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    assert body["target"] == target_email
    # Audit row written.
    impersonate_audits = [
        row for row in session.audit_rows if row["action"] == "impersonate_start"
    ]
    assert len(impersonate_audits) == 1
    assert impersonate_audits[0]["target"] == target_email
    # Cookie header is present (TestClient domain-matches localhost only,
    # so check the raw Set-Cookie header instead of r.cookies).
    set_cookie = r.headers.get("set-cookie", "")
    assert "hireex-impersonate" in set_cookie


def test_impersonate_clear_deletes_cookie_and_writes_audit(admin_user: User) -> None:
    """POST /admin/users/impersonate/clear clears cookie + audit row (MT-43)."""
    session = _BulkFakeSession([])
    app = _build_app(session, admin_user)
    with TestClient(app, raise_server_exceptions=True) as client:
        r = client.post("/admin/users/impersonate/clear")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "cleared"
    clear_audits = [
        row for row in session.audit_rows if row["action"] == "impersonate_clear"
    ]
    assert len(clear_audits) == 1


def test_impersonate_unknown_user_returns_404(admin_user: User) -> None:
    """Impersonating a non-existent UUID returns 404."""
    missing_id = str(uuid4())
    session = _ImpersonateSession(str(uuid4()), "other@example.com")
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.post(f"/admin/users/{missing_id}/impersonate")
    assert r.status_code == 404


def test_impersonate_cookie_has_no_secure_or_domain_on_dev_http(
    admin_user: User,
) -> None:
    """Dev (``http://localhost``) cookie is bare-name + no Secure + no Domain.

    Regression for MT-503: pre-fix ``_COOKIE_OPTS`` was a frozen
    constant with ``domain=".example.com"`` + ``secure=True``; the
    browser silently dropped the cookie on every dev request, so
    impersonation could not be smoke-tested locally.
    """
    target_id = str(uuid4())
    session = _ImpersonateSession(target_id, "target@example.com")
    app = _build_app(session, admin_user)
    with TestClient(app, raise_server_exceptions=True) as client:
        r = client.post(f"/admin/users/{target_id}/impersonate")
    assert r.status_code == 200, r.text
    set_cookie = r.headers.get("set-cookie", "")
    # Bare name (no __Host- prefix on dev http).
    assert "hireex-impersonate" in set_cookie
    assert "__Host-hireex-impersonate" not in set_cookie
    # Browser would drop the cookie on http if Secure was set; the dev
    # path MUST omit it.
    assert "Secure" not in set_cookie
    # Domain is irrelevant for localhost — leaving it out lets the
    # browser default to "host-only", which is what we want on dev.
    assert "Domain=" not in set_cookie


def test_impersonate_clear_sweeps_both_cookie_shapes(
    admin_user: User,
) -> None:
    """The clear endpoint emits Set-Cookie for BOTH cookie names.

    Regression for MT-503: a half-rolled rename (deploy A still wrote
    the bare name, deploy B started writing the prefixed one) used to
    strand a zombie cookie because the clear path only deleted one
    shape.
    """
    session = _BulkFakeSession([])
    app = _build_app(session, admin_user)
    with TestClient(app, raise_server_exceptions=True) as client:
        r = client.post("/admin/users/impersonate/clear")
    assert r.status_code == 200
    # ``raw`` headers expose every Set-Cookie in send order — TestClient
    # collapses duplicates in ``headers["set-cookie"]`` to a comma-join.
    raw_cookies = r.headers.get("set-cookie", "")
    assert "hireex-impersonate" in raw_cookies
    # Either the prefixed name was emitted in a separate Set-Cookie
    # header (joined by commas above) OR it appears in the same string.
    assert "__Host-hireex-impersonate" in raw_cookies, (
        "MT-503 regression: clear endpoint stopped sweeping the "
        "__Host- variant — a half-rolled rename can strand a cookie."
    )


# ---------------------------------------------------------------------------
# MT-628 — impersonate target-state guards
# ---------------------------------------------------------------------------


def test_impersonate_soft_deleted_target_returns_409(admin_user: User) -> None:
    """MT-628 — impersonating a tombstoned user 409s, no cookie, no audit.

    ``_resolve_target`` is shared with reset_wallet / refresh_or_key
    (which legitimately operate on tombstoned rows), so the row-state
    filter belongs at the impersonation route. Pre-fix an ultra-admin
    could "become" a GDPR-deleted user and resurrect the row through
    ``get_current_user``'s flow on the next request.
    """
    from datetime import datetime

    target_id = str(uuid4())
    session = _ImpersonateSession(
        target_id,
        "ghost@example.com",
        deleted_at=datetime.now(UTC),
    )
    app = _build_app(session, admin_user)
    with TestClient(app, raise_server_exceptions=True) as client:
        r = client.post(f"/admin/users/{target_id}/impersonate")
    assert r.status_code == 409, r.text
    assert "deleted" in r.json()["detail"].lower()
    # No cookie, no audit row.
    assert "hireex-impersonate" not in r.headers.get("set-cookie", "")
    assert not any(a["action"] == "impersonate_start" for a in session.audit_rows)


# ---------------------------------------------------------------------------
# MT-629 — bulk-send pre-mutation cap
# ---------------------------------------------------------------------------


def test_bulk_send_oversize_payload_rejects_pre_mutation(
    admin_user: User,
) -> None:
    """MT-629 — payload above the daily cap 400s WITHOUT mutating rows.

    Pre-fix the route called ``approve_many`` first (which UPDATEs every
    pending row to ``approved``), THEN compared ``len(approved)`` to the
    cap. A 100k-element list:
      1. promoted 100k pending rows in one DB UPDATE batch,
      2. 400'd back to the client,
      3. left the rows in ``approved`` state — a follow-up
         ``all_pending=true`` would silently bypass the daily cap.
    Audit was rolled back so operators had no record of which emails
    just leaked into ``approved``.

    The fix shifts the cap check ahead of ``approve_many`` so an
    oversize payload trips the 400 without mutating any row.
    """
    pending_emails = [f"u{i}@example.com" for i in range(50)]
    session = _BulkFakeSession(pending_emails)
    invitation_ids = list(session.rows.keys())
    # Default ``daily_send_cap`` is 100; pass 200 ids to trip the cap.
    oversize_ids = invitation_ids + [str(uuid4()) for _ in range(150)]
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.post(
            "/admin/invitations/bulk-send",
            json={"email_ids": oversize_ids},
        )
    assert r.status_code == 400, r.text
    assert "exceeds daily cap" in r.json()["detail"]
    # The cap check fires BEFORE approve_many — no rows promoted, no
    # approved_invitations writes, no send_invite audit rows.
    assert all(row["status"] == "pending" for row in session.rows.values()), (
        "MT-629 regression: oversize bulk-send promoted rows to "
        "approved before the cap check could fire."
    )
    assert session.approved_emails == [], (
        "MT-629 regression: oversize bulk-send wrote to "
        "approved_invitations before the cap check."
    )
    send_invite_audits = [a for a in session.audit_rows if a["action"] == "send_invite"]
    assert send_invite_audits == []


@pytest.fixture
def _owner_is_ultra_admin(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Name ``owner@example.com`` in the env allow-list (empty by default)."""
    from core import config as cfg

    monkeypatch.setenv("HIREEX_ADMIN__ULTRA_ADMINS", '["owner@example.com"]')
    cfg._clear_user_caches()
    yield
    cfg._clear_user_caches()


@pytest.mark.usefixtures("_owner_is_ultra_admin")
def test_impersonate_ultra_admin_target_returns_403(admin_user: User) -> None:
    """MT-628 — ultra-admin chain blocked: 403, no cookie, no audit.

    Without the guard, ultra-admin A could impersonate ultra-admin B,
    then any downstream audit row that doesn't carry ``_real_user``
    ascribes destructive actions to B's identity. The check uses the
    SAME allowlist (``settings.admin.ultra_admins``) as the gate, so
    a row toggle alone cannot bypass it (MT-130 invariant).

    The route reads :func:`core.config.get_settings` directly (NOT via
    ``Depends``). The allow-list is empty by default, so the fixture
    names the target through ``HIREEX_ADMIN__ULTRA_ADMINS``.
    """
    target_id = str(uuid4())
    target_email = "owner@example.com"

    session = _ImpersonateSession(
        target_id,
        target_email,
        is_ultra_admin=True,
    )
    app = _build_app(session, admin_user)
    with TestClient(app, raise_server_exceptions=True) as client:
        r = client.post(f"/admin/users/{target_id}/impersonate")
    assert r.status_code == 403, r.text
    assert "ultra-admin" in r.json()["detail"].lower()
    assert "hireex-impersonate" not in r.headers.get("set-cookie", "")
    assert not any(a["action"] == "impersonate_start" for a in session.audit_rows)
