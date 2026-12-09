"""Unit tests for ``/procs`` and ``/profile``.

The real ``ProcManager`` is swapped out for a fake that records calls so no
subprocess is ever spawned during tests. The SSE stream test verifies that
``/procs/{name}/logs/stream`` emits at least one ``data:`` frame.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from api.main import app
from api.routes import profile as profile_route
from api.routes.procs import stream_logs
from core import proc_manager
from core.proc_manager import LogLine, ProcName, ProcStatus


@dataclass
class FakeManager:
    calls: list[tuple[str, str, Any]] = field(default_factory=list)
    envs: list[dict[str, str] | None] = field(default_factory=list)
    running: dict[str, bool] = field(default_factory=dict)
    buf: dict[str, list[LogLine]] = field(default_factory=dict)
    subs: dict[str, list[asyncio.Queue[LogLine]]] = field(default_factory=dict)

    def _status(self, name: ProcName) -> ProcStatus:
        state = "running" if self.running.get(name) else "idle"
        return ProcStatus(
            name=name,
            state=state,
            pid=4242 if state == "running" else None,
            started_at=1.0 if state == "running" else None,
            exit_code=None,
            args=["--source", "greenhouse"] if state == "running" else [],
        )

    def default_args(self, _name: ProcName) -> list[str]:
        return ["--source", "greenhouse", "--limit", "30"]

    def status(self, name: ProcName) -> ProcStatus:
        return self._status(name)

    def status_all(self) -> list[ProcStatus]:
        # ``verify`` joined ALLOWED_NAMES after the initial test scaffold was
        # written (see core/proc_manager.py:ALLOWED_NAMES). Keep this fake in
        # sync with the production allow-list so ``/procs`` returns the full
        # trio the API contract promises. Pre-existing divergence surfaced by
        # T-505 because ``-x`` now stops the suite at this test.
        return [self._status("ingest"), self._status("score"), self._status("verify")]

    def start(
        self,
        name: ProcName,
        args: list[str] | None = None,
        *,
        env: dict[str, str] | None = None,
    ) -> ProcStatus:
        self.calls.append(("start", name, args))
        self.envs.append(env)
        self.running[name] = True
        return self._status(name)

    def stop(self, name: ProcName) -> ProcStatus:
        self.calls.append(("stop", name, None))
        self.running[name] = False
        return self._status(name)

    def pause(self, name: ProcName) -> ProcStatus:
        self.calls.append(("pause", name, None))
        return self._status(name)

    def resume(self, name: ProcName) -> ProcStatus:
        self.calls.append(("resume", name, None))
        return self._status(name)

    def tail(self, name: ProcName, count: int = 200) -> list[LogLine]:
        return list(self.buf.get(name, []))[-count:]

    def subscribe(self, name: ProcName) -> asyncio.Queue[LogLine]:
        q: asyncio.Queue[LogLine] = asyncio.Queue(maxsize=100)
        self.subs.setdefault(name, []).append(q)
        return q

    def unsubscribe(self, name: ProcName, q: asyncio.Queue[LogLine]) -> None:
        if name in self.subs and q in self.subs[name]:
            self.subs[name].remove(q)


@pytest.fixture
def fake_mgr() -> FakeManager:
    mgr = FakeManager()
    proc_manager.set_manager(mgr)  # type: ignore[arg-type]
    yield mgr
    proc_manager.set_manager(None)


async def test_list_procs(fake_mgr: FakeManager) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/procs")
    assert r.status_code == 200
    body = r.json()
    assert {item["name"] for item in body} == {"ingest", "score", "verify"}


async def test_get_proc_unknown_404(fake_mgr: FakeManager) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/procs/nope")
    assert r.status_code == 404


async def test_start_then_stop(fake_mgr: FakeManager) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r1 = await c.post("/procs/ingest/action", json={"action": "start"})
        assert r1.status_code == 202
        assert r1.json()["state"] == "running"
        r2 = await c.post("/procs/ingest/action", json={"action": "stop"})
        assert r2.status_code == 202
        assert r2.json()["state"] == "idle"
    assert fake_mgr.calls == [("start", "ingest", None), ("stop", "ingest", None)]


async def test_action_conflict_409(fake_mgr: FakeManager) -> None:
    def _boom(
        _name: ProcName,
        _args: list[str] | None = None,
        **_kwargs: object,
    ) -> ProcStatus:
        raise RuntimeError("ingest already running (pid=1)")

    fake_mgr.start = _boom  # type: ignore[assignment]
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/procs/ingest/action", json={"action": "start"})
    assert r.status_code == 409
    assert "already running" in r.json()["detail"]


async def test_logs_tail(fake_mgr: FakeManager) -> None:
    fake_mgr.buf["ingest"] = [
        LogLine(ts=1.0, text="hello"),
        LogLine(ts=2.0, text="world"),
    ]
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/procs/ingest/logs?tail=1")
    assert r.status_code == 200
    body = r.json()
    assert body["lines"] == [{"ts": 2.0, "text": "world"}]


async def test_logs_stream_yields_buffered(fake_mgr: FakeManager) -> None:
    """Drive the SSE route's async generator directly.

    ``httpx.ASGITransport`` can buffer SSE chunks because the generator never
    returns, which stalls tests. Calling the route coroutine directly lets us
    step through the first few frames deterministically.
    """
    fake_mgr.buf["ingest"] = [LogLine(ts=1.0, text="boot")]

    # MT-601: stream_logs now takes an admin dep (``_AdminDep``). The
    # direct-call path bypasses FastAPI's resolver, so pass a stub
    # ``User`` for the positional admin arg.
    from uuid import uuid4 as _uuid4

    from core.db.models import User as _User

    _admin = _User(
        id=_uuid4(),
        email="t@e",
        is_admin=True,
        plan="free",
    )
    resp = await stream_logs("ingest", _admin)
    assert resp.status_code == 200
    assert resp.media_type == "text/event-stream"
    gen = resp.body_iterator
    frame = await asyncio.wait_for(gen.__anext__(), timeout=2.0)  # type: ignore[union-attr]
    with contextlib.suppress(BaseException):
        await gen.aclose()  # type: ignore[union-attr]
    assert b"boot" in frame


async def test_procs_reads_block_non_admin(fake_mgr: FakeManager) -> None:
    """MT-601: every ``/procs/*`` read endpoint 403s for non-admin callers.

    Engine-room ring buffers carry scrape URLs, OpenRouter tier-failure
    reasons, raw JD bodies and any third-party 401 echo that includes
    a transient API key — none of this can leave the admin surface.
    """
    from uuid import uuid4 as _uuid4

    from api.deps.auth import get_current_user
    from core.db.models import User as _User

    def _free_user() -> _User:
        return _User(
            id=_uuid4(),
            email="free@x",
            is_admin=False,
            plan="free",
        )

    app.dependency_overrides[get_current_user] = _free_user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            for path in (
                "/procs",
                "/procs/ingest",
                "/procs/ingest/logs",
                "/procs/score/metrics",
            ):
                r = await c.get(path)
                assert r.status_code == 403, (
                    f"{path} must 403 for non-admin (got {r.status_code})"
                )
    finally:
        # Restore the conftest stub for downstream tests.
        from tests.conftest import _stub_user as _restore

        app.dependency_overrides[get_current_user] = _restore


async def test_profile_get_and_post(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-602: POST /profile writes to the caller's per-user slot."""
    target = tmp_path / "candidate_profile.toml"
    target.write_text('[candidateProfile]\nname = "test"\n')
    # Pin the per-user resolver so the route writes into ``target`` and
    # the GET fall-through reads from it.
    monkeypatch.setattr(
        profile_route,
        "_user_profile_path",
        lambda _uid: target,
    )
    monkeypatch.setattr(
        profile_route,
        "_LEGACY_GLOBAL_PROFILE_PATH",
        target,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/profile")
        assert r.status_code == 200
        assert "candidateProfile" in r.text
        new_body = '[candidateProfile]\nname = "rewritten"\n'
        r2 = await c.post("/profile", json={"content": new_body})
        assert r2.status_code == 200
    assert target.read_text() == new_body


async def test_profile_rejects_invalid_toml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "candidate_profile.toml"
    target.write_text("[x]\na = 1\n")
    monkeypatch.setattr(
        profile_route,
        "_user_profile_path",
        lambda _uid: target,
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/profile", json={"content": "[unterminated"})
    assert r.status_code == 400
    assert "invalid TOML" in r.json()["detail"]
    # unchanged
    assert target.read_text() == "[x]\na = 1\n"


async def test_profile_post_lands_in_per_user_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-602 regression: writes never touch the legacy global path.

    Previously every signed-in caller's POST landed at the repo-root
    ``config/candidate_profile.toml``, stomping every other tenant's
    profile. The fix routes writes through ``_user_profile_path``;
    this test pins the legacy global path to a witness file and
    asserts the POST never modified it.
    """
    legacy_witness = tmp_path / "legacy_global.toml"
    legacy_witness.write_text("[legacy]\nuntouched = true\n")
    user_target = tmp_path / "user_slot.toml"
    monkeypatch.setattr(
        profile_route,
        "_LEGACY_GLOBAL_PROFILE_PATH",
        legacy_witness,
    )
    monkeypatch.setattr(
        profile_route,
        "_user_profile_path",
        lambda _uid: user_target,
    )
    new_body = '[candidateProfile]\nname = "per-user"\n'

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as c:
        r = await c.post("/profile", json={"content": new_body})
    assert r.status_code == 200
    assert user_target.read_text() == new_body
    # The legacy global file must remain bit-identical.
    assert legacy_witness.read_text() == "[legacy]\nuntouched = true\n"
