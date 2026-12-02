"""Integration tests for ``/admin/billing/products`` (MT-947 Phase 3).

Covers
------
* GET as admin → 200 with seeded mapping rows.
* POST happy path — row inserted, audit landed.
* PATCH happy path — partial update + audit row.
* DELETE happy path — row removed + audit row.
* Non-ultra-admin actor → 403 on every mutation.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import contextlib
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


class _ProductsFakeSession:
    """In-memory shim covering ``payment_processors`` +
    ``payment_processor_products`` + audit."""

    def __init__(
        self,
        *,
        processors: list[dict[str, Any]] | None = None,
        products: list[dict[str, Any]] | None = None,
    ) -> None:
        self.processors: list[dict[str, Any]] = list(processors or [])
        self.products: list[dict[str, Any]] = list(products or [])
        self.audit_rows: list[dict[str, Any]] = []
        self.commits: int = 0

    def _processor_for(self, slug: str) -> dict[str, Any] | None:
        return next((p for p in self.processors if p["slug"] == slug), None)

    def _product_for(self, pid: str) -> dict[str, Any] | None:
        return next((p for p in self.products if str(p["id"]) == str(pid)), None)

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

        # SELECT processor by slug (used by POST validation).
        if (
            "SELECT" in sql
            and "FROM payment_processors" in sql
            and "WHERE slug" in sql
        ):
            slug = params.get("slug")
            row = self._processor_for(slug) if slug else None
            return _FakeResult(rows=[row] if row else [])

        # SELECT all processors (for list endpoint).
        if (
            "SELECT" in sql
            and "FROM payment_processors" in sql
            and "WHERE" not in sql
        ):
            return _FakeResult(rows=list(self.processors))

        # SELECT joined products.
        if (
            "FROM payment_processor_products" in sql
            and "JOIN payment_processors" in sql
        ):
            slug_filter = params.get("slug")
            joined: list[dict[str, Any]] = []
            for prod in self.products:
                proc = next(
                    (p for p in self.processors if p["id"] == prod["processor_id"]),
                    None,
                )
                if proc is None:
                    continue
                if slug_filter and proc["slug"] != slug_filter:
                    continue
                joined.append(
                    {
                        "id": prod["id"],
                        "processor_id": prod["processor_id"],
                        "processor_slug": proc["slug"],
                        "hireex_slug": prod["hireex_slug"],
                        "hireex_kind": prod["hireex_kind"],
                        "external_id": prod["external_id"],
                        "created_at": None,
                    },
                )
            return _FakeResult(rows=joined)

        # SELECT one product by id.
        if (
            "SELECT" in sql
            and "FROM payment_processor_products" in sql
            and "WHERE id" in sql
        ):
            pid = params.get("pid")
            row = self._product_for(pid) if pid else None
            return _FakeResult(rows=[row] if row else [])

        # INSERT product.
        if "INSERT INTO payment_processor_products" in sql:
            new = {
                "id": uuid4(),
                "processor_id": UUID(params["pid"])
                if isinstance(params.get("pid"), str)
                else params.get("pid"),
                "hireex_slug": params.get("hireex_slug"),
                "hireex_kind": params.get("hireex_kind"),
                "external_id": params.get("external_id"),
                "created_at": None,
            }
            self.products.append(new)
            return _FakeResult()

        # UPDATE product.
        if "UPDATE payment_processor_products" in sql:
            pid = params.get("pid")
            row = self._product_for(pid) if pid else None
            if row is not None:
                for k, v in params.items():
                    if k == "pid":
                        continue
                    if k in row:
                        row[k] = v
            return _FakeResult()

        # DELETE product.
        if "DELETE FROM payment_processor_products" in sql:
            pid = params.get("pid")
            self.products = [p for p in self.products if str(p["id"]) != str(pid)]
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


def _build_app(session: Any, user: User, *, ultra_override: bool = True) -> FastAPI:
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


def _seed_session() -> _ProductsFakeSession:
    proc_id = UUID("00000000-0000-0000-0000-000000000001")
    return _ProductsFakeSession(
        processors=[
            {
                "id": proc_id,
                "slug": "lemonsqueezy",
                "display_name": "Lemon Squeezy",
                "is_active": True,
                "enabled": True,
                "config_jsonb": {},
                "created_at": None,
                "updated_at": None,
            },
        ],
        products=[
            {
                "id": UUID("00000000-0000-0000-0000-000000000010"),
                "processor_id": proc_id,
                "hireex_slug": "plan_plus",
                "hireex_kind": "plan",
                "external_id": "var_111",
                "created_at": None,
            },
        ],
    )


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_health_cache() -> None:
    _reset_health_cache()


def test_list_products_returns_joined_rows() -> None:
    """GET ``/admin/billing/products`` returns the join with the
    processor slug so the UI can render the column without a second
    fetch."""
    session = _seed_session()
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/billing/products")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["products"]) == 1
    row = body["products"][0]
    assert row["processor_slug"] == "lemonsqueezy"
    assert row["hireex_slug"] == "plan_plus"
    assert row["external_id"] == "var_111"


def test_create_product_writes_audit_row() -> None:
    """POST inserts a fresh mapping row + writes an audit row keyed
    ``processor_slug:hireex_slug``."""
    session = _seed_session()
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.post(
            "/admin/billing/products",
            json={
                "processor_slug": "lemonsqueezy",
                "hireex_slug": "plan_pro",
                "hireex_kind": "plan",
                "external_id": "var_222",
            },
        )
    assert r.status_code == 201, r.text
    assert any(p["hireex_slug"] == "plan_pro" for p in session.products)
    audit = [a for a in session.audit_rows if a["action"] == "billing_product_create"]
    assert len(audit) == 1
    assert audit[0]["target"] == "lemonsqueezy:plan_pro"


def test_create_product_unknown_processor_returns_404() -> None:
    """POST referencing a non-existent processor slug returns 404."""
    session = _seed_session()
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.post(
            "/admin/billing/products",
            json={
                "processor_slug": "ghost",
                "hireex_slug": "plan_pro",
                "hireex_kind": "plan",
                "external_id": "var_222",
            },
        )
    assert r.status_code == 404, r.text
    assert not session.audit_rows


def test_patch_product_updates_external_id_and_audits() -> None:
    """PATCH applies the partial body and writes an audit row."""
    session = _seed_session()
    app = _build_app(session, _ultra_admin_user())
    pid = str(session.products[0]["id"])
    with TestClient(app) as client:
        r = client.patch(
            f"/admin/billing/products/{pid}",
            json={"external_id": "var_999"},
        )
    assert r.status_code == 200, r.text
    assert session.products[0]["external_id"] == "var_999"
    audit = [a for a in session.audit_rows if a["action"] == "billing_product_patch"]
    assert len(audit) == 1
    assert audit[0]["target"] == pid


def test_delete_product_removes_row_and_audits() -> None:
    """DELETE removes the row and writes an audit row."""
    session = _seed_session()
    app = _build_app(session, _ultra_admin_user())
    pid = str(session.products[0]["id"])
    with TestClient(app) as client:
        r = client.delete(f"/admin/billing/products/{pid}")
    assert r.status_code == 200, r.text
    assert not session.products
    audit = [a for a in session.audit_rows if a["action"] == "billing_product_delete"]
    assert len(audit) == 1


def test_delete_unknown_product_returns_404() -> None:
    """DELETE on an unknown id returns 404."""
    session = _seed_session()
    app = _build_app(session, _ultra_admin_user())
    bogus = str(uuid4())
    with TestClient(app) as client:
        r = client.delete(f"/admin/billing/products/{bogus}")
    assert r.status_code == 404, r.text


def test_non_ultra_admin_cannot_create_product() -> None:
    """Regular admin → 403 on POST. The actual ultra-admin gate runs
    because we do NOT override ``require_ultra_admin``."""
    session = _seed_session()
    app = _build_app(
        session,
        _regular_admin_user(),
        ultra_override=False,
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.post(
            "/admin/billing/products",
            json={
                "processor_slug": "lemonsqueezy",
                "hireex_slug": "plan_pro",
                "hireex_kind": "plan",
                "external_id": "var_222",
            },
        )
    assert r.status_code == 403, f"Expected 403, got {r.status_code}: {r.text}"
    assert not session.audit_rows


def test_non_ultra_admin_cannot_delete_product() -> None:
    """Regular admin → 403 on DELETE."""
    session = _seed_session()
    app = _build_app(
        session,
        _regular_admin_user(),
        ultra_override=False,
    )
    pid = str(session.products[0]["id"])
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.delete(f"/admin/billing/products/{pid}")
    assert r.status_code == 403, f"Expected 403, got {r.status_code}: {r.text}"
    assert session.products  # row still present


def test_invalid_hireex_kind_returns_422() -> None:
    """``hireex_kind`` outside ``plan|topup|addon`` is a Pydantic 422."""
    session = _seed_session()
    app = _build_app(session, _ultra_admin_user())
    with TestClient(app) as client:
        r = client.post(
            "/admin/billing/products",
            json={
                "processor_slug": "lemonsqueezy",
                "hireex_slug": "plan_pro",
                "hireex_kind": "subscription",
                "external_id": "var_222",
            },
        )
    assert r.status_code == 422
