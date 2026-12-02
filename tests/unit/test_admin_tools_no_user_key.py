"""Admin tools never start model work on a user's own key (review n2).

A user's key is spent only by that user's own actions. Admin routes mark
their request as an admin tool for the acting admin's own account; the
backend refuses any other user's key (or no user), admin-started procs
and the CLI carry the same marker into their process, and the admin
pipeline no longer scores for anyone.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
import contextvars
from types import SimpleNamespace
from typing import Annotated, Any
from uuid import uuid4

from fastapi import Depends
import httpx
import pytest

from api import supervisor
from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from core import proc_manager
from core.db.models import User
from core.llm import impersonation, local
from core.llm.backends import openrouter as ormod
from core.llm.errors import LLMBlockedForAdminToolError
from core.proc_manager import ProcName, ProcStatus

_KIND = "llm_blocked_for_admin_tool"
_ADMIN = User(id=uuid4(), email="admin@example.com", is_admin=True, plan="pro")
_OTHER = "00000000-0000-4000-8000-0000000000b2"


def _settings() -> Any:
    return SimpleNamespace(
        openrouter=SimpleNamespace(
            api_key="",
            base_url="https://llm.invalid/api/v1",
            model_default="model/default",
            model_fallback="model/fallback",
        ),
        agent=SimpleNamespace(llm=SimpleNamespace(fallback_chain=())),
    )


def _as_admin_tool(fn: Any) -> Any:
    """Run ``fn`` in a copied context marked as an admin tool for _ADMIN."""

    def _run() -> Any:
        impersonation.set_admin_tool_actor([_ADMIN.id, _ADMIN.email])
        return fn()

    return contextvars.copy_context().run(_run)


@pytest.fixture
def lookups(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    seen: list[Any] = []

    def _load(*args: Any, **_kwargs: Any) -> dict[str, Any]:
        seen.append(args)
        return {"openrouter_api_key": "sk-or-user-own"}

    monkeypatch.setattr(ormod, "load_user_settings", _load)
    return seen


# --------------------------------------------------------------------------- #
# Backend layer.
# --------------------------------------------------------------------------- #


def test_backend_refuses_another_users_key_in_an_admin_tool(lookups: list[Any]) -> None:
    with pytest.raises(LLMBlockedForAdminToolError) as info:
        _as_admin_tool(lambda: ormod.OpenRouterBackend(_settings(), user_id=_OTHER))
    assert info.value.kind == _KIND
    assert "Admin actions cannot use a user's model key" in str(info.value)
    with pytest.raises(LLMBlockedForAdminToolError):
        _as_admin_tool(lambda: ormod.OpenRouterBackend(_settings(), user_id=None))
    # Refused before any key was read.
    assert lookups == []


def test_backend_allows_the_admins_own_key(lookups: list[Any]) -> None:
    for own in (_ADMIN.id, _ADMIN.email.upper()):
        _as_admin_tool(
            lambda own=own: ormod.OpenRouterBackend(_settings(), user_id=own)
        )
    assert len(lookups) == 2


def test_a_users_own_action_is_unaffected(lookups: list[Any]) -> None:
    assert impersonation.admin_tool_actor() is None
    ormod.OpenRouterBackend(_settings(), user_id=_OTHER)
    assert lookups == [(_OTHER,)]


@pytest.mark.asyncio
async def test_backend_built_outside_refuses_each_call_inside(
    lookups: list[Any],
) -> None:
    backend = ormod.OpenRouterBackend(_settings(), user_id=_OTHER)

    async def _call() -> str:
        impersonation.set_admin_tool_actor([_ADMIN.id])
        return await backend._resolve_bearer()

    with pytest.raises(LLMBlockedForAdminToolError):
        await asyncio.create_task(_call(), context=contextvars.copy_context())
    await backend.aclose()


@pytest.mark.asyncio
async def test_local_model_check_refused_in_an_admin_tool() -> None:
    seen: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"choices": [{}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))

    async def _check() -> tuple[bool, str]:
        impersonation.set_admin_tool_actor([_ADMIN.id])
        return await local.check_local_model(
            "http://localhost:11434", "m", client=client
        )

    with pytest.raises(LLMBlockedForAdminToolError):
        await asyncio.create_task(_check(), context=contextvars.copy_context())
    assert seen == []
    await client.aclose()


def test_child_process_marker_round_trips(monkeypatch: pytest.MonkeyPatch) -> None:
    env = impersonation.admin_tool_env([_ADMIN.id, "Admin@Example.com"])
    assert set(env) == {impersonation.ADMIN_TOOL_ENV}
    monkeypatch.setenv(impersonation.ADMIN_TOOL_ENV, env[impersonation.ADMIN_TOOL_ENV])
    allowed = impersonation._admin_tool_from_env()
    assert allowed == {str(_ADMIN.id), "admin@example.com"}
    assert impersonation.admin_tool_may_use("ADMIN@example.com", allowed)
    assert not impersonation.admin_tool_may_use(_OTHER, allowed)
    assert not impersonation.admin_tool_may_use(None, allowed)


# --------------------------------------------------------------------------- #
# Admin routes: any route behind require_admin / require_ultra_admin.
# --------------------------------------------------------------------------- #


@pytest.fixture
def probe_app(lookups: list[Any]) -> Any:
    """The real app plus two admin-only probe routes that build a backend."""
    from api.main import create_app
    from core.config import get_settings

    app = create_app()

    @app.post("/__probe/admin-model/{uid}")
    async def _admin_model(
        uid: str, _: Annotated[User, Depends(require_admin)]
    ) -> dict[str, str]:
        ormod.OpenRouterBackend(_settings(), user_id=uid)
        return {"ok": "built"}

    @app.post("/__probe/ultra-model/{uid}")
    async def _ultra_model(
        uid: str, _: Annotated[User, Depends(require_ultra_admin)]
    ) -> dict[str, str]:
        ormod.OpenRouterBackend(_settings(), user_id=uid)
        return {"ok": "built"}

    async def _admin() -> User:
        return _ADMIN

    async def _none() -> AsyncIterator[None]:
        yield None

    real = get_settings()
    app.dependency_overrides[get_current_user] = _admin
    app.dependency_overrides[get_db] = _none
    app.dependency_overrides[get_settings] = lambda: real.model_copy(
        update={"admin": real.admin.model_copy(update={"ultra_admins": [_ADMIN.email]})}
    )
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["admin-model", "ultra-model"])
async def test_admin_route_cannot_start_model_work_for_a_user(
    probe_app: Any, lookups: list[Any], route: str
) -> None:
    transport = httpx.ASGITransport(app=probe_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        refused = await c.post(f"/__probe/{route}/{_OTHER}")
        own = await c.post(f"/__probe/{route}/{_ADMIN.id}")
    assert refused.status_code == 403, refused.text
    assert refused.json()["detail"]["kind"] == _KIND
    assert own.status_code == 200, own.text
    # Only the admin's own backend read a key.
    assert lookups == [(str(_ADMIN.id),)]


# --------------------------------------------------------------------------- #
# Admin proc start (``POST /procs/{name}/action``).
# --------------------------------------------------------------------------- #


class _FakeManager:
    def __init__(self) -> None:
        self.starts: list[tuple[str, list[str] | None, dict[str, str] | None]] = []

    def start(
        self,
        name: ProcName,
        args: list[str] | None = None,
        *,
        env: dict[str, str] | None = None,
    ) -> ProcStatus:
        self.starts.append((name, args, env))
        return ProcStatus(
            name=name,
            state="running",
            pid=1,
            started_at=1.0,
            exit_code=None,
            args=list(args or []),
        )


@pytest.fixture
def procs(monkeypatch: pytest.MonkeyPatch) -> Iterator[_FakeManager]:
    mgr = _FakeManager()
    proc_manager.set_manager(mgr)  # type: ignore[arg-type]
    monkeypatch.setenv("HIREEX_AUTH__DEFAULT_USER", _ADMIN.email)
    from api.main import app

    async def _admin() -> User:
        return _ADMIN

    app.dependency_overrides[get_current_user] = _admin
    yield mgr
    proc_manager.set_manager(None)


async def _start(name: str, args: list[str] | None) -> httpx.Response:
    from api.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        return await c.post(
            f"/procs/{name}/action", json={"action": "start", "args": args}
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("score", ["--user-id", _OTHER]),
        ("score", [f"--user-id={_OTHER}"]),
        ("ingest", ["--prefilter", "--user-id", _OTHER]),
    ],
)
async def test_admin_proc_start_for_another_user_is_refused(
    procs: _FakeManager, name: str, args: list[str]
) -> None:
    r = await _start(name, args)
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["kind"] == _KIND
    assert "Admin actions cannot use a user's model key" in r.json()["detail"]["detail"]
    assert procs.starts == []  # nothing started, so no model call


@pytest.mark.asyncio
async def test_admin_proc_start_when_default_user_is_someone_else(
    procs: _FakeManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HIREEX_AUTH__DEFAULT_USER", "operator@example.com")
    r = await _start("score", None)
    assert r.status_code == 403, r.text
    assert procs.starts == []


@pytest.mark.asyncio
async def test_admin_proc_start_for_own_account_carries_the_marker(
    procs: _FakeManager,
) -> None:
    r = await _start("score", ["--user-id", _ADMIN.email])
    assert r.status_code == 202, r.text
    ingest = await _start("ingest", ["--limit", "5"])  # no model: no target check
    assert ingest.status_code == 202, ingest.text
    for _name, _args, env in procs.starts:
        assert env is not None
        marker = env[impersonation.ADMIN_TOOL_ENV].split(",")
        assert set(marker) == {str(_ADMIN.id), _ADMIN.email}


@pytest.mark.asyncio
async def test_impersonating_admin_cannot_score_the_target(
    procs: _FakeManager,
) -> None:
    from api.main import app

    target = User(id=uuid4(), email="t@example.com", is_admin=False, plan="pro")
    target._real_user = _ADMIN  # type: ignore[attr-defined]

    async def _target() -> User:
        return target

    app.dependency_overrides[get_current_user] = _target
    r = await _start("score", ["--user-id", str(target.id)])
    assert r.status_code == 403, r.text
    assert procs.starts == []


# --------------------------------------------------------------------------- #
# Admin pipeline.
# --------------------------------------------------------------------------- #


def test_admin_pipeline_does_not_supervise_scoring() -> None:
    assert supervisor.SUPERVISOR_NAMES == ("ingest",)
    for gone in ("_score_fanout_cycle", "_run_score_for_user", "_load_score_targets"):
        assert not hasattr(supervisor, gone)


@pytest.mark.asyncio
async def test_a_score_supervisor_starts_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mgr = _FakeManager()
    monkeypatch.setattr(supervisor, "get_manager", lambda: mgr)
    monkeypatch.setattr(supervisor, "is_enabled", lambda: True)

    async def _no_run(_name: Any) -> None:
        return None

    monkeypatch.setattr(supervisor, "_open_cycle_run", _no_run)
    real_sleep = asyncio.sleep
    sleeps: list[float] = []

    async def _sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) > 3:
            raise asyncio.CancelledError
        await real_sleep(0)

    monkeypatch.setattr(supervisor.asyncio, "sleep", _sleep)

    class _Lock:
        async def __aenter__(self) -> bool:
            return True

        async def __aexit__(self, *_exc: object) -> None:
            return None

    monkeypatch.setattr(supervisor, "_leader_lock", lambda _name: _Lock())
    with pytest.raises(asyncio.CancelledError):
        await supervisor._supervise("score")
    assert mgr.starts == []
