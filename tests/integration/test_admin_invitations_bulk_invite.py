"""Integration tests for ``POST /admin/invitations/bulk-invite`` (MT-808).

Covers the CSV upload flow:

* Header auto-detect (CSV with header row vs CSV without).
* In-file dedupe — same email twice in the upload only inserts once.
* Pre-existing pending row — count goes to ``already_existed`` not
  ``inserted``; status is preserved.
* Invalid rows surfaced in ``errors`` while valid rows still insert.
* 1,001-row upload → 413, no rows touched.
* ``send_now=true`` chains into GoTrue OTP for newly-pending rows.

GoTrue is mocked via ``respx``; the DB session is faked with the same
shim as the single-invite tests so the suite stays decoupled from a
live Postgres.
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
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User

# Reuse the in-memory shim from the single-invite test module so the
# two test files share one source of SQL truth — duplicating the shim
# would let the two routes drift on what they query.
from tests.integration.test_admin_invitations_invite import (
    _InviteFakeSession,
)

# excluded-pending-rewrite: the email catalogs are removed; these tests run
# the mail paths on the raw-key fallback of ``core.i18n.t``.
pytestmark = pytest.mark.usefixtures("i18n_raw_key_fallback")

# ---------------------------------------------------------------------------
# App fixture
# ---------------------------------------------------------------------------


def _ultra_admin() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )


def _build_app(session: Any, user: User) -> FastAPI:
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
    return app


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_bulk_invite_csv_with_header_row() -> None:
    """Header row auto-detected + skipped; valid rows inserted."""
    csv_body = (
        b"email,note\n"
        b"alpha@example.com,first\n"
        b"beta@example.com,second\n"
        b"gamma@example.com,\n"
    )
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.post(
            "/admin/invitations/bulk-invite",
            files={"file": ("invites.csv", csv_body, "text/csv")},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] == 3
    assert body["inserted"] == 3
    assert body["already_existed"] == 0
    assert body["sent"] == 0
    assert body["errors"] == []
    # All three rows landed in the fake table.
    assert set(session.rows_by_email) == {
        "alpha@example.com",
        "beta@example.com",
        "gamma@example.com",
    }
    # One rollup audit row.
    bulk_audits = [a for a in session.audit_rows if a["action"] == "admin_invite_bulk"]
    assert len(bulk_audits) == 1
    assert '"emails_attempted": 3' in bulk_audits[0]["payload"]
    assert '"emails_inserted": 3' in bulk_audits[0]["payload"]


def test_bulk_invite_csv_without_header_row() -> None:
    """No header (first row's first cell is an email) → all rows inserted."""
    csv_body = b"alpha@example.com\nbeta@example.com,note-b\n"
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.post(
            "/admin/invitations/bulk-invite",
            files={"file": ("invites.csv", csv_body, "text/csv")},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] == 2
    assert body["inserted"] == 2
    assert body["already_existed"] == 0
    assert body["errors"] == []


def test_bulk_invite_dedupes_within_file() -> None:
    """Same email twice → one insert + one ``duplicate_in_file`` error."""
    csv_body = (
        b"alpha@example.com\n"
        b"ALPHA@example.com\n"  # case + dedupe via lowercase
        b"beta@example.com\n"
    )
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.post(
            "/admin/invitations/bulk-invite",
            files={"file": ("invites.csv", csv_body, "text/csv")},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] == 3
    assert body["inserted"] == 2
    assert body["already_existed"] == 0
    # The duplicate carries the post-normalisation form so the operator
    # sees the canonical email in the UI error chip.
    assert any(
        e["reason"] == "duplicate_in_file" and e["email"] == "alpha@example.com"
        for e in body["errors"]
    )
    # Only the two unique emails landed.
    assert set(session.rows_by_email) == {
        "alpha@example.com",
        "beta@example.com",
    }


def test_bulk_invite_oversize_returns_413_no_rows_touched() -> None:
    """1,001 rows → 413 + no inserts + no audit."""
    rows = [f"u{i}@example.com" for i in range(1001)]
    csv_body = ("\n".join(rows) + "\n").encode("utf-8")
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.post(
            "/admin/invitations/bulk-invite",
            files={"file": ("big.csv", csv_body, "text/csv")},
        )
    assert r.status_code == 413, r.text
    assert "too_many_rows" in r.json()["detail"]
    assert session.rows_by_email == {}
    assert session.audit_rows == []


def test_bulk_invite_partial_errors_still_inserts_valid_rows() -> None:
    """Mixed valid + invalid rows: invalid land in ``errors``; valid still insert."""
    csv_body = (
        b"alpha@example.com\n"  # OK
        b"no-at-here\n"  # invalid: no @
        b"lacks-dot@nodot\n"  # invalid: no domain dot
        b"beta@example.com\n"  # OK
        b"  \n"  # blank — silently skipped
        b"delta@example.com\n"  # OK
    )
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.post(
            "/admin/invitations/bulk-invite",
            files={"file": ("mixed.csv", csv_body, "text/csv")},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    # Five non-blank rows seen; blanks silently skipped by the parser.
    assert body["accepted"] == 5
    assert body["inserted"] == 3
    assert body["already_existed"] == 0
    assert len(body["errors"]) == 2
    reasons = sorted(e["reason"] for e in body["errors"])
    assert reasons == ["invalid_email:no_at", "invalid_email:no_domain_dot"]
    assert set(session.rows_by_email) == {
        "alpha@example.com",
        "beta@example.com",
        "delta@example.com",
    }


def test_bulk_invite_existing_pending_row_not_duplicated() -> None:
    """An email already in ``pending_invitations`` lands in ``already_existed``."""
    session = _InviteFakeSession(preexisting={"already@example.com": "pending"})
    csv_body = b"already@example.com\nfresh@example.com\n"
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.post(
            "/admin/invitations/bulk-invite",
            files={"file": ("mix.csv", csv_body, "text/csv")},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] == 2
    assert body["inserted"] == 1
    assert body["already_existed"] == 1
    assert body["errors"] == []
    # Two rows total, status of the pre-existing row preserved.
    assert session.rows_by_email["already@example.com"]["status"] == "pending"
    assert session.rows_by_email["fresh@example.com"]["status"] == "pending"


def test_bulk_invite_send_now_fires_gotrue_for_pending_rows() -> None:
    """``send_now=true`` chains into approve+OTP; one OTP per pending row."""
    csv_body = b"first@example.com\nsecond@example.com\n"
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with respx.mock(assert_all_called=False) as mock:
        otp = mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/admin/invitations/bulk-invite?send_now=true&preferred_locale=en",
                files={"file": ("invites.csv", csv_body, "text/csv")},
            )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["inserted"] == 2
    assert body["sent"] == 2
    assert otp.call_count == 2
    # Two send_invite audits + one rollup.
    send_audits = [a for a in session.audit_rows if a["action"] == "send_invite"]
    bulk_audits = [a for a in session.audit_rows if a["action"] == "admin_invite_bulk"]
    assert len(send_audits) == 2
    assert len(bulk_audits) == 1
    # Both rows are now approved.
    assert all(row["status"] == "approved" for row in session.rows_by_email.values())


def test_bulk_invite_handles_utf8_bom_excel_export() -> None:
    """Excel-style UTF-8 BOM at the file head is silently stripped."""
    csv_body = b"\xef\xbb\xbfemail\nalpha@example.com\nbeta@example.com\n"
    session = _InviteFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.post(
            "/admin/invitations/bulk-invite",
            files={"file": ("excel.csv", csv_body, "text/csv")},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] == 2
    assert body["inserted"] == 2
    assert "alpha@example.com" in session.rows_by_email
