"""Integration tests for ``/admin/billing/processors`` (MT-947 Phase 3).

Covers
------
* GET as admin → 200 with seeded rows.
* POST happy path — row inserted, audit landed, ``is_active=false`` by default.
* PATCH happy path — partial update + audit row.
* DELETE happy path — row removed + audit row, refuses on active row.
* Atomic activation flip — single ``UPDATE … SET is_active = (slug = $1)``
  ensures only one row is active.
* Non-ultra-admin actor → 403 on every mutation.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import contextlib
import json
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from api.routes.admin.billing import _reset_health_cache
from core.config import Settings, get_settings
from core.db.models import User


# ---------------------------------------------------------------------------
# Fake DB session
# ---------------------------------------------------------------------------


class _FakeMappings:
    """Mimic SQLAlchemy ``Result.mappings()`` indexable rows."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def one_or_none(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows or []

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)


class _ProcessorsFakeSession:
    """In-memory ``payment_processors`` + ``admin_audit`` stores."""

    def __init__(self, seeded: list[dict[str, Any]] | None = None) -> None:
        self.rows: list[dict[str, Any]] = list(seeded or [])
        self.audit_rows: list[dict[str, Any]] = []
        self.activate_calls: list[dict[str, Any]] = []
        self.commits: int = 0

    # ------------------------------------------------------------------ helpers

    def _row_for(self, slug: str) -> dict[str, Any] | None:
        return next((r for r in self.rows if r["slug"] == slug), None)

    # ------------------------------------------------------------------ exec

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _FakeResult:
        sql = str(stmt)
        params: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            params = stmt.compile().params

        # Audit row insert.
        if "INSERT INTO admin_audit" in sql:
            self.audit_rows.append(
                {
                    "actor_user_id": params.get("actor"),
                    "actor_email": params.get("actor_email"),
                    "action": params.get("action"),
                    "target": params.get("target"),
                    "payload": params.get("payload"),
                },
            )
            return _FakeResult()

        # SELECT all processors.
        if (
            "SELECT" in sql
            and "FROM payment_processors" in sql
            and "WHERE" not in sql
            and "enabled = true" not in sql
        ):
            return _FakeResult(rows=list(self.rows))

        # SELECT enabled processors (health endpoint).
        if "SELECT slug FROM payment_processors" in sql and "enabled = true" in sql:
            return _FakeResult(
                rows=[{"slug": r["slug"]} for r in self.rows if r.get("enabled")],
            )

        # SELECT one processor by slug.
        if (
            "SELECT" in sql
            and "FROM payment_processors" in sql
            and "WHERE slug" in sql
        ):
            slug = params.get("slug")
            row = self._row_for(slug) if slug else None
            return _FakeResult(rows=[row] if row else [])

        # Atomic activation flip.
        if (
            "UPDATE payment_processors" in sql
            and "is_active = (slug =" in sql
        ):
            target = params.get("target")
            self.activate_calls.append({"target": target})
            for r in self.rows:
                r["is_active"] = r["slug"] == target
            return _FakeResult()

        # Partial UPDATE on processor row.
        if "UPDATE payment_processors" in sql and "SET" in sql:
            slug = params.get("slug")
            row = self._row_for(slug) if slug else None
            if row is not None:
                for k, v in params.items():
                    if k in row:
                        row[k] = v
                if "config_jsonb" in params:
                    row["config_jsonb"] = json.loads(params["config_jsonb"])
            return _FakeResult()

        # INSERT new processor.
        if "INSERT INTO payment_processors" in sql:
            self.rows.append(
                {
                    "id": uuid4(),
                    "slug": params.get("slug"),
                    "display_name": params.get("display_name"),
                    "is_active": False,
                    "enabled": params.get("enabled", True),
                    "config_jsonb": json.loads(params.get("config_jsonb", "{}"))
                    if isinstance(params.get("config_jsonb"), str)
                    else params.get("config_jsonb", {}),
                    "created_at": None,
                    "updated_at": None,
                },
            )
            return _FakeResult()

        # DELETE processor.
        if "DELETE FROM payment_processors" in sql:
            slug = params.get("slug")
            self.rows = [r for r in self.rows if r["slug"] != slug]
            return _FakeResult()

        return _FakeResult()

    async def commit(self) -> None:
        self.commits += 1

    async def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def _ultra_admin_user() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="pro",
    )


