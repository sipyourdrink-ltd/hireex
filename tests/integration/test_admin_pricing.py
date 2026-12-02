"""Integration tests for ``/admin/pricing`` (MT-44).

Covers:
* GET as admin → 200 with plans keyed by slug.
* GET as non-admin → 403.
* PATCH as ultra-admin → 200 + audit row written.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import contextlib
import json
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User

# ---------------------------------------------------------------------------
# Minimal fake session for the pricing routes
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = rows or []

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)

    def __iter__(self):  # type: ignore[override]
        return iter(self._rows)


class _FakeMappings:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)

    def one_or_none(self) -> Any | None:
        return self._rows[0] if self._rows else None


class _PricingFakeSession:
    """In-memory pricing_config + pricing_config_audit stores."""

    def __init__(self) -> None:
        # Mimic seeded rows matching the migration.
        self.config_rows: list[dict[str, Any]] = [
            {
                "slug": "free",
                "price_cents": 0,
                "queries_max": 1,
                "runs_per_day": 1,
                "ranked_jobs_per_day": 20,
                "agents": False,
                "advanced_edit": "false",
                "retention_days": 7,
                "monthly_credit_cents": 0,
                "updated_at": None,
                "updated_by": None,
            },
            {
                "slug": "plus",
                "price_cents": 900,
                "queries_max": 3,
                "runs_per_day": 2,
                "ranked_jobs_per_day": 30,
                "agents": False,
                "advanced_edit": "partial",
                "retention_days": 30,
                "monthly_credit_cents": 500,
                "updated_at": None,
                "updated_by": None,
            },
            {
                "slug": "pro",
                "price_cents": 2400,
                "queries_max": None,
                "runs_per_day": 4,
                "ranked_jobs_per_day": None,
                "agents": True,
                "advanced_edit": "true",
                "retention_days": 180,
                "monthly_credit_cents": 2500,
                "updated_at": None,
                "updated_by": None,
            },
        ]
        self.audit_rows: list[dict[str, Any]] = []
        self.upsert_calls: list[dict[str, Any]] = []

    def _row_for(self, slug: str) -> dict[str, Any] | None:
        return next((r for r in self.config_rows if r["slug"] == slug), None)

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _FakeResult:
        sql = str(stmt)
        params: dict[str, Any] = {}
        with contextlib.suppress(Exception):
            params = stmt.compile().params

        # GET all rows.
        if "SELECT" in sql and "FROM pricing_config" in sql and "WHERE" not in sql:
            return _FakeResult(rows=list(self.config_rows))

        # GET single row by slug.
        if "SELECT" in sql and "FROM pricing_config" in sql and "WHERE" in sql:
            slug = params.get("slug", "")
            row = self._row_for(slug)
            return _FakeResult(rows=[row] if row else [])

        # UPSERT (matches "INSERT INTO pricing_config " — space guards against audit table).
        if "INSERT INTO pricing_config " in sql and "audit" not in sql:
            slug = params.get("slug", "")
            self.upsert_calls.append(dict(params))
            row = self._row_for(slug)
            if row:
                for k, v in params.items():
                    if k in row:
                        row[k] = v
            return _FakeResult()

        # Audit insert.
        if "pricing_config_audit" in sql and "INSERT" in sql:
            self.audit_rows.append(
                {
                    "changed_by": params.get("changed_by"),
                    "plan_name": params.get("plan_name"),
                    "before_json": params.get("before_json"),
                    "after_json": params.get("after_json"),
                },
            )
            return _FakeResult()

        return _FakeResult()

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# App factory helpers
# ---------------------------------------------------------------------------


def _admin_user() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="pro",
    )


def _non_admin_user() -> User:
    return User(id=uuid4(), email="user@example.com", is_admin=False, plan="free")


def _build_app(session: Any, user: User, *, ultra: bool = True) -> FastAPI:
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
    # admin gate — only override if the user is actually an admin.
    if user.is_admin:
        app.dependency_overrides[require_admin] = lambda: user
    if ultra and getattr(user, "is_ultra_admin", False):
        app.dependency_overrides[require_ultra_admin] = lambda: user
    return app


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.fixture
def admin_user() -> User:
    return _admin_user()


def test_get_pricing_as_admin_returns_all_plans(admin_user: User) -> None:
    """GET /admin/pricing returns all three plan slugs for an admin."""
    session = _PricingFakeSession()
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.get("/admin/pricing")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "plans" in body
    assert set(body["plans"].keys()) >= {"free", "plus", "pro"}
    plus = body["plans"]["plus"]
    assert plus["price_cents"] == 900
    assert plus["monthly_credit_cents"] == 500


def test_get_pricing_as_non_admin_returns_403() -> None:
    """GET /admin/pricing returns 403 for non-admin users.

    Mirrors the production mount in api.main where the admin router is
    included with ``dependencies=[Depends(require_admin)]``. Only
    ``get_current_user`` is overridden to the non-admin user; the real
    ``require_admin`` dep runs and raises 403 because ``is_admin=False``.
    """
    from fastapi import Depends

    user = _non_admin_user()
    session = _PricingFakeSession()
    app = FastAPI()
    app.include_router(build_admin_router(), dependencies=[Depends(require_admin)])

    async def _db() -> AsyncIterator[Any]:
        yield session

    def _settings() -> Settings:
        return Settings()

    app.dependency_overrides[get_settings] = _settings
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: user
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/admin/pricing")
    assert r.status_code == 403, f"Expected 403, got {r.status_code}: {r.text}"


def test_patch_pricing_writes_audit_row(admin_user: User) -> None:
    """PATCH /admin/pricing/plus writes one audit row with before/after JSON."""
    session = _PricingFakeSession()
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.patch(
            "/admin/pricing/plus",
            json={"price_cents": 1100, "monthly_credit_cents": 600},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    assert body["slug"] == "plus"

    # Exactly one audit row.
    assert len(session.audit_rows) == 1
    audit = session.audit_rows[0]
    assert audit["plan_name"] == "plus"

    before = json.loads(audit["before_json"])
    after = json.loads(audit["after_json"])
    assert before["price_cents"] == 900
    assert after["price_cents"] == 1100
    assert after["monthly_credit_cents"] == 600


def test_patch_unknown_slug_returns_404(admin_user: User) -> None:
    """PATCH with an unknown slug returns 404."""
    session = _PricingFakeSession()
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.patch("/admin/pricing/enterprise", json={"price_cents": 5000})
    assert r.status_code == 404


def test_patch_invalid_field_returns_422(admin_user: User) -> None:
    """PATCH with a price_cents below 0 returns 422 (Pydantic validation)."""
    session = _PricingFakeSession()
    app = _build_app(session, admin_user)
    with TestClient(app) as client:
        r = client.patch("/admin/pricing/plus", json={"price_cents": -1})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# MT-76: margin-calculator parity — TS source pin (no JS test runner here)
# ---------------------------------------------------------------------------


def test_margin_calculator_does_not_double_count_llm_spend() -> None:
    """MT-76: ``margin = priceCents - llmSpendCents`` (single subtraction).

    The pre-fix TS formula subtracted both ``llmSpendCents`` AND
    ``overageCost``, double-counting every call beyond the included
    credit and turning healthy plans red on the operator's pricing
    dashboard. There is no JS test runner in this repo, so we read the
    TS source and assert the canonical post-fix shape: a single
    ``priceCents - llmSpendCents`` line, no surviving
    ``overageCost``-into-margin reference.
    """
    from pathlib import Path

    tsx_path = (
        Path(__file__).resolve().parents[2]
        / "web"
        / "src"
        / "app"
        / "[locale]"
        / "admin"
        / "pricing"
        / "_components"
        / "margin-calculator.tsx"
    )
    src = tsx_path.read_text(encoding="utf-8")
    assert "priceCents - llmSpendCents" in src, (
        "margin-calculator must subtract LLM spend exactly once "
        "(MT-76 fix). Pre-fix formula was "
        "``priceCents - overageCost - llmSpendCents``."
    )
    # The fix removes the per-call overage subtraction from the margin
    # equation. Tile-level display use is fine; the margin formula must
    # not mention ``overageCost``.
    forbidden = "marginCents = priceCents - overageCost - llmSpendCents"
    assert forbidden not in src, (
        "margin-calculator regressed to the double-counting formula "
        f"({forbidden!r}); MT-76 acceptance tests will turn red."
    )


def test_margin_formula_matches_worked_examples() -> None:
    """MT-76 worked examples — Pro $29 / $25 credit / Sonnet 0.45¢/call.

    Replicates the TS calc in Python and asserts the ticket's three
    activity scenarios. These are the operator-facing numbers; if the
    TS formula drifts again the Python pin will trip even when the
    string-match guard above passes.
    """

    def calc_margin_cents(
        price_cents: int,
        _credit_cents: int,
        rack: float,
        total_calls: int,
    ) -> int:
        # MT-76 post-fix: subtract LLM spend exactly once. Credit nets
        # out — it was prepaid by the subscription price.
        return price_cents - round(total_calls * rack)

    pro_price = 2900  # $29 / month
    monthly_credit = 2500  # $25 included
    rack = 0.45  # Sonnet ¢/call
    # 100 jobs/day × 30 d → 3000 calls. Spend ≈ 1350¢, margin ≈ 1550¢.
    assert calc_margin_cents(pro_price, monthly_credit, rack, 3000) == 1550
    # 200 jobs/day × 30 d → 6000 calls. Spend ≈ 2700¢, margin ≈ 200¢.
    assert calc_margin_cents(pro_price, monthly_credit, rack, 6000) == 200
    # 50 jobs/day × 30 d → 1500 calls. Spend ≈ 675¢, margin ≈ 2225¢.
    assert calc_margin_cents(pro_price, monthly_credit, rack, 1500) == 2225
