"""Lite mode: no keys, single local user, first-run status, offline discovery.

The lite entrypoint (``deploy/lite/entrypoint.sh``) exports the settings
below. These tests load them, start the app, and run one discovery pass
over every shipped job source with their HTTP mocked. A guard fails the
test on any request to Tavily or an AI provider host, and on any socket
connection that leaves the machine.
"""

from __future__ import annotations

from collections.abc import Iterator
import ipaddress
import socket
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
import respx

from api.deps import auth as auth_deps
from core.config import _SETTINGS_CACHE, AuthSettings, Settings, get_settings
from core.db.models import User
from core.llm import local
from core.sources import all_sources
from core.sources.ats_direct import adapter as ats
from core.sources.remote_rss import adapter as remote_adapter
from flows import ingest as ingest_flow

LITE_ENV = {
    "HIREEX_AUTH__LOCAL_SINGLE_USER": "true",
    "HIREEX_AUTH__DEFAULT_USER": "owner@localhost",
    "HIREEX_AUTH__COOKIE_SECURE": "false",
    "HIREEX_LOCAL_LLM_BASE_URL": "http://host.docker.internal:11434",
}


def _forbidden_hosts() -> list[str]:
    """Hosts of Tavily, the AI providers and the local model server."""
    from core.agents.adapters import tavily
    from core.config import OpenRouterSettings
    from core.semantic import embedder

    return [
        urlsplit(tavily.TavilyWebSearch._BASE).hostname or "",
        urlsplit(OpenRouterSettings().base_url).hostname or "",
        urlsplit(embedder._OPENAI_URL).hostname or "",
        "localhost:11434",
        "host.docker.internal:11434",
    ]


@pytest.fixture
def lite_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in list(__import__("os").environ):
        if name.endswith(("_API_KEY", "_TOKEN")):
            monkeypatch.delenv(name, raising=False)
    for name, value in LITE_ENV.items():
        monkeypatch.setenv(name, value)
    _SETTINGS_CACHE.clear()
    yield
    _SETTINGS_CACHE.clear()


