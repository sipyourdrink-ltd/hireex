"""Integration tests for ``/admin/dashboard`` (MT-19).

The dashboard tile values come from six SQL aggregates. We stub the
session so each query returns a known cents value, then assert the
route response shape and arithmetic (margin = charged − actual).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api.dependencies import get_db
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.admin.dashboard import _clear_dashboard_cache
from core.config import Settings, get_settings
from core.db.models import User


class _DashSession:
    """Stub that returns the dashboard-snapshot CTE row from a fixture.

    MT-620: the production query collapses six tiles into a single
    ``SELECT`` whose result is consumed via ``result.mappings().one()``.
    The stub mirrors that shape: every ``execute`` call yields a single
    row keyed by the same column aliases the route reads.

    MT-628: also captures ``INSERT INTO admin_audit`` writes so the
    audit-coverage regression can assert on action + payload.
    """

    def __init__(self, fixture: dict[str, int]) -> None:
        self.fixture = fixture
        self.last_sql: str = ""
        self.audit_rows: list[dict[str, Any]] = []

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> Any:
        sql = str(stmt)
        if "INSERT INTO admin_audit" in sql:
            params = stmt.compile().params if hasattr(stmt, "compile") else {}
            self.audit_rows.append(
                {
                    "actor": params.get("actor"),
                    "action": params.get("action"),
                    "target": params.get("target"),
                    "payload": params.get("payload"),
                }
            )

            class _AuditResult:
                def scalar_one_or_none(self) -> int:
                    return 0

            return _AuditResult()
        # MT-628: snapshot the dashboard CTE only — the audit INSERT
        # would otherwise overwrite ``last_sql`` and break the contract
        # tests that pin the SQL shape.
        self.last_sql = sql
        row = {
            "mrr_cents": self.fixture["mrr_cents"],
            "paying_users": self.fixture["paying_users"],
            "cancellations": self.fixture["cancellations"],
            "wallet_float": self.fixture["wallet_float_cents"],
            "or_cost_actual": self.fixture["or_cost_actual"],
            "or_cost_charged": self.fixture["or_cost_charged"],
        }

        class _Mappings:
            def __init__(self, value: dict[str, int]) -> None:
                self._v = value

            def one(self) -> dict[str, int]:
                return self._v

            def one_or_none(self) -> dict[str, int]:
                return self._v

        class _Result:
            def __init__(self, value: dict[str, int]) -> None:
                self._v = value

            def mappings(self) -> _Mappings:
                return _Mappings(self._v)

            def scalar_one_or_none(self) -> int:
                # Legacy single-tile callers fall back to mrr.
                return self._v["mrr_cents"]

        return _Result(row)

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _wipe_dashboard_cache() -> None:
    _clear_dashboard_cache()
    yield
    _clear_dashboard_cache()


def _build_app(session: Any) -> FastAPI:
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
        s.admin.ultra_admins = ["admin@example.com"]
        return s

    async def _db_override() -> AsyncIterator[Any]:
        yield session

    app.dependency_overrides[get_settings] = _settings_override
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[require_admin] = lambda: user
    return app


def test_dashboard_mrr_query_returns_correct_cents() -> None:
    """Fixture LS rows aggregating to $99.00 surface as 9900 cents."""
    fixture = {
        "mrr_cents": 9900,
        "paying_users": 12,
        "cancellations": 1,
        "wallet_float_cents": 25000,
        "or_cost_actual": 1500,
        "or_cost_charged": 7500,
    }
    session = _DashSession(fixture)
    app = _build_app(session)
    with TestClient(app) as client:
        r = client.get("/admin/dashboard?window_days=30")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mrr_cents"] == 9900
    assert body["paying_users"] == 12
    assert body["wallet_float_cents"] == 25000
    assert body["or_cost_cents_actual"] == 1500
    assert body["or_cost_cents_charged"] == 7500
    # Margin is charged − actual.
    assert body["implied_margin_cents"] == 6000
    # Churn = cancellations / paying_users.
    assert body["churn_rate_30d"] == round(1 / 12, 4)
    assert body["window_days"] == 30


def test_dashboard_handles_zero_paying_users_without_div_zero() -> None:
    """No paying users → churn rate 0.0, no exception."""
    fixture = {
        "mrr_cents": 0,
        "paying_users": 0,
        "cancellations": 0,
        "wallet_float_cents": 0,
        "or_cost_actual": 0,
        "or_cost_charged": 0,
    }
    session = _DashSession(fixture)
    app = _build_app(session)
    with TestClient(app) as client:
        r = client.get("/admin/dashboard")
    assert r.status_code == 200
    assert r.json()["churn_rate_30d"] == 0.0


def test_dashboard_cache_hits_within_same_minute_bucket() -> None:
    """MT-626 — two calls inside one TTL bucket must hit the cache.

    The cache key floors ``since`` to a 60s boundary so the operator's
    30s UI polling cadence amortises to one query per minute (instead
    of one query per refresh, which made the TTLCache useless).
    """
    fixture = {
        "mrr_cents": 4242,
        "paying_users": 9,
        "cancellations": 0,
        "wallet_float_cents": 0,
        "or_cost_actual": 0,
        "or_cost_charged": 0,
    }

    class _CountingSession(_DashSession):
        """MT-628: count only the dashboard CTE query, not audit inserts."""

        def __init__(self, fixture: dict[str, int]) -> None:
            super().__init__(fixture)
            self.execute_calls = 0

        async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> Any:
            sql = str(stmt)
            if "INSERT INTO admin_audit" not in sql:
                self.execute_calls += 1
            return await super().execute(stmt, *_a, **_kw)

    session = _CountingSession(fixture)
    app = _build_app(session)
    with TestClient(app) as client:
        first = client.get("/admin/dashboard?window_days=30")
        second = client.get("/admin/dashboard?window_days=30")
    assert first.status_code == 200
    assert second.status_code == 200
    # Two HTTP calls but only one DB hit thanks to the bucketed key.
    assert session.execute_calls == 1, (
        f"expected 1 DB call (cache hit), got {session.execute_calls}"
    )
    assert first.json() == second.json()


def test_dashboard_mrr_query_uses_invoice_snapshots_not_phantom_cost_cents() -> None:
    """MT-620 regression — MRR must source from ``invoice_snapshots``.

    The previous CTE referenced ``subscription_snapshots.cost_cents``,
    a phantom column. Live Postgres raised
    ``UndefinedColumnError: column "cost_cents" does not exist`` on
    every dashboard refresh. This test pins the SQL contract so the
    drift cannot recur silently.
    """
    fixture = {
        "mrr_cents": 12345,
        "paying_users": 5,
        "cancellations": 0,
        "wallet_float_cents": 0,
        "or_cost_actual": 0,
        "or_cost_charged": 0,
    }
    session = _DashSession(fixture)
    app = _build_app(session)
    with TestClient(app) as client:
        r = client.get("/admin/dashboard?window_days=30")
    assert r.status_code == 200, r.text
    assert r.json()["mrr_cents"] == 12345

    sql = session.last_sql
    # MRR aggregates over the invoice snapshots money column.
    assert "invoice_snapshots" in sql
    assert "amount_paid_cents" in sql
    assert "'paid'" in sql
    assert "'succeeded'" in sql
    # The phantom column must not reappear anywhere in the query.
    assert "cost_cents " not in sql  # trailing space catches the alias use
    assert "SUM(cost_cents)" not in sql
    # Cancellations still come from the (real) status column.
    assert "subscription_snapshots" in sql
    assert "'cancelled'" in sql
    assert "'expired'" in sql


def test_dashboard_get_writes_view_dashboard_audit_row() -> None:
    """MT-628 — every dashboard read writes a ``view_dashboard`` audit row.

    The dashboard tile values are the same class of privacy-sensitive
    aggregate ``users_list`` audits (MRR, paying users, wallet float,
    OR cost). Polling at 30s without a paper trail let an offboarded
    admin scrape revenue snapshots silently. The audit row carries the
    operator's email + the requested ``window_days`` so a post-mortem
    can correlate against the SQL.
    """
    fixture = {
        "mrr_cents": 100,
        "paying_users": 1,
        "cancellations": 0,
        "wallet_float_cents": 0,
        "or_cost_actual": 0,
        "or_cost_charged": 0,
    }
    session = _DashSession(fixture)
    app = _build_app(session)
    with TestClient(app) as client:
        r = client.get("/admin/dashboard?window_days=7")
    assert r.status_code == 200, r.text
    audits = [a for a in session.audit_rows if a["action"] == "view_dashboard"]
    assert len(audits) == 1, (
        f"MT-628 regression: dashboard read skipped audit. rows={session.audit_rows}"
    )
    payload = audits[0]["payload"] or "{}"
    assert "window_days" in payload
    assert "7" in payload
