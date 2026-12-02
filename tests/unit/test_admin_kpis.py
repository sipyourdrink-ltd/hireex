"""Unit tests for ``/admin/kpis`` (MT-872).

The KPI route fans three SQL statements through ``AsyncSession``:

* one CTE-driven ``SELECT`` returning the six aggregate tiles,
* a 30-day daily ``or_spend`` series,
* a 30-day daily ``signups`` series.

We stub the session so each ``execute`` call returns a deterministic
mappings shape, then assert the route response wires the values into
the tile dict, computes the conversion rate, and includes both daily
series.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.dependencies import get_db
from api.deps.auth import get_current_user, require_admin
from api.routes.admin.kpis import router as kpis_router
from core.config import Settings, get_settings
from core.db.models import User


class _StubSession:
    """Async session stub returning canned mappings keyed off SQL shape."""

    def __init__(
        self,
        *,
        aggregates: dict[str, int],
        or_series: list[dict[str, Any]],
        signup_series: list[dict[str, Any]],
    ) -> None:
        self._aggregates = aggregates
        self._or_series = or_series
        self._signup_series = signup_series
        self.audit_actions: list[str] = []
        self.committed = False

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> Any:
        sql = str(stmt)
        if "INSERT INTO admin_audit" in sql:
            params = stmt.compile().params if hasattr(stmt, "compile") else {}
            self.audit_actions.append(params.get("action", ""))
            return _ScalarOrNoneResult(0)
        if "WITH window_30d" in sql:
            return _MappingsResult([self._aggregates])
        # Both series queries start with ``WITH days AS``; discriminate
        # via the joined table name (``model_calls`` for OR-spend,
        # ``users`` for signups). Whitespace in raw SQL (``LEFT JOIN
        # model_calls mc``) means we keyword-match on the bare table
        # name to stay tolerant of indent reflow.
        if "model_calls" in sql:
            return _MappingsResult(self._or_series)
        if "users" in sql:
            return _MappingsResult(self._signup_series)
        return _MappingsResult([])

    async def commit(self) -> None:
        self.committed = True

    async def close(self) -> None:
        pass


class _ScalarOrNoneResult:
    def __init__(self, v: int) -> None:
        self._v = v

    def scalar_one_or_none(self) -> int:
        return self._v


class _MappingsResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _Mappings:
        return _Mappings(self._rows)


class _Mappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def one_or_none(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


def _build_app(session: Any) -> FastAPI:
    """Mount the KPIs router on a clean FastAPI app with auth/db overrides."""
    user = User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )
    app = FastAPI()
    app.include_router(kpis_router, prefix="/admin")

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


def _aggregates(**overrides: int) -> dict[str, int]:
    """Return a baseline aggregate fixture, overrideable per-test."""
    base = {
        "mau": 320,
        "paid_users": 25,
        "mrr_cents": 72500,
        "or_spend_24h_cents": 1840,
        "drain_24h": 487,
        "signups_30d_total": 200,
        "signups_30d_paid": 12,
    }
    base.update(overrides)
    return base


def test_kpis_route_returns_all_six_tiles_with_correct_arithmetic() -> None:
    """Happy path — every tile maps 1:1 to the aggregate fixture."""
    or_series = [{"day": "2026-04-01", "cents": 100}]
    signup_series = [{"day": "2026-04-01", "count": 5}]
    session = _StubSession(
        aggregates=_aggregates(),
        or_series=or_series,
        signup_series=signup_series,
    )
    app = _build_app(session)
    with TestClient(app) as client:
        r = client.get("/admin/kpis")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mau"] == 320
    assert body["paid_users"] == 25
    assert body["mrr_cents"] == 72500
    assert body["or_spend_24h_cents"] == 1840
    assert body["drain_24h"] == 487
    # 12 / 200 → 0.06 conversion rate.
    assert body["free_to_paid_30d"] == 0.06
    assert body["signups_30d_total"] == 200
    assert body["signups_30d_paid"] == 12
    assert body["or_spend_30d_series"] == or_series
    assert body["signups_30d_series"] == signup_series
    assert body["window_days"] == 30


def test_kpis_route_handles_zero_signups_without_div_zero() -> None:
    """No signups in the window → conversion rate is 0.0, no 500."""
    session = _StubSession(
        aggregates=_aggregates(signups_30d_total=0, signups_30d_paid=0),
        or_series=[],
        signup_series=[],
    )
    app = _build_app(session)
    with TestClient(app) as client:
        r = client.get("/admin/kpis")
    assert r.status_code == 200
    body = r.json()
    assert body["free_to_paid_30d"] == 0.0
    assert body["or_spend_30d_series"] == []
    assert body["signups_30d_series"] == []


def test_kpis_route_writes_audit_row_with_view_kpis_action() -> None:
    """MT-19 audit invariant — every read of growth aggregates is logged."""
    session = _StubSession(
        aggregates=_aggregates(),
        or_series=[],
        signup_series=[],
    )
    app = _build_app(session)
    with TestClient(app) as client:
        r = client.get("/admin/kpis")
    assert r.status_code == 200
    assert "view_kpis" in session.audit_actions
    # The route must commit the audit row even on a successful read so
    # the row is durable rather than rolled back with the request scope.
    assert session.committed is True


def test_kpis_route_coerces_null_aggregates_to_zero() -> None:
    """Empty DB → every tile is 0; route never raises on ``None`` rows."""

    class _NullSession:
        def __init__(self) -> None:
            self.committed = False

        async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> Any:
            sql = str(stmt)
            if "INSERT INTO admin_audit" in sql:
                return _ScalarOrNoneResult(0)
            if "WITH window_30d" in sql:
                return _MappingsResult([])
            return _MappingsResult([])

        async def commit(self) -> None:
            self.committed = True

        async def close(self) -> None:
            pass

    session = _NullSession()
    app = _build_app(session)
    with TestClient(app) as client:
        r = client.get("/admin/kpis")
    assert r.status_code == 200
    body = r.json()
    for k in (
        "mau",
        "paid_users",
        "mrr_cents",
        "or_spend_24h_cents",
        "drain_24h",
        "signups_30d_total",
        "signups_30d_paid",
    ):
        assert body[k] == 0, f"{k} should coerce to 0 on empty DB"
    assert body["free_to_paid_30d"] == 0.0