def _regular_admin_user() -> User:
    return User(
        id=uuid4(),
        email="regular@example.com",
        is_admin=True,
        is_ultra_admin=False,
        plan="pro",
    )


def _build_app(
    session: Any,
    user: User,
    *,
    ultra_override: bool = True,
) -> FastAPI:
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
    if user.is_admin:
        app.dependency_overrides[require_admin] = lambda: user
    if ultra_override and getattr(user, "is_ultra_admin", False):
        app.dependency_overrides[require_ultra_admin] = lambda: user
    return app


def _seed_rows() -> list[dict[str, Any]]:
    return [
        {
            "id": UUID("00000000-0000-0000-0000-000000000001"),
            "slug": "lemonsqueezy",
            "display_name": "Lemon Squeezy",
            "is_active": True,
            "enabled": True,
            "config_jsonb": {"api_key": "ls_xxx"},
            "created_at": None,
            "updated_at": None,
        },
        {
            "id": UUID("00000000-0000-0000-0000-000000000002"),
            "slug": "stripe",
            "display_name": "Stripe",
            "is_active": False,
            "enabled": True,
            "config_jsonb": {},
            "created_at": None,
            "updated_at": None,
        },
    ]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_health_cache() -> None:
    _reset_health_cache()


def test_list_processors_returns_seeded_rows() -> None:
    """GET ``/admin/billing/processors`` returns every row including
    the active flag and config_jsonb body."""
    session = _ProcessorsFakeSession(seeded=_seed_rows())
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/billing/processors")
    assert r.status_code == 200, r.text
    body = r.json()
    slugs = {p["slug"] for p in body["processors"]}
    assert slugs == {"lemonsqueezy", "stripe"}
    ls = next(p for p in body["processors"] if p["slug"] == "lemonsqueezy")
    assert ls["is_active"] is True
    assert ls["config_jsonb"]["api_key"] == "ls_xxx"


def test_create_processor_writes_audit_row() -> None:
    """POST inserts a fresh row with ``is_active=false`` + writes one
    audit row carrying the slug + display_name."""
    session = _ProcessorsFakeSession(seeded=_seed_rows())
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.post(
            "/admin/billing/processors",
            json={
                "slug": "fastspring",
                "display_name": "FastSpring",
                "enabled": True,
                "config_jsonb": {"api_key": "fs_xxx"},
            },
        )
    assert r.status_code == 201, r.text
    inserted = next(row for row in session.rows if row["slug"] == "fastspring")
    assert inserted["is_active"] is False
    audit = [a for a in session.audit_rows if a["action"] == "billing_processor_create"]
    assert len(audit) == 1
    assert audit[0]["target"] == "fastspring"


def test_create_processor_rejects_duplicate_slug() -> None:
    """POST with an existing slug returns 409 and writes no audit row."""
    session = _ProcessorsFakeSession(seeded=_seed_rows())
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.post(
            "/admin/billing/processors",
            json={
                "slug": "lemonsqueezy",
                "display_name": "Dup",
                "enabled": True,
                "config_jsonb": {},
            },
        )
    assert r.status_code == 409, r.text
    assert not session.audit_rows


def test_patch_processor_partial_update_audits() -> None:
    """PATCH applies only the supplied fields and writes an audit row."""
    session = _ProcessorsFakeSession(seeded=_seed_rows())
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.patch(
            "/admin/billing/processors/stripe",
            json={"display_name": "Stripe (renamed)"},
        )
    assert r.status_code == 200, r.text
    stripe = next(row for row in session.rows if row["slug"] == "stripe")
    assert stripe["display_name"] == "Stripe (renamed)"
    audit = [a for a in session.audit_rows if a["action"] == "billing_processor_patch"]
    assert len(audit) == 1
    assert audit[0]["target"] == "stripe"


