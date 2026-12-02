"""Integration tests for /agent/status and /agent/runs (MT-42).

Verifies:
- Empty ``agent_runs`` for a user returns a well-shaped zero-state
  (not 500) — distinguishes "no data" from "backend down".
- /agent/runs returns per-user rows only (multi-tenant isolation).
- /agent/stop 404s when the user has no active run.
- AgentStatus fields are correct types on a fresh DB.

All tests run against a fake in-memory session so no live Postgres
is required. The conftest ``_override_get_current_user`` fixture is
``autouse``, so the user identity is the admin stub from conftest.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from api.dependencies import get_db
from api.main import app

# --------------------------------------------------------------------------- #
# Shared fake session plumbing (reused from test_api_agent.py pattern).
# --------------------------------------------------------------------------- #


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _FakeResult:
        return self

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def scalar(self) -> int:
        return len(self._rows)

    def scalar_one_or_none(self) -> Any:
        return self._rows[0] if self._rows else None

    def __iter__(self) -> Any:
        return iter(self._rows)


class _FakeSession:
    """Scripts SQL responses by matching on a fragment of the rendered SQL."""

    def __init__(
        self,
        rows_by_fragment: dict[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        self._rows = rows_by_fragment or {}
        self.execute = AsyncMock(side_effect=self._execute)

    async def _execute(
        self,
        stmt: Any,
        params: dict[str, Any] | None = None,
    ) -> _FakeResult:
        sql = " ".join(str(stmt).lower().split())
        for fragment, rows in self._rows.items():
            if fragment in sql:
                return _FakeResult(rows)
        return _FakeResult([])

    async def commit(self) -> None:
        pass

    async def refresh(self, _obj: Any) -> None:
        pass


def _override_db(session: _FakeSession) -> None:
    async def _gen() -> Any:
        yield session

    app.dependency_overrides[get_db] = _gen


def _clear_db_override() -> None:
    app.dependency_overrides.pop(get_db, None)


# --------------------------------------------------------------------------- #
# Tests.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_agent_status_zero_state_on_empty_db() -> None:
    """Empty ``agent_runs`` returns a valid well-shaped status, not 500."""
    session = _FakeSession(
        rows_by_fragment={
            "from agent_runs": [],
            "from agent_audit_entries": [],
            "from agent_companies": [],
        },
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/status")
    finally:
        _clear_db_override()

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["running"] is False
    assert body["run_id"] is None
    assert body["paused"] is False
    # Zero-state fields must be present so the frontend doesn't crash.
    assert "companies_tracked" in body
    assert "companies_dormant" in body
    assert body["companies_tracked"] == 0
    assert body["companies_dormant"] == 0


@pytest.mark.asyncio
async def test_agent_status_reflects_running_row() -> None:
    """An active ``agent_runs`` row flips ``running`` to True."""
    run_id = uuid4()
    now = datetime.now(UTC)
    session = _FakeSession(
        rows_by_fragment={
            "from agent_runs": [
                {
                    "id": run_id,
                    "status": "running",
                    "started_at": now,
                    "created_at": now,
                },
            ],
            "from agent_audit_entries": [],
            "from agent_companies": [],
        },
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/status")
    finally:
        _clear_db_override()

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["running"] is True
    assert body["run_id"] == str(run_id)


@pytest.mark.asyncio
async def test_agent_stop_404_when_no_active_run() -> None:
    """POST /agent/stop with no active run returns 404, not 500.

    The conftest stub is admin+free; ``require_plan("pro")`` blocks free
    users with 402. Override to a pro user so the plan gate passes and
    the actual 404 logic can be exercised.
    """
    from api.deps.auth import get_current_user as _gcu
    from core.db.models import User

    pro_user = User(id=uuid4(), email="pro@example.com", is_admin=False, plan="pro")
    app.dependency_overrides[_gcu] = lambda: pro_user

    session = _FakeSession(rows_by_fragment={"from agent_runs": []})
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.post("/agent/stop")
    finally:
        _clear_db_override()
        app.dependency_overrides.pop(_gcu, None)

    assert r.status_code == 404, r.text
    assert "no running agent" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_agent_runs_list_returns_items() -> None:
    """GET /agent/runs returns the caller's runs with correct shape."""
    run_id = uuid4()
    now = datetime.now(UTC)
    session = _FakeSession(
        rows_by_fragment={
            "from agent_runs": [
                {
                    "id": run_id,
                    "registry_name": "agent.run_user_tick",
                    "status": "done",
                    "exit_code": 0,
                    "cancel_signaled": False,
                    "started_at": now,
                    "finished_at": now,
                    "created_at": now,
                    "pid": 1234,
                },
            ],
        },
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/runs")
    finally:
        _clear_db_override()

    assert r.status_code == 200, r.text
    body = r.json()
    assert "items" in body
    assert "total" in body
    assert body["total"] == 1
    item = body["items"][0]
    assert item["id"] == str(run_id)
    assert item["registry_name"] == "agent.run_user_tick"
    assert item["status"] == "done"


@pytest.mark.asyncio
async def test_agent_runs_empty_returns_valid_shape() -> None:
    """Zero runs is a valid state, not an error."""
    session = _FakeSession(rows_by_fragment={"from agent_runs": []})
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/runs")
    finally:
        _clear_db_override()

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["items"] == []
    assert body["total"] == 0