@pytest.fixture
def no_outbound_sockets(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Fail on any socket connection to a non-loopback address."""
    attempts: list[Any] = []
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def _check(address: Any) -> None:
        if isinstance(address, tuple) and address:
            host = address[0]
            try:
                if not ipaddress.ip_address(host).is_loopback:
                    attempts.append(address)
                    raise OSError(f"outbound connection blocked in test: {address}")
            except ValueError:
                attempts.append(address)
                raise OSError(
                    f"outbound connection blocked in test: {address}"
                ) from None

    def connect(self: socket.socket, address: Any) -> Any:
        _check(address)
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> Any:
        _check(address)
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    return attempts


def test_lite_settings_load_from_env(lite_env: None) -> None:
    cfg = AuthSettings()
    assert cfg.local_single_user is True
    assert cfg.local_user_email == "owner@localhost"
    assert cfg.default_user == "owner@localhost"
    assert local.default_local_base_url() == "http://host.docker.internal:11434"
    # No key is configured anywhere.
    s = Settings()
    assert s.openrouter.api_key == ""


class _Result:
    def __init__(self, found: User | None) -> None:
        self._found = found

    def scalar_one_or_none(self) -> User | None:
        return self._found


class _FakeSession:
    """Just enough of ``AsyncSession`` for the local-user path."""

    def __init__(self) -> None:
        self.users: dict[str, User] = {}

    async def execute(self, statement: Any) -> Any:
        return _Result(next(iter(self.users.values()), None))

    def add(self, user: User) -> None:
        user.id = user.id or uuid4()
        self.users[user.email] = user

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def refresh(self, _user: User) -> None:
        return None


@pytest.mark.asyncio
async def test_local_single_user_needs_no_token(
    lite_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    stamped: list[Any] = []

    async def _stamp(_session: Any, user_id: Any, *, is_admin: bool) -> None:
        stamped.append((user_id, is_admin))

    monkeypatch.setattr(auth_deps, "set_session_user", _stamp)
    session = _FakeSession()
    settings = get_settings()
    first = await auth_deps.get_current_user(
        request=None,  # type: ignore[arg-type]
        session=session,  # type: ignore[arg-type]
        settings=settings,
        authorization=None,
    )
    again = await auth_deps.get_current_user(
        request=None,  # type: ignore[arg-type]
        session=session,  # type: ignore[arg-type]
        settings=settings,
        authorization=None,
    )
    assert first.email == "owner@localhost"
    assert first.is_admin is True
    assert again.id == first.id
    assert len(session.users) == 1
    assert stamped == [(first.id, True), (first.id, True)]


@pytest.mark.asyncio
async def test_without_lite_a_token_is_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import HTTPException

    monkeypatch.delenv("HIREEX_AUTH__LOCAL_SINGLE_USER", raising=False)
    _SETTINGS_CACHE.clear()
    with pytest.raises(HTTPException) as excinfo:
        await auth_deps.get_current_user(
            request=None,  # type: ignore[arg-type]
            session=_FakeSession(),  # type: ignore[arg-type]
            settings=get_settings(),
            authorization=None,
        )
    assert excinfo.value.status_code == 401
    _SETTINGS_CACHE.clear()


@pytest.mark.asyncio
async def test_setup_status_and_root(
    lite_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.main import app
    from api.routes import setup

    row: dict[str, Any] = {"source_enabled": {"remoteok": True, "lever": False}}
    monkeypatch.setattr(setup, "load_user_settings", lambda user_id=None: dict(row))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        status = await client.get("/setup/status")
        root = await client.get("/")
        row.update({"backend": "ollama", "llm_local_model": "llama3.2"})
        configured = await client.get("/setup/status")
    assert status.status_code == 200
    body = status.json()
    assert body["first_run"] is True
    assert body["auth_mode"] == "local_single_user"
    assert body["llm"] == {"mode": "none", "configured": False}
    assert body["sources_enabled"] == ["remoteok"]
    assert root.status_code == 200
    assert root.json()["setup_status"] == "/setup/status"
    assert configured.json()["llm"] == {"mode": "local", "configured": True}
    assert configured.json()["first_run"] is False


@pytest.mark.asyncio
async def test_root_serves_a_bundled_web_build(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.main import create_app

    (tmp_path / "index.html").write_text("<!doctype html><title>ui</title>")
    monkeypatch.setenv("HIREEX_WEB_DIR", str(tmp_path))
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        root = await client.get("/")
        health = await client.get("/healthz")
    assert root.status_code == 200
    assert "<title>ui</title>" in root.text
    assert health.json() == {"status": "ok"}


def _board_routes(router: respx.MockRouter) -> list[respx.Route]:
    remote = router.get(remote_adapter._REMOTEOK_URL).mock(
        return_value=httpx.Response(
            200,
            json=[
                {"legal": "terms"},
                {
                    "id": "1",
                    "position": "Python Engineer",
                    "company": "Acme",
                    "url": "https://remote.example.com/remote-jobs/1",
                    "description": "<p>Build reliable data pipelines</p>",
                    "date": "2026-12-01T00:00:00Z",
                },
            ],
        )
    )
    greenhouse = router.get(path__regex=r"^/v1/boards/[^/]+/jobs$").mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 2,
                        "title": "Python Engineer",
                        "absolute_url": "https://boards.example.com/acme/jobs/2",
                        "location": {"name": "Remote"},
                        "content": "<p>Build reliable data pipelines</p>",
                        "updated_at": "2026-12-01T00:00:00Z",
                    }
                ]
            },
        )
    )
    lever = router.get(path__regex=r"^/v0/postings/[^/]+$").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": "3",
                    "text": "Python Engineer",
                    "hostedUrl": "https://jobs.example.com/acme/3",
                    "categories": {"location": "Remote"},
                    "descriptionPlain": "Build reliable data pipelines",
                    "createdAt": 1764547200000,
                }
            ],
        )
    )
    ashby = router.get(path__regex=r"^/posting-api/job-board/[^/]+$").mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "4",
                        "title": "Python Engineer",
                        "location": "Remote",
                        "descriptionHtml": "<p>Build reliable data pipelines</p>",
                        "publishedAt": "2026-12-01T00:00:00Z",
                    }
                ]
            },
        )
    )

    return [remote, greenhouse, lever, ashby]


@pytest.mark.asyncio
async def test_lite_starts_and_discovers_without_keys_or_ai_calls(
    lite_env: None,
    no_outbound_sockets: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.main import create_app

    async def _slugs(_key: str) -> list[str]:
        return ["acme"]

    async def _instant() -> None:
        return None

    monkeypatch.setattr(ats, "load_companies_with_seed", _slugs)
    monkeypatch.setattr(ats, "_polite_sleep", _instant)

    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        forbidden = [
            router.route(host=host.split(":")[0], port=int(host.split(":")[1]))
            if ":" in host
            else router.route(host=host)
            for host in _forbidden_hosts()
        ]
        for route in forbidden:
            route.mock(return_value=httpx.Response(599))
        boards = _board_routes(router)

        app = create_app()
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://test"
            ) as client:
                assert (await client.get("/healthz")).status_code == 200

            fetched: dict[str, int] = {}
            for name, cls in all_sources().items():
                adapter = cls()
                await adapter.initialize()
                rows = await ingest_flow.fetch_jobs_from_source(
                    name, "python", adapter=adapter, limit=5
                )
                for raw in rows:
                    adapter.parse_job_listing(raw)
                await adapter.teardown()
                fetched[name] = len(rows)

        assert fetched == {"greenhouse": 1, "lever": 1, "ashby": 1, "remoteok": 1}
        assert all(route.call_count == 0 for route in forbidden)
        # Exactly one request per job board, and nothing else.
        assert [route.call_count for route in boards] == [1, 1, 1, 1]
        assert len(router.calls) == 4
    assert no_outbound_sockets == []