def test_delete_active_processor_returns_409() -> None:
    """DELETE on the active row is refused — operator must flip first."""
    session = _ProcessorsFakeSession(seeded=_seed_rows())
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.delete("/admin/billing/processors/lemonsqueezy")
    assert r.status_code == 409, r.text
    # Row still present; no audit row for delete.
    assert any(row["slug"] == "lemonsqueezy" for row in session.rows)
    assert not [a for a in session.audit_rows if a["action"] == "billing_processor_delete"]


def test_delete_inactive_processor_succeeds() -> None:
    """DELETE on a non-active row removes it + writes an audit row."""
    session = _ProcessorsFakeSession(seeded=_seed_rows())
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.delete("/admin/billing/processors/stripe")
    assert r.status_code == 200, r.text
    assert all(row["slug"] != "stripe" for row in session.rows)
    audit = [a for a in session.audit_rows if a["action"] == "billing_processor_delete"]
    assert len(audit) == 1


def test_activate_flip_is_atomic_single_active() -> None:
    """``POST /processors/{slug}/activate`` flips the active row in ONE
    SQL statement so the partial-unique index can never see two."""
    session = _ProcessorsFakeSession(seeded=_seed_rows())
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.post("/admin/billing/processors/stripe/activate")
    assert r.status_code == 200, r.text
    # Exactly one row carries the flag.
    active = [row for row in session.rows if row["is_active"]]
    assert len(active) == 1
    assert active[0]["slug"] == "stripe"
    # Single atomic UPDATE — no race window.
    assert len(session.activate_calls) == 1
    assert session.activate_calls[0]["target"] == "stripe"
    audit = [
        a for a in session.audit_rows if a["action"] == "billing_processor_activate"
    ]
    assert len(audit) == 1
    assert audit[0]["target"] == "stripe"


def test_activate_unknown_slug_returns_404() -> None:
    """Activating a slug we do not have returns 404."""
    session = _ProcessorsFakeSession(seeded=_seed_rows())
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.post("/admin/billing/processors/nope/activate")
    assert r.status_code == 404, r.text


def test_test_webhook_audits_outcome_when_registry_missing() -> None:
    """``POST /processors/{slug}/test-webhook`` still audits the call
    even when Phase 1 is not on disk — the audit row records the
    ``registry_unavailable`` reason so the operator can correlate."""
    session = _ProcessorsFakeSession(seeded=_seed_rows())
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.post("/admin/billing/processors/lemonsqueezy/test-webhook")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"]["ok"] is False
    audit = [
        a
        for a in session.audit_rows
        if a["action"] == "billing_processor_test_webhook"
    ]
    assert len(audit) == 1


def test_non_ultra_admin_cannot_create_processor() -> None:
    """A regular admin (in_admin but not in env allowlist) hits 403 on
    POST. The actual gate runs because we do NOT override
    ``require_ultra_admin`` for this user."""
    session = _ProcessorsFakeSession(seeded=_seed_rows())
    app = _build_app(
        session,
        _regular_admin_user(),
        ultra_override=False,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.post(
            "/admin/billing/processors",
            json={
                "slug": "paddle",
                "display_name": "Paddle",
                "enabled": True,
                "config_jsonb": {},
            },
        )
    assert r.status_code == 403, f"Expected 403, got {r.status_code}: {r.text}"
    # No row inserted, no audit written.
    assert all(row["slug"] != "paddle" for row in session.rows)
    assert not session.audit_rows


def test_non_ultra_admin_cannot_activate_processor() -> None:
    """Non-ultra-admin POST to ``/activate`` returns 403."""
    session = _ProcessorsFakeSession(seeded=_seed_rows())
    app = _build_app(
        session,
        _regular_admin_user(),
        ultra_override=False,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.post("/admin/billing/processors/stripe/activate")
    assert r.status_code == 403, f"Expected 403, got {r.status_code}: {r.text}"
    assert not session.activate_calls
