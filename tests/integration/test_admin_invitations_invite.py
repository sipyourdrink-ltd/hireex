"""Integration tests for ``POST /admin/invitations/invite`` (MT-808).

Exercises the admin-side single-email invite flow end-to-end:

* Happy path — pending row created + audit written + no GoTrue call.
* Idempotent re-invite — second call against the same email is a no-op
  on the row (status preserved) but still writes an audit row.
* ``send_now=True`` — chains into ``approve_one`` + GoTrue OTP, audits
  both the create AND the send.
* 401/403 without ultra-admin — gate must keep the route closed.

GoTrue's ``/otp`` endpoint is mocked with ``respx`` (same pattern as
``test_admin_routes.py``). The DB is faked with an in-memory shim that
mirrors the live SQL contract for the queries this route fires.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import respx

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User

# ---------------------------------------------------------------------------
# Fake session — minimal shim covering the SQL the invite route fires.
# ---------------------------------------------------------------------------


class _FakeRow:
    """Stub matching SQLAlchemy ``Row`` indexed access (``row[0]``)."""

    def __init__(self, *cells: Any) -> None:
        self._cells = cells

    def __getitem__(self, idx: int) -> Any:
        return self._cells[idx]


class _FakeResult:
    def __init__(
        self,
        *,
        scalar: Any = None,
        rows: list[Any] | None = None,
        first_row: _FakeRow | None = None,
    ) -> None:
        self._scalar = scalar
        self._rows = rows or []
        self._first = first_row

    def scalar_one_or_none(self) -> Any:
        return self._scalar

    def first(self) -> _FakeRow | None:
        return self._first

    def mappings(self) -> _FakeResult:
        return self

    def all(self) -> list[Any]:
        return self._rows


class _InviteFakeSession:
    """In-memory stand-in for ``pending_invitations`` + ``approved_invitations``.

    Tracks every audit row so tests can assert on action, target, and
    payload shape. Only the SQL the admin invite route fires is
    handled; anything else returns an empty result so a regression that
    adds a new query surfaces as an obvious test failure rather than a
    silent pass.
    """

    def __init__(
        self,
        *,
        preexisting: dict[str, str] | None = None,
    ) -> None:
        # email -> {id, status} map. ``preexisting`` lets a test seed a
        # row in a non-pending status (e.g. ``approved``) to exercise the
        # idempotent / status-preserving branches.
        self.rows_by_email: dict[str, dict[str, Any]] = {}
        if preexisting:
            for email, st in preexisting.items():
                self.rows_by_email[email] = {
                    "id": str(uuid4()),
                    "status": st,
                }
        self.audit_rows: list[dict[str, Any]] = []
        self.approved_emails: list[str] = []
        self.committed = 0

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _FakeResult:
        sql = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}

        if "INSERT INTO pending_invitations" in sql:
            email = params.get("email", "")
            existing = self.rows_by_email.get(email)
            # Model the database: ``ON CONFLICT (email) WHERE status =
            # 'pending' DO NOTHING`` (index uq_pending_invitations_email_open)
            # blocks only an open row, and the statement's own
            # ``NOT EXISTS (... status = 'approved')`` guard, when present,
            # skips an approved email. Any other prior row (rejected, spam,
            # revoked) does not block: a new pending row is inserted.
            approved_guard = "status = 'approved'" in sql
            blocked = existing is not None and (
                existing["status"] == "pending"
                or (approved_guard and existing["status"] == "approved")
            )
            if blocked:
                return _FakeResult(scalar=None)
            row_id = str(uuid4())
            # rows_by_email keeps the newest row per email, which is what
            # the follow-up ``ORDER BY requested_at DESC LIMIT 1`` returns.
            self.rows_by_email[email] = {"id": row_id, "status": "pending"}
            return _FakeResult(scalar=row_id)

        if "SELECT id, status FROM pending_invitations" in sql:
            email = params.get("email", "")
            row = self.rows_by_email.get(email)
            if row is None:
                return _FakeResult(first_row=None)
            return _FakeResult(
                first_row=_FakeRow(row["id"], row["status"]),
            )

        if "UPDATE pending_invitations" in sql and "SET status = 'approved'" in sql:
            rid = params.get("rid")
            for row in self.rows_by_email.values():
                if row["id"] == rid and row["status"] == "pending":
                    row["status"] = "approved"
                    email = next(
                        e for e, r in self.rows_by_email.items() if r["id"] == rid
                    )
                    return _FakeResult(scalar=email)
            return _FakeResult(scalar=None)

        if "INSERT INTO approved_invitations" in sql:
            self.approved_emails.append(params.get("email", ""))
            return _FakeResult(scalar=None)

        if "INSERT INTO admin_audit" in sql:
            self.audit_rows.append(
                {
                    "actor": params.get("actor"),
                    "actor_email": params.get("actor_email"),
                    "action": params.get("action"),
                    "target": params.get("target"),
                    "payload": params.get("payload"),
                }
            )
            return _FakeResult(scalar=None)

        if "SELECT email FROM pending_invitations" in sql:
            rid = params.get("rid")
            for email, row in self.rows_by_email.items():
                if row["id"] == rid:
                    return _FakeResult(scalar=email)
            return _FakeResult(scalar=None)

        return _FakeResult(scalar=None)

    async def commit(self) -> None:
        self.committed += 1

    async def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# App fixture — admin router + dependency overrides
# ---------------------------------------------------------------------------


def _ultra_admin() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )


def _regular_user() -> User:
    return User(
        id=uuid4(),
        email="alice@example.com",
        is_admin=False,
        is_ultra_admin=False,
        plan="free",
    )


def _build_app(
    session: Any,
    user: User,
    *,
    ultra_override: bool = True,
) -> FastAPI:
    app = FastAPI()
    app.include_router(build_admin_router())

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test"
        s.admin.ultra_admins = ["admin@example.com"]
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
    if ultra_override:
        app.dependency_overrides[require_ultra_admin] = lambda: user
    # else: leave the real require_ultra_admin in place so the test
    # exercises the env-allowlist gate against the resolved user.
    return app


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_admin_invite_happy_path_inserts_pending_and_audits() -> None:
    """Single invite without ``send_now`` creates a pending row + audit."""
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with respx.mock(assert_all_called=False) as mock:
        otp = mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/admin/invitations/invite",
                json={
                    "email": "  Hire@Example.COM  ",
                    "note": "VIP applicant",
                    "preferred_locale": "en",
                    "send_now": False,
                },
            )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email"] == "hire@example.com"
    assert body["status"] == "pending"
    assert body["sent"] is False
    assert body["id"]
    # No GoTrue call.
    assert not otp.called
    # Audit row written, no send_invite row.
    actions = [a["action"] for a in session.audit_rows]
    assert actions == ["admin_invite_create"]
    audit = session.audit_rows[0]
    assert audit["target"] == "hire@example.com"
    assert '"inserted": true' in audit["payload"]
    assert '"send_now": false' in audit["payload"]


def test_admin_invite_idempotent_reinvite_preserves_status() -> None:
    """Second invite for an email that's already approved returns same status."""
    session = _InviteFakeSession(preexisting={"vip@example.com": "approved"})
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.post(
            "/admin/invitations/invite",
            json={
                "email": "vip@example.com",
                "preferred_locale": "en",
                "send_now": False,
            },
        )
    assert r.status_code == 200, r.text
    body = r.json()
    # Status preserved — not downgraded back to pending.
    assert body["status"] == "approved"
    assert body["sent"] is False
    # Audit reflects the no-op insert.
    audit = session.audit_rows[0]
    assert '"inserted": false' in audit["payload"]
    assert '"status": "approved"' in audit["payload"]


