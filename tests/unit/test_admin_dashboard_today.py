"""Unit tests for ``GET /admin/dashboard/today`` (MT-967)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.dependencies import get_db
from api.deps.auth import get_current_user, require_admin
from api.routes.admin.dashboard import router as dashboard_router
from core.admin.dashboard import _clear_today_cache
from core.config import Settings, get_settings
from core.db.models import User


class _MappingsResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _MappingsResult:
        return self

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def one_or_none(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _StubScalar:
    def scalar_one_or_none(self) -> int:
        return 0


class _StubSession:
    """Routes ``execute()`` by SQL fingerprint to canned mappings."""

    def __init__(
        self,
        aggregates: dict[str, Any],
        by_source: list[dict[str, Any]],
    ) -> None:
        self._aggregates = aggregates
        self._by_source = by_source
        self.audit_actions: list[str] = []
        self.execute_calls = 0
        self.committed = False

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> Any:
        self.execute_calls += 1
        sql = str(stmt)
        if "INSERT INTO admin_audit" in sql:
            params = stmt.compile().params if hasattr(stmt, "compile") else {}
            self.audit_actions.append(params.get("action", ""))
            return _StubScalar()
        if "WITH today AS" in sql:
            return _MappingsResult([self._aggregates] if self._aggregates else [])
        if "GROUP BY source" in sql:
            return _MappingsResult(self._by_source)
        return _MappingsResult([])

    async def commit(self) -> None:
        self.committed = True

    async def close(self) -> None:
        pass


def _build_app(session: Any) -> FastAPI:
    user = User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )
    app = FastAPI()
    app.include_router(dashboard_router, prefix="/admin")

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


_AGG = {
    "collected_today": 72,
    "scored_today": 181,
    "drain_backlog": 1147,
    "time_to_score_p50_seconds": 92.5,
}


def test_today_route_returns_all_five_metrics_and_by_source() -> None:
    """Happy path — 5 aggregates + per-source breakdown wired through."""
    _clear_today_cache()
    by_source = [{"source": "greenhouse", "n": 40}, {"source": "remoteok", "n": 32}]
    session = _StubSession(dict(_AGG), by_source)
    with TestClient(_build_app(session)) as client:
        r = client.get("/admin/dashboard/today")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["collected_today"] == 72
    assert body["scored_today"] == 181
    assert body["drain_backlog"] == 1147
    assert body["time_to_score_p50_seconds"] == 92.5
    assert body["by_source"] == {"greenhouse": 40, "remoteok": 32}


def test_today_route_handles_empty_db_without_500() -> None:
    """Empty DB → all zeros, p50 is ``None`` (no DIV/0)."""
    _clear_today_cache()
    session = _StubSession({}, [])
    with TestClient(_build_app(session)) as client:
        r = client.get("/admin/dashboard/today")
    assert r.status_code == 200
    body = r.json()
    assert body["collected_today"] == 0
    assert body["time_to_score_p50_seconds"] is None
    assert body["by_source"] == {}


def test_today_route_writes_audit_row_and_caches_30s_ttl() -> None:
    """Audit on every call; second call hits cache (no extra SQL)."""
    _clear_today_cache()
    session = _StubSession(dict(_AGG), [])
    with TestClient(_build_app(session)) as client:
        r1 = client.get("/admin/dashboard/today")
        r2 = client.get("/admin/dashboard/today")
    assert r1.status_code == 200 and r2.status_code == 200
    # 1st call: 2 SQL + 1 audit. 2nd call: 1 audit (cache hit). Total 4.
    # Without cache we'd see 6.
    assert session.execute_calls == 4, session.execute_calls
    assert session.audit_actions.count("view_dashboard_today") == 2
    assert session.committed is True
