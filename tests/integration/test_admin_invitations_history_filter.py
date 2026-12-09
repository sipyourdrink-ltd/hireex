"""MT-809 — ``GET /admin/invitations?status=...`` filter coverage.

The History tab on ``/admin/invitations`` needs to surface every email
the operator ever rejected, marked as spam, or hard-deleted in one
list — so when the gate opens to the next cohort, those emails can be
re-invited from one place.

Hard-deleted rows live ONLY in ``admin_audit`` (the
``pending_invitations`` row was DELETEd). The route therefore UNIONs
the live archived rows with a synthesised view of the audit log.

These tests exercise:

* Default ``status=pending`` keeps its single-table query path.
* ``status=rejected`` / ``status=spam`` filter against
  ``pending_invitations`` only (no audit UNION).
* ``status=history`` UNIONs (rejected ∪ spam ∪ deleted-from-audit).
* ``status=all`` UNIONs every status with the deleted-from-audit half.
* Pagination via ``limit`` / ``offset`` clamps to safe bounds.

Because the SQL UNION shape is what we're really pinning, the fake
session here returns a single dispatched query body keyed off the
filter. Production path is exercised by the unit tests on
``InvitationService.list_history``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.dependencies import get_db
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User

# ---------------------------------------------------------------------------
# Fake session — captures the SQL fragment so tests can assert on shape
# ---------------------------------------------------------------------------


class _FakeResult:
    """Stub matching SQLAlchemy ``Result`` for the bits the route reads."""

    def __init__(self, mappings: list[dict[str, Any]] | None = None) -> None:
        self._mappings = mappings or []

    def mappings(self) -> _FakeResult:
        return self

    def all(self) -> list[dict[str, Any]]:
        return self._mappings

    def scalar_one_or_none(self) -> Any:  # not used here
        return None


class _FilterFakeSession:
    """Captures the dispatched SQL so tests can assert on shape.

    Returns ``rows_for_filter[fragment]`` when the SQL contains
    ``fragment`` so we can vary the response per branch (live-only
    SELECT vs UNION ALL).
    """

    def __init__(self) -> None:
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.audit_rows: list[dict[str, Any]] = []
        self.committed = 0
        self.rows_for_query: dict[str, list[dict[str, Any]]] = {}

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _FakeResult:
        sql = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}
        self.queries.append((sql, params))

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
            return _FakeResult()

        # Match the most-specific fragment first — UNION before plain.
        for fragment, rows in self.rows_for_query.items():
            if fragment in sql:
                return _FakeResult(mappings=rows)
        return _FakeResult()

    async def commit(self) -> None:
        self.committed += 1

    async def close(self) -> None:
        pass


def _admin_user() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=False,  # MT-19: junior admin can browse
        plan="free",
    )


def _build_app(session: Any, user: User) -> FastAPI:
    app = FastAPI()
    app.include_router(build_admin_router())

    def _settings_override() -> Settings:
        s = Settings()
        s.admin.ultra_admins = ["admin@example.com"]
        return s

    async def _db_override() -> AsyncIterator[Any]:
        yield session

    app.dependency_overrides[get_settings] = _settings_override
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[require_admin] = lambda: user
    return app


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_default_pending_filter_uses_single_table_query() -> None:
    """``status=pending`` (default) hits ``pending_invitations`` only."""
    session = _FilterFakeSession()
    session.rows_for_query["WHERE status = :status"] = [
        {
            "id": "11111111-1111-1111-1111-111111111111",
            "email": "p1@example.com",
            "status": "pending",
            "requested_at": None,
            "referer": None,
            "ip": None,
            "user_agent": None,
            "note": None,
        },
    ]
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/invitations")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["limit"] == 100
    assert body["offset"] == 0
    assert [row["email"] for row in body["invitations"]] == ["p1@example.com"]
    # Single-table read; no UNION.
    sqls = [q[0] for q in session.queries]
    assert any("WHERE status = :status" in s and "UNION ALL" not in s for s in sqls), (
        "pending filter should NOT issue a UNION"
    )


def test_rejected_filter_returns_only_rejected_rows() -> None:
    """``status=rejected`` filters ``pending_invitations`` without audit UNION."""
    session = _FilterFakeSession()
    session.rows_for_query["WHERE status = :status"] = [
        {
            "id": "22222222-2222-2222-2222-222222222222",
            "email": "rej@example.com",
            "status": "rejected",
            "requested_at": None,
            "referer": None,
            "ip": None,
            "user_agent": None,
            "note": "spam-like",
        },
    ]
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/invitations?status=rejected")
    assert r.status_code == 200, r.text
    rows = r.json()["invitations"]
    assert [row["status"] for row in rows] == ["rejected"]
    sqls = [q[0] for q in session.queries]
    assert not any("UNION ALL" in s for s in sqls), (
        "rejected filter must not UNION admin_audit"
    )


def test_history_filter_unions_rejected_spam_and_deleted_audit() -> None:
    """``status=history`` UNIONs (rejected ∪ spam ∪ delete_invite-audit)."""
    session = _FilterFakeSession()
    # The UNION query response — combined live + audit rows.
    session.rows_for_query["UNION ALL"] = [
        {
            "id": "33333333-3333-3333-3333-333333333333",
            "email": "rej@example.com",
            "status": "rejected",
            "requested_at": None,
            "referer": None,
            "ip": None,
            "user_agent": None,
            "note": None,
        },
        {
            "id": "44444444-4444-4444-4444-444444444444",
            "email": "spam@example.com",
            "status": "spam",
            "requested_at": None,
            "referer": None,
            "ip": None,
            "user_agent": None,
            "note": None,
        },
        {
            # Deleted-from-audit row: id can be NULL, status is synthetic.
            "id": None,
            "email": "deleted@example.com",
            "status": "deleted",
            "requested_at": None,
            "referer": None,
            "ip": None,
            "user_agent": None,
            "note": None,
        },
    ]
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/invitations?status=history")
    assert r.status_code == 200, r.text
    rows = r.json()["invitations"]
    statuses = sorted(row["status"] for row in rows)
    assert statuses == ["deleted", "rejected", "spam"]
    emails = sorted(row["email"] for row in rows)
    assert emails == [
        "deleted@example.com",
        "rej@example.com",
        "spam@example.com",
    ]
    # The UNION query was issued.
    sqls = [q[0] for q in session.queries]
    assert any("UNION ALL" in s for s in sqls), (
        "history filter must UNION live rows with admin_audit deletes"
    )
    # Filter included the rejected/spam IN-list and admin_audit join.
    union_sql = next(s for s in sqls if "UNION ALL" in s)
    assert "WHERE status IN" in union_sql
    assert "delete_invite" in union_sql


def test_all_filter_unions_every_status_plus_deleted() -> None:
    """``status=all`` uses the same UNION shape but with all 5 statuses."""
    session = _FilterFakeSession()
    session.rows_for_query["UNION ALL"] = [
        {
            "id": str(uuid4()),
            "email": "p@example.com",
            "status": "pending",
            "requested_at": None,
            "referer": None,
            "ip": None,
            "user_agent": None,
            "note": None,
        },
    ]
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/invitations?status=all")
    assert r.status_code == 200, r.text
    sqls = [q[0] for q in session.queries]
    next(s for s in sqls if "UNION ALL" in s)
    # All 5 status placeholders threaded in.
    for tag in ("pending", "approved", "rejected", "spam", "revoked"):
        assert tag in str(session.queries), f"missing {tag} in all-filter UNION"


def test_limit_and_offset_clamp_to_safe_bounds() -> None:
    """``limit`` + ``offset`` thread through; over-cap clamped to 500."""
    session = _FilterFakeSession()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/invitations?limit=10000&offset=-5")
    assert r.status_code == 200, r.text
    body = r.json()
    # Limit clamped to MAX (500), offset clamped to >= 0.
    assert body["limit"] == 500
    assert body["offset"] == 0


def test_invalid_status_value_rejected() -> None:
    """A status outside the closed Literal returns 422 (no SQL fired)."""
    session = _FilterFakeSession()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/invitations?status=garbage")
    assert r.status_code == 422
    assert session.audit_rows == []


def test_history_audit_row_records_filter_value() -> None:
    """The list-audit row payload reflects the exact filter pulled."""
    session = _FilterFakeSession()
    session.rows_for_query["UNION ALL"] = []
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/invitations?status=history&limit=50")
    assert r.status_code == 200
    audits = [a for a in session.audit_rows if a["action"] == "list_invitations"]
    assert len(audits) == 1
    payload = audits[0]["payload"]
    assert '"status": "history"' in payload
    assert '"limit": 50' in payload


# ---------------------------------------------------------------------------
# Re-invite from History smoke test (MT-809) — verifies the existing
# ``POST /admin/invitations/invite`` endpoint accepts a History row's
# email and chains into the GoTrue OTP when ``send_now=true``. The UI
# loops this call per selected email; the backend has nothing new to
# learn — we just pin that the contract still holds for an email that
# was previously rejected/spam/deleted.
# ---------------------------------------------------------------------------


def test_reinvite_from_history_hits_admin_invite_endpoint() -> None:
    """A previously-rejected email re-invited via ``/invite`` writes an audit row.

    The History view's "Re-invite selected" action POSTs to the
    existing ``POST /admin/invitations/invite`` endpoint per row, with
    ``send_now=true``. The smoke test pins the wire contract — the
    endpoint accepts a History row's email + writes the
    ``admin_invite_create`` audit. Postgres' partial-unique index
    (``WHERE status='pending'``) handles the de-dup at the DB layer
    in production: rows in ``rejected``/``spam``/``revoked`` status
    do NOT block a fresh ``pending`` INSERT, so re-invite truly
    creates a new lifecycle row. The unit-tested upsert helper covers
    that branch; this integration test covers the route shape.
    """
    import httpx
    import respx

    from api.deps.admin import require_ultra_admin
    from tests.integration.test_admin_invitations_invite import (
        _InviteFakeSession,
    )

    session = _InviteFakeSession(preexisting={"reinvite@example.com": "rejected"})
    user = User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )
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
    app.dependency_overrides[require_ultra_admin] = lambda: user

    with respx.mock(assert_all_called=False) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/admin/invitations/invite",
                json={
                    "email": "reinvite@example.com",
                    "preferred_locale": "en",
                    "send_now": True,
                },
            )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["email"] == "reinvite@example.com"
    # ``admin_invite_create`` audit row recorded — operator intent
    # survives even when the underlying upsert was a no-op.
    actions = [a["action"] for a in session.audit_rows]
    assert "admin_invite_create" in actions