def test_admin_invite_send_now_chains_approve_and_gotrue_otp() -> None:
    """``send_now=True`` flips row → approved + fires the GoTrue OTP."""
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with respx.mock(assert_all_called=False) as mock:
        otp = mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/admin/invitations/invite",
                json={
                    "email": "newhire@example.com",
                    "preferred_locale": "ru",
                    "send_now": True,
                },
            )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "approved"
    assert body["sent"] is True
    # GoTrue OTP fired exactly once.
    assert otp.call_count == 1
    # ``approved_invitations`` row written.
    assert session.approved_emails == ["newhire@example.com"]
    # Two audit rows: create + send_invite.
    actions = [a["action"] for a in session.audit_rows]
    assert actions == ["admin_invite_create", "send_invite"]
    send_audit = session.audit_rows[1]
    assert send_audit["target"] == "newhire@example.com"
    assert '"sent": true' in send_audit["payload"]
    assert '"via": "admin_invite"' in send_audit["payload"]


def test_admin_invite_send_now_records_failure_when_gotrue_5xx() -> None:
    """GoTrue 5xx → ``sent=False`` but the row still ends ``approved``."""
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with respx.mock(assert_all_called=False) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(503, json={"err": "down"}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/admin/invitations/invite",
                json={
                    "email": "later@example.com",
                    "send_now": True,
                    "preferred_locale": "en",
                },
            )
    assert r.status_code == 200, r.text
    body = r.json()
    # The row IS approved (visible in admin UI as such); the operator
    # can re-fire ``/{id}/send`` once GoTrue recovers.
    assert body["status"] == "approved"
    assert body["sent"] is False
    send_audit = session.audit_rows[1]
    assert '"sent": false' in send_audit["payload"]


def test_admin_invite_rejects_obviously_invalid_email() -> None:
    """No ``@`` or no domain dot → 400 + no row + no audit."""
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        # Pydantic min_length=3 rejects single-char "x"; use an 8-char
        # token that lacks ``@`` so it survives field validation and
        # trips our shape gate.
        r = client.post(
            "/admin/invitations/invite",
            json={
                "email": "no-at-here",
                "preferred_locale": "en",
                "send_now": False,
            },
        )
    assert r.status_code == 400, r.text
    assert "invalid_email" in r.json()["detail"]
    assert session.rows_by_email == {}
    assert session.audit_rows == []


def test_admin_invite_rejects_invalid_locale() -> None:
    """Locale outside ``en|ru|he`` → 422 (pydantic Literal)."""
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.post(
            "/admin/invitations/invite",
            json={
                "email": "ok@example.com",
                "preferred_locale": "es",
                "send_now": False,
            },
        )
    assert r.status_code == 422


def test_admin_invite_requires_ultra_admin() -> None:
    """A regular user (not in ultra-admin allowlist) gets 403."""
    user = _regular_user()
    session = _InviteFakeSession()
    # ``ultra_override=False`` lets the real ``require_ultra_admin`` run
    # against the resolved user; the test app pins
    # ``settings.admin.ultra_admins = ["admin@example.com"]``, so the
    # regular user with email ``alice@example.com`` is denied.
    app = _build_app(session, user, ultra_override=False)
    with TestClient(app) as client:
        r = client.post(
            "/admin/invitations/invite",
            json={
                "email": "ok@example.com",
                "preferred_locale": "en",
                "send_now": False,
            },
        )
    assert r.status_code == 403
    assert session.rows_by_email == {}
    assert session.audit_rows == []
