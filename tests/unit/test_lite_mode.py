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

    def scalar_one(self) -> User:
        assert self._found is not None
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


class _RacingSession(_FakeSession):
    """Another request creates the owner between our select and our insert."""

    def __init__(self) -> None:
        super().__init__()
        self.winner = User(id=uuid4(), email="owner@localhost", is_admin=True)
        self.selects = 0
        self.rolled_back = False

    async def execute(self, statement: Any) -> Any:
        self.selects += 1
        return _Result(None if self.selects == 1 else self.winner)

    async def flush(self) -> None:
        from sqlalchemy.exc import IntegrityError

        raise IntegrityError("INSERT INTO users", {}, Exception("uq_users_email"))

    async def rollback(self) -> None:
        self.rolled_back = True


@pytest.mark.asyncio
async def test_concurrent_first_requests_share_the_owner(
    lite_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _stamp(_session: Any, user_id: Any, *, is_admin: bool) -> None:
        return None

    monkeypatch.setattr(auth_deps, "set_session_user", _stamp)
    session = _RacingSession()
    user = await auth_deps.get_current_user(
        request=None,  # type: ignore[arg-type]
        session=session,  # type: ignore[arg-type]
        settings=get_settings(),
        authorization=None,
    )
    assert user is session.winner
    assert session.rolled_back is True
    assert session.selects == 2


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
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost:8080"
    ) as client:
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
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost:8080"
    ) as client:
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
                transport=transport, base_url="http://localhost:8080"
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


# --------------------------------------------------------------------------- #
# Scoring: the lite user is the instance's admin *and* its only tenant.
# --------------------------------------------------------------------------- #

_OWNER = "owner@localhost"
_OWNER_ID = "00000000-0000-4000-8000-00000000a11e"
_OLLAMA = "http://host.docker.internal:11434"
_LITE_ROW = {
    "backend": "ollama",
    "llm_local_base_url": _OLLAMA,
    "llm_local_model": "llama3.2",
}


class _Rows:
    def __init__(self, row: Any) -> None:
        self._row = row

    def first(self) -> Any:
        return self._row

    def fetchall(self) -> list[Any]:
        return []


class _UsersSession:
    """``users`` lookups of the score flow: the lite owner is an admin row."""

    async def execute(self, statement: Any, params: Any = None) -> _Rows:
        sql = str(statement)
        if "SELECT email FROM users" in sql:
            return _Rows((_OWNER,))
        if "is_admin, is_ultra_admin" in sql:
            return _Rows((True, False))
        return _Rows(None)

    async def commit(self) -> None:
        return None

    async def __aenter__(self) -> _UsersSession:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lite", "user_id", "eligible"),
    [
        (True, _OWNER, True),
        (True, _OWNER.upper(), True),
        (True, _OWNER_ID, True),  # UUID resolved to the owner's e-mail
        (True, "admin@example.com", False),
        (False, _OWNER, False),
    ],
)
async def test_lite_owner_is_eligible_for_scoring(
    lite_env: None,
    monkeypatch: pytest.MonkeyPatch,
    lite: bool,
    user_id: str,
    eligible: bool,
) -> None:
    """The admin skip of the score flow does not apply to the lite user only."""
    from flows import score as score_flow

    if not lite:
        monkeypatch.delenv("HIREEX_AUTH__LOCAL_SINGLE_USER")
    monkeypatch.setattr(score_flow, "get_session", _UsersSession)
    assert await score_flow._user_is_admin(user_id) is True
    assert await score_flow._is_lite_owner(user_id) is eligible


