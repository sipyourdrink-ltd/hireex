"""Integration tests for /procs/* routes (MT-42, MT-601).

Verifies:
- Non-admin POST /procs/{name}/action returns 403 (admin-only gate).
- Admin POST /procs/{name}/action is forwarded to the proc manager.
- MT-601: GET /procs and GET /procs/{name} are now admin-only too.
  The legacy "read is public" contract leaked engine-room ring
  buffers (scrape URLs, OpenRouter tier-failure echoes, raw JD
  bodies, transient API keys via 401 echoes) to every signed-in
  free-tier caller.

The ``require_admin`` dep resolves from ``get_current_user`` (the
conftest default is admin=True); tests that need a non-admin user
install a local override on the shared ``app``.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx
import pytest

from api.deps.auth import get_current_user
from api.main import app
from core.db.models import User

# --------------------------------------------------------------------------- #
# User stubs.
# --------------------------------------------------------------------------- #


def _non_admin_user() -> User:
    return User(id=uuid4(), email="regular@example.com", is_admin=False, plan="pro")


def _admin_user() -> User:
    return User(id=uuid4(), email="admin@example.com", is_admin=True, plan="free")


# --------------------------------------------------------------------------- #
# Proc manager stub (avoids spawning real subprocesses).
# --------------------------------------------------------------------------- #


class _FakeProcStatus:
    def __init__(self) -> None:
        self.name = "score"
        self.state = "idle"
        self.pid: int | None = None
        self.started_at: float | None = None
        self.exit_code: int | None = None
        self.args: list[str] = []

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "state": self.state,
            "pid": self.pid,
            "started_at": self.started_at,
            "exit_code": self.exit_code,
            "args": self.args,
        }


class _FakeManager:
    def status_all(self) -> list[_FakeProcStatus]:
        return [_FakeProcStatus()]

    def status(self, _name: str) -> _FakeProcStatus:
        return _FakeProcStatus()

    def start(self, _name: str, _args: Any, **_kwargs: Any) -> _FakeProcStatus:
        s = _FakeProcStatus()
        s.state = "running"
        s.pid = 99999
        return s

    def stop(self, _name: str) -> _FakeProcStatus:
        return _FakeProcStatus()

    def pause(self, _name: str) -> _FakeProcStatus:
        s = _FakeProcStatus()
        s.state = "paused"
        return s

    def resume(self, _name: str) -> _FakeProcStatus:
        s = _FakeProcStatus()
        s.state = "running"
        return s


# --------------------------------------------------------------------------- #
# Tests.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_proc_action_forbidden_for_non_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-admin user gets 403 on POST /procs/score/action."""
    from api.routes import procs as procs_route

    app.dependency_overrides[get_current_user] = _non_admin_user
    monkeypatch.setattr(procs_route, "get_manager", _FakeManager)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.post(
                "/procs/score/action",
                json={"action": "start"},
            )
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_proc_action_allowed_for_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Admin user can POST /procs/score/action (start)."""
    from api.routes import procs as procs_route

    app.dependency_overrides[get_current_user] = _admin_user
    monkeypatch.setattr(procs_route, "get_manager", _FakeManager)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.post(
                "/procs/score/action",
                json={"action": "start"},
            )
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert r.status_code == 202, r.text
    body = r.json()
    assert body["state"] == "running"


@pytest.mark.asyncio
async def test_proc_list_blocks_non_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-601: GET /procs is admin-only.

    The legacy "read is public" contract leaked engine-room status
    payloads (pid / args / state) to every signed-in user.
    """
    from api.routes import procs as procs_route

    app.dependency_overrides[get_current_user] = _non_admin_user
    monkeypatch.setattr(procs_route, "get_manager", _FakeManager)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/procs")
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_proc_get_single_blocks_non_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-601: GET /procs/{name} is admin-only."""
    from api.routes import procs as procs_route

    app.dependency_overrides[get_current_user] = _non_admin_user
    monkeypatch.setattr(procs_route, "get_manager", _FakeManager)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/procs/score")
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert r.status_code == 403, r.text


@pytest.mark.asyncio
async def test_proc_action_unknown_name_returns_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unknown proc name returns 404 before the admin gate fires."""
    from api.routes import procs as procs_route

    app.dependency_overrides[get_current_user] = _admin_user
    monkeypatch.setattr(procs_route, "get_manager", _FakeManager)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.post(
                "/procs/nonexistent/action",
                json={"action": "start"},
            )
    finally:
        app.dependency_overrides.pop(get_current_user, None)

    assert r.status_code == 404, r.text
