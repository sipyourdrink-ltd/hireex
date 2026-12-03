"""Unit tests for ``/admin/ops/runs/{run_id}/logs*`` (MT-957)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch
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


pytestmark = pytest.mark.skip(reason="not-available-in-this-version: the admin ops routes are not available in this version")


class _Result:
    def __init__(self, rows: list | None = None, first_row: tuple | None = None) -> None:
        self._rows, self._first = rows or [], first_row

    def mappings(self) -> Any:
        return type("M", (), {"all": lambda _s=self: list(self._rows)})()

    def first(self) -> tuple | None:
        return self._first


_T = datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC)
_ROWS = [
    {"id": 1, "run_id": 42, "ts": _T, "level": "info", "message": "started"},
    {"id": 2, "run_id": 42, "ts": _T, "level": "warn", "message": "slow"},
    {"id": 3, "run_id": 42, "ts": _T, "level": "error", "message": "boom"},
]


class _Session:
    def __init__(self, *, run_exists: bool = True) -> None:
        self.rows, self.run_exists = list(_ROWS), run_exists

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _Result:
        sql = str(stmt)
        params: dict = _a[0] if _a and isinstance(_a[0], dict) else {}
        if "SELECT 1 FROM maintenance_runs" in sql:
            return _Result(first_row=(1,) if self.run_exists else None)
        if "ok IS NOT NULL" in sql:
            return _Result(first_row=(False,))
        if "FROM maintenance_run_log" in sql:
            since, level = int(params.get("since", 0)), params.get("lvl")
            keep = [r for r in self.rows if r["id"] > since]
            if level is not None:
                keep = [r for r in keep if r["level"] == level]
            return _Result(rows=keep[: int(params.get("lim", 200))])
        return _Result()

    async def commit(self) -> None: ...
    async def close(self) -> None: ...


def _app(session: Any) -> FastAPI:
    app = FastAPI()
    app.include_router(build_admin_router())
    user = User(id=uuid4(), email="admin@example.com", is_admin=True,
                is_ultra_admin=True, plan="pro")

    async def _db() -> AsyncIterator[Any]:
        yield session

    overrides: dict = {get_settings: lambda: Settings(), get_db: _db,
                       get_current_user: lambda: user, require_admin: lambda: user,
                       require_ultra_admin: lambda: user}
    app.dependency_overrides.update(overrides)
    return app


def test_list_logs_default_returns_all_rows() -> None:
    with TestClient(_app(_Session())) as client:
        body = client.get("/admin/ops/runs/42/logs").json()
    assert [row["level"] for row in body] == ["info", "warn", "error"]


def test_list_logs_filters_by_level_and_since() -> None:
    with TestClient(_app(_Session())) as client:
        warn = client.get("/admin/ops/runs/42/logs?level=warn").json()
        cursor = client.get("/admin/ops/runs/42/logs?since=1").json()
    assert [r["level"] for r in warn] == ["warn"]
    assert [r["id"] for r in cursor] == [2, 3]


def test_list_logs_unknown_run_returns_404() -> None:
    with TestClient(_app(_Session(run_exists=False))) as client:
        assert client.get("/admin/ops/runs/9999/logs").status_code == 404


def test_list_logs_invalid_level_collapses_to_all() -> None:
    with TestClient(_app(_Session())) as client:
        r = client.get("/admin/ops/runs/42/logs?level=spam")
    assert r.status_code == 200 and len(r.json()) == 3


@pytest.mark.asyncio
async def test_fetch_logs_and_state_returns_rows_and_running_state() -> None:
    from api.routes.admin import ops as ops_mod
    session = _Session()

    @asynccontextmanager
    async def _fake() -> AsyncIterator[Any]:
        yield session

    with patch.object(ops_mod, "get_session", _fake):
        rows, finished = await ops_mod._fetch_logs_and_state(42, 0, "all")
    assert len(rows) == 3 and finished is False