def _patch_score_flow_edges(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[Any], list[Any]]:
    """Stub the database and metrics edges of the score flow.

    The model call itself is real: the backend runs in the user's local
    mode against the (mocked) Ollama server. Returns the lists that
    collect persisted scores and saved batches.
    """
    from functools import partial
    import logging
    from pathlib import Path
    from unittest.mock import AsyncMock
    from uuid import UUID

    from core.cache import redis_helper
    from core.db import rls
    from core.llm.backends import openrouter as ormod
    from core.profile.schema import CandidateProfile
    from flows import score as score_flow

    async def _slugs(_key: str) -> list[str]:
        return ["acme"]

    async def _instant() -> None:
        return None

    monkeypatch.setattr(ats, "load_companies_with_seed", _slugs)
    monkeypatch.setattr(ats, "_polite_sleep", _instant)
    # Inside the container host.docker.internal is the host gateway; here
    # it resolves to loopback so the SSRF check sees a real address.
    real_getaddrinfo = socket.getaddrinfo

    def _resolve(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host == "host.docker.internal":
            host = "127.0.0.1"
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(local.socket, "getaddrinfo", _resolve)
    # The user's own settings: local mode on their Ollama server.
    monkeypatch.setattr(ormod, "load_user_settings", lambda *_a, **_k: dict(_LITE_ROW))
    monkeypatch.setattr(
        redis_helper.cache, "get_llm_response", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        redis_helper.cache, "set_llm_response", AsyncMock(return_value=None)
    )
    # Database edges of the score flow.
    monkeypatch.setattr(score_flow, "get_run_logger", lambda: logging.getLogger("t"))
    monkeypatch.setattr(score_flow, "get_session", _UsersSession)
    monkeypatch.setattr(rls, "set_session_user", AsyncMock(return_value=None))
    monkeypatch.setattr(score_flow, "get_settings_for_user", lambda _u: get_settings())
    monkeypatch.setattr(
        score_flow, "get_candidate_profile_for_user", lambda _u: CandidateProfile()
    )

    async def _resolve(_uid: Any, _log: Any) -> tuple[Any, str, bool, bool]:
        return UUID(_OWNER_ID), "free", False, True

    monkeypatch.setattr(score_flow, "_resolve_user_uuid_and_plan", _resolve)
    for name in ("reset", "incr", "set_tokens_sample", "push_latency"):
        monkeypatch.setattr(score_flow.proc_metrics, name, AsyncMock(), raising=False)
    monkeypatch.setattr(score_flow, "_stamp_job_score_usage", AsyncMock())
    # The image copies the shipped example to the live scoring prompt at
    # build time (``Dockerfile``); a checkout has only the example.
    example = Path(score_flow.__file__).resolve().parents[1] / "prompts"
    monkeypatch.setattr(
        score_flow,
        "JobScorer",
        partial(score_flow.JobScorer, prompt_path=example / "score_job.example.md"),
    )
    persisted: list[Any] = []
    saved: list[Any] = []
    monkeypatch.setattr(score_flow, "score_and_persist", _persist_into(persisted))
    monkeypatch.setattr(score_flow, "save_scores_batch", _save_into(saved))
    return persisted, saved


def _persist_into(persisted: list[Any]) -> Any:
    async def _persist(_session: Any, *, user_id: Any, job_id: int, **kw: Any) -> Any:
        payload = await kw["llm_call"]()
        persisted.append((str(user_id), job_id, payload.match_score))
        return payload, "llm"

    return _persist


def _save_into(saved: list[Any]) -> Any:
    async def _save(
        ok: list[int], failed: list[int], *, user_id: str
    ) -> tuple[int, int]:
        saved.append((sorted(ok), sorted(failed), user_id))
        return len(ok), len(failed)

    return _save


_JOB_SCORE = {
    "match_score": 81,
    "penalty_score": 10,
    "risk_score": 12,
    "friction_score": 8,
    "role_fit": 8.0,
    "stack_match": 7.5,
    "ai_depth": 5.0,
    "salary_potential": 6.0,
    "growth": 7.0,
    "reasoning": "Python data pipelines match the profile.",
}


@pytest.mark.asyncio
async def test_lite_discovery_and_score_cycle_uses_only_the_local_model(
    lite_env: None,
    no_outbound_sockets: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Discover jobs, then score them for the lite user on Ollama (mocked).

    The lite user is an admin row, so before the fix the score flow skipped
    them. Now their jobs are scored on their own local model, and no
    request reaches Tavily, an AI provider or any other non-local host.
    """
    import json

    from flows import score as score_flow

    persisted, saved = _patch_score_flow_edges(monkeypatch)
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        non_local = [
            router.route(host=host) for host in _forbidden_hosts() if ":" not in host
        ]
        for route in non_local:
            route.mock(return_value=httpx.Response(599))
        boards = _board_routes(router)
        content = json.dumps(_JOB_SCORE)
        ollama = router.post(f"{_OLLAMA}/api/chat").mock(
            return_value=httpx.Response(
                200,
                json={
                    "message": {"role": "assistant", "content": content},
                    "prompt_eval_count": 1,
                    "eval_count": 1,
                },
            )
        )
        # 1. Discovery: one pass over every shipped source.
        discovered: list[dict[str, Any]] = []
        for name, cls in all_sources().items():
            adapter = cls()
            await adapter.initialize()
            rows = await ingest_flow.fetch_jobs_from_source(
                name, "python", adapter=adapter, limit=5
            )
            for raw in rows:
                job = adapter.parse_job_listing(raw).model_dump()
                job["id"] = len(discovered) + 1
                discovered.append(job)
            await adapter.teardown()
        assert len(discovered) == 4
        batches = [discovered, []]

        async def _unscored(user_id: str, **_kw: Any) -> list[dict[str, Any]]:
            assert user_id == _OWNER_ID
            return batches.pop(0)

        monkeypatch.setattr(score_flow, "get_unscored_jobs", _unscored)
        # 2. Scoring for the lite user (as ``POST /score/run`` queues it).
        totals = await score_flow.score_jobs(
            user_id=_OWNER_ID, one_pass=True, batch_size=10, max_concurrent=2
        )
        hosts = {call.request.url.host for call in router.calls}

    ids = [job["id"] for job in discovered]
    assert ollama.call_count == len(discovered)
    assert sorted(job_id for _u, job_id, _m in persisted) == ids
    assert {(u, m) for u, _j, m in persisted} == {(_OWNER_ID, 81)}
    assert saved == [(ids, [], _OWNER_ID)]
    assert totals["failed"] == 0
    assert all(route.call_count == 0 for route in non_local)
    # Only the job boards and the user's own Ollama server were contacted.
    assert "host.docker.internal" in hosts
    provider_hosts = {urlsplit(f"//{h}").hostname for h in _forbidden_hosts()}
    assert not hosts & (provider_hosts - {"host.docker.internal", "localhost"})
    for call in ollama.calls:
        assert "authorization" not in {k.lower() for k in call.request.headers}
        # Every scoring call carries the context window.
        assert json.loads(call.request.content)["options"]["num_ctx"] == 8192
    assert [route.call_count for route in boards] == [1, 1, 1, 1]
    assert no_outbound_sockets == []
