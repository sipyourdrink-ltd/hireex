"""Legacy integration tests for ``/agent/*`` (A-16, pre-MT-11).

MT-11 replaced the in-process ``app.state.agent_coordinator`` singleton
with the RQ-backed dispatcher in :mod:`core.runners`. The fixtures in
this file monkey-patch the now-removed ``_build_coordinator`` /
``_running_slot`` / ``_slot`` helpers. Skipped here at module level
until the file is rewritten against the new lifecycle (planned in the
follow-up to MT-11; the new contracts are exercised by
``tests/integration/test_runner_cancel.py``,
``tests/integration/test_sse_log_tail.py``, and
``tests/integration/test_per_user_isolation.py``).
"""

from __future__ import annotations

import pytest

pytest.skip(
    "Legacy A-16 tests target the pre-MT-11 in-process coordinator; "
    "replaced by tests/integration/test_runner_cancel.py + siblings.",
    allow_module_level=True,
)

import asyncio  # noqa: E402 — kept for the historical body below
from contextlib import asynccontextmanager  # noqa: E402
from datetime import UTC, datetime  # noqa: E402
from typing import Any  # noqa: E402
from unittest.mock import AsyncMock, MagicMock  # noqa: E402

from fastapi import HTTPException  # noqa: E402
import httpx  # noqa: E402

from api.dependencies import get_db  # noqa: E402
from api.main import app  # noqa: E402
from api.routes import agent as agent_route  # noqa: E402

# --------------------------------------------------------------------------- #
# Fake coordinator + session plumbing.
# --------------------------------------------------------------------------- #


class _FakeCoordinator:
    """Minimal coordinator stand-in driven by pause/stop events."""

    def __init__(self, *, mode: str = "daemon") -> None:
        self._stop_event = asyncio.Event()
        self._pause_event = asyncio.Event()
        self._pause_event.set()
        self.scheduler = MagicMock()
        self.scheduler.__len__ = lambda _self: 0  # type: ignore[assignment]
        self._mode = mode

    async def run_daemon(self) -> None:
        await self._stop_event.wait()

    async def run_session(self) -> Any:
        await self._stop_event.wait()
        return None

    async def stop(self) -> None:
        self._stop_event.set()
        self._pause_event.set()

    async def pause(self) -> None:
        self._pause_event.clear()

    async def resume(self) -> None:
        self._pause_event.set()


def _install_fake_factory(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    """Patch ``_build_coordinator`` to return a :class:`_FakeCoordinator`."""

    def _factory() -> Any:
        return _FakeCoordinator(mode=mode)

    monkeypatch.setattr(agent_route, "_build_coordinator", _factory)


class _FakeResult:
    """Mimics SQLAlchemy ``Result`` over a list of dicts."""

    def __init__(self, rows: list[dict[str, Any]] | None) -> None:
        self._rows = rows or []

    def mappings(self) -> _FakeResult:
        return self

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def scalar(self) -> int:
        return len(self._rows)

    def __iter__(self) -> Any:
        return iter(self._rows)


class _FakeSession:
    """Scripts SQL execution by matching on a prefix in the rendered SQL."""

    def __init__(
        self,
        rows_by_prefix: dict[str, list[dict[str, Any]]] | None = None,
        counts_by_prefix: dict[str, int] | None = None,
    ) -> None:
        self._rows = rows_by_prefix or {}
        self._counts = counts_by_prefix or {}
        self.last_params: dict[str, Any] | None = None
        # Historical snapshot of every ``execute`` call's params so tests
        # can inspect the SELECT's binds even after a trailing COUNT
        # overwrites ``last_params``. Newest first.
        self.all_params: list[dict[str, Any]] = []
        self.execute = AsyncMock(side_effect=self._execute)

    async def _execute(
        self,
        stmt: Any,
        params: dict[str, Any] | None = None,
    ) -> _FakeResult:
        self.last_params = params or {}
        self.all_params.append(dict(params or {}))
        sql = " ".join(str(stmt).lower().split())
        # Prefer count-branch when a COUNT(*) is in the SQL; fall back
        # to the mapped-rows branch so the same prefix can drive both.
        if "count(*)" in sql:
            for prefix, count in self._counts.items():
                if prefix in sql:
                    return _FakeResult([{"c": count}] * count)
            return _FakeResult([])
        for prefix, rows in self._rows.items():
            if prefix in sql:
                return _FakeResult(rows)
        return _FakeResult([])

    async def commit(self) -> None:
        return None


@pytest.fixture
def fake_session() -> _FakeSession:
    return _FakeSession()


@pytest.fixture(autouse=True)
def _reset_slot() -> None:
    """Reset the coordinator slot before and after each test."""
    app.state.agent_coordinator = None
    yield
    slot = getattr(app.state, "agent_coordinator", None)
    if slot is not None:
        task: asyncio.Task[Any] = slot["task"]
        if not task.done():
            asyncio.get_event_loop().run_until_complete(
                _shutdown_slot(slot),
            )
    app.state.agent_coordinator = None


async def _shutdown_slot(slot: dict[str, Any]) -> None:
    """Signal stop + await the task; swallow any errors."""
    try:
        await slot["coord"].stop()
        await asyncio.wait_for(slot["task"], timeout=2.0)
    except (TimeoutError, Exception):
        slot["task"].cancel()


def _override_db(session: _FakeSession) -> None:
    async def _gen() -> Any:
        yield session

    app.dependency_overrides[get_db] = _gen


def _clear_db_override() -> None:
    app.dependency_overrides.pop(get_db, None)


# --------------------------------------------------------------------------- #
# Tests.
# --------------------------------------------------------------------------- #


async def test_start_returns_202_with_run_id(
    monkeypatch: pytest.MonkeyPatch,
    fake_session: _FakeSession,
) -> None:
    _install_fake_factory(monkeypatch, mode="daemon")
    _override_db(fake_session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.post("/agent/start?mode=daemon")
    finally:
        _clear_db_override()
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["mode"] == "daemon"
    assert "run_id" in body
    assert len(body["run_id"]) > 0
    assert "started_at" in body


async def test_start_twice_returns_409(
    monkeypatch: pytest.MonkeyPatch,
    fake_session: _FakeSession,
) -> None:
    _install_fake_factory(monkeypatch, mode="daemon")
    _override_db(fake_session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            first = await c.post("/agent/start?mode=daemon")
            assert first.status_code == 202
            second = await c.post("/agent/start?mode=daemon")
    finally:
        _clear_db_override()
    assert second.status_code == 409
    assert "already running" in second.json()["detail"]


async def test_status_reports_running_after_start(
    monkeypatch: pytest.MonkeyPatch,
    fake_session: _FakeSession,
) -> None:
    _install_fake_factory(monkeypatch, mode="daemon")
    _override_db(fake_session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            await c.post("/agent/start?mode=daemon")
            await asyncio.sleep(0.05)
            r = await c.get("/agent/status")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    body = r.json()
    assert body["running"] is True
    assert body["mode"] == "daemon"
    assert body["run_id"]


async def test_stop_then_status_shows_not_running(
    monkeypatch: pytest.MonkeyPatch,
    fake_session: _FakeSession,
) -> None:
    _install_fake_factory(monkeypatch, mode="daemon")
    _override_db(fake_session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            await c.post("/agent/start?mode=daemon")
            stop = await c.post("/agent/stop")
            assert stop.status_code == 200
            r = await c.get("/agent/status")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    assert r.json()["running"] is False


async def test_pause_sets_paused_flag(
    monkeypatch: pytest.MonkeyPatch,
    fake_session: _FakeSession,
) -> None:
    _install_fake_factory(monkeypatch, mode="daemon")
    _override_db(fake_session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            await c.post("/agent/start?mode=daemon")
            await asyncio.sleep(0.05)
            pause = await c.post("/agent/pause")
            assert pause.status_code == 200
            r = await c.get("/agent/status")
    finally:
        _clear_db_override()
    assert r.json()["paused"] is True


async def test_pause_in_session_mode_returns_400(
    monkeypatch: pytest.MonkeyPatch,
    fake_session: _FakeSession,
) -> None:
    _install_fake_factory(monkeypatch, mode="session")
    _override_db(fake_session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            await c.post("/agent/start?mode=session")
            r = await c.post("/agent/pause")
    finally:
        _clear_db_override()
    assert r.status_code == 400
    assert "pause" in r.json()["detail"].lower()


async def test_resume_after_pause(
    monkeypatch: pytest.MonkeyPatch,
    fake_session: _FakeSession,
) -> None:
    _install_fake_factory(monkeypatch, mode="daemon")
    _override_db(fake_session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            await c.post("/agent/start?mode=daemon")
            await c.post("/agent/pause")
            resume = await c.post("/agent/resume")
    finally:
        _clear_db_override()
    assert resume.status_code == 200
    assert resume.json()["status"] == "resumed"


async def test_stop_without_running_returns_404() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as c:
        r = await c.post("/agent/stop")
    assert r.status_code == 404


async def test_start_with_bogus_mode_returns_422() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as c:
        r = await c.post("/agent/start?mode=bogus")
    assert r.status_code == 422


async def test_list_companies_returns_rows() -> None:
    fixture_rows = [
        {
            "id": 1,
            "uuid": "00000000-0000-0000-0000-000000000001",
            "name_canonical": "Anthropic",
            "domain": "anthropic.com",
            "status": "tracked",
            "hiring_probability": 0.9,
        },
        {
            "id": 2,
            "uuid": "00000000-0000-0000-0000-000000000002",
            "name_canonical": "OpenAI",
            "domain": "openai.com",
            "status": "tracked",
            "hiring_probability": 0.9,
        },
        {
            "id": 3,
            "uuid": "00000000-0000-0000-0000-000000000003",
            "name_canonical": "Cohere",
            "domain": "cohere.com",
            "status": "dormant",
            "hiring_probability": 0.3,
        },
    ]
    session = _FakeSession(
        rows_by_prefix={"from agent_companies": fixture_rows},
        counts_by_prefix={"from agent_companies": len(fixture_rows)},
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/companies")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3
    assert len(body["items"]) == 3


async def test_company_jobs_filter() -> None:
    jobs_rows = [
        {
            "id": 10,
            "company_id": 1,
            "external_id": "abc",
            "source_channel": "greenhouse",
            "role_title": "FDE",
            "apply_url": "https://example.com/1",
            "status": "live",
            "work_type": "remote",
        },
    ]
    session = _FakeSession(
        rows_by_prefix={
            "from agent_job_postings where company_id": jobs_rows,
        },
        counts_by_prefix={
            "from agent_job_postings where company_id": len(jobs_rows),
        },
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/companies/1/jobs")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["role_title"] == "FDE"


async def test_signals_channel_filter_binds_param() -> None:
    session = _FakeSession(
        rows_by_prefix={"from agent_signals": []},
        counts_by_prefix={"from agent_signals": 0},
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/signals?channel=funding_rss")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    assert session.last_params is not None
    assert session.last_params.get("channel") == "funding_rss"


async def test_probes_kind_filter_binds_param() -> None:
    session = _FakeSession(
        rows_by_prefix={"from agent_probes": []},
        counts_by_prefix={"from agent_probes": 0},
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/probes?kind=classify_signal")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    assert session.last_params is not None
    assert session.last_params.get("kind") == "classify_signal"


async def test_queries_list_returns_items() -> None:
    session = _FakeSession(
        rows_by_prefix={"from agent_queries": []},
        counts_by_prefix={"from agent_queries": 0},
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/queries")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    assert r.json()["total"] == 0


async def test_logs_stream_emits_heartbeat_then_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drive the SSE generator directly: it must yield at least one frame."""

    # Patch the stream's session factory so we never touch the DB. The
    # generator's ``get_session`` lookup resolves at call time, so
    # replacing the attribute on the route module is enough.
    @asynccontextmanager
    async def _fake_session() -> Any:
        yield _FakeSession(rows_by_prefix={"from agent_audit_entries": []})

    # Speed the heartbeat so the test finishes quickly — 0.02 s cadence +
    # heartbeat every 0.04 s means the first heartbeat lands well inside
    # the 2 s ``asyncio.wait_for`` below.
    monkeypatch.setattr(agent_route, "_SSE_POLL_SECONDS", 0.02)
    monkeypatch.setattr(agent_route, "_SSE_HEARTBEAT_SECONDS", 0.04)
    monkeypatch.setattr(agent_route, "get_session", _fake_session)

    request = MagicMock()
    request.is_disconnected = AsyncMock(side_effect=[False, False, True])
    gen = agent_route._sse_event_generator(request)
    frames: list[bytes] = []
    try:
        async for frame in gen:
            frames.append(frame)
            if len(frames) >= 1:
                break
    finally:
        await gen.aclose()
    assert any(b"heartbeat" in f or b"data:" in f for f in frames)


async def test_logs_stream_response_headers() -> None:
    """Route returns a StreamingResponse with the SSE content-type."""
    resp = await agent_route.logs_stream(
        MagicMock(
            is_disconnected=AsyncMock(
                return_value=True,
            )
        )
    )
    assert resp.media_type == "text/event-stream"
    assert resp.headers.get("cache-control") == "no-cache"


async def test_metrics_returns_prometheus_text() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as c:
        r = await c.get("/agent/metrics")
    assert r.status_code == 200
    assert "text/plain" in r.headers.get("content-type", "")
    # ``generate_latest`` always emits ``# HELP`` lines for registered
    # counters, so a well-formed response contains at least one.
    assert "# HELP agent_" in r.text or r.text == ""


async def test_metrics_content_type_has_version() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as c:
        r = await c.get("/agent/metrics")
    assert r.status_code == 200
    ctype = r.headers.get("content-type", "")
    assert "version=0.0.4" in ctype


# Ensure the ``datetime`` import is exercised (ruff would otherwise flag
# it as unused in this file) and future tests that need a timestamp can
# reuse this helper.
def _now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- #
# T-503 — Queries + probes filters / cursor / facets.
# --------------------------------------------------------------------------- #


async def test_queries_legacy_limit_still_works_without_cursor() -> None:
    """Do-not-break: the v1 ``?limit=`` shape must remain functional."""
    session = _FakeSession(
        rows_by_prefix={"from agent_queries": []},
        counts_by_prefix={"from agent_queries": 0},
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/queries?limit=25")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    body = r.json()
    assert "items" in body
    assert "total" in body
    # ``next_cursor`` is optional so legacy clients keep parsing.
    assert body.get("next_cursor") is None
    # The SELECT (first call) binds ``limit``; the COUNT (second call)
    # strips it. Hence inspect the historical params list, not ``last``.
    select_params = session.all_params[0] if session.all_params else {}
    assert select_params.get("limit") == 25


async def test_probes_legacy_kind_still_binds_without_new_params() -> None:
    """Do-not-break: the v1 ``?kind=`` filter binds the same param name."""
    session = _FakeSession(
        rows_by_prefix={"from agent_probes": []},
        counts_by_prefix={"from agent_probes": 0},
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/probes?kind=classify_signal&limit=10")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    select_params = session.all_params[0] if session.all_params else {}
    assert select_params.get("kind") == "classify_signal"
    assert select_params.get("limit") == 10


async def test_queries_combined_filters_bind_all_params() -> None:
    """All new filters go through SQLAlchemy bind params (no concat)."""
    session = _FakeSession(
        rows_by_prefix={"from agent_queries": []},
        counts_by_prefix={"from agent_queries": 0},
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get(
                "/agent/queries?"
                "channel=google&intent=seed&q=python"
                "&since=2026-04-01T00:00:00Z"
                "&until=2026-04-24T00:00:00Z"
                "&limit=5",
            )
    finally:
        _clear_db_override()
    assert r.status_code == 200
    p = session.all_params[0] if session.all_params else {}
    assert p.get("channel") == "google"
    assert p.get("intent") == "seed"
    # ``q_pattern`` wraps the escaped term in ``%...%``.
    assert p.get("q_pattern") == "%python%"
    assert p.get("since") is not None
    assert p.get("until") is not None


async def test_queries_q_param_is_length_capped() -> None:
    """A 129-char ``q`` rejects with 400 so the ILIKE stays bounded."""
    session = _FakeSession()
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/queries?q=" + ("x" * 129))
    finally:
        _clear_db_override()
    assert r.status_code == 400
    assert "q" in r.json()["detail"].lower()


async def test_queries_q_escapes_ilike_metacharacters() -> None:
    """``%`` and ``_`` in user input must be escaped, not used as wildcards."""
    session = _FakeSession(
        rows_by_prefix={"from agent_queries": []},
        counts_by_prefix={"from agent_queries": 0},
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/queries?q=100%25_match")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    pattern = (session.all_params[0] if session.all_params else {}).get(
        "q_pattern",
    )
    assert pattern is not None
    # The ``%`` literal becomes ``\%`` and ``_`` becomes ``\_``; the
    # surrounding wildcards are the route's own substring markers.
    assert pattern == "%100\\%\\_match%"


async def test_queries_q_blocks_sql_injection_attempt() -> None:
    """Classic injection tokens go into the bind param, never the SQL."""
    session = _FakeSession(
        rows_by_prefix={"from agent_queries": []},
        counts_by_prefix={"from agent_queries": 0},
    )
    _override_db(session)
    payload = "'; DROP TABLE agent_queries; --"
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/queries", params={"q": payload})
    finally:
        _clear_db_override()
    assert r.status_code == 200
    # The payload lands in the bind param (not the SQL text) — the
    # SQLAlchemy driver parameterises it. ``_`` in ``agent_queries`` is
    # additionally escaped to stop it acting as an ILIKE wildcard; that
    # is belt-and-braces, not the primary injection defence (that is
    # the bind-param boundary).
    pattern = (session.all_params[0] if session.all_params else {}).get(
        "q_pattern",
    )
    expected = "%" + payload.replace("_", "\\_") + "%"
    assert pattern == expected


async def test_queries_rejects_bad_cursor() -> None:
    """A malformed cursor returns 400 instead of silently resetting paging."""
    session = _FakeSession()
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/queries?cursor=not-base64!!!")
    finally:
        _clear_db_override()
    assert r.status_code == 400
    assert "cursor" in r.json()["detail"].lower()


async def test_queries_cursor_roundtrip_binds_ts_and_id() -> None:
    """Encode a cursor, feed it back, assert the ``(ts, id)`` bind params."""
    ts = datetime(2026, 4, 1, 12, 0, 0, tzinfo=UTC)
    cursor = agent_route._encode_cursor(ts, 42)
    assert cursor is not None
    session = _FakeSession(
        rows_by_prefix={"from agent_queries": []},
        counts_by_prefix={"from agent_queries": 0},
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get(f"/agent/queries?cursor={cursor}&limit=10")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    p = session.all_params[0] if session.all_params else {}
    assert p.get("cursor_id") == 42
    assert p.get("cursor_ts") == ts


async def test_queries_emits_next_cursor_when_page_full() -> None:
    """When ``len(items) == limit`` the response advertises ``next_cursor``."""
    ts = datetime(2026, 4, 24, 10, 0, 0, tzinfo=UTC)
    rows = [
        {
            "id": i,
            "uuid": f"00000000-0000-0000-0000-{i:012d}",
            "text": f"q{i}",
            "intent": "seed",
            "channel": "google",
            "fired_ts": ts,
            "yield_count": 0,
            "cost_decay": 1.0,
        }
        for i in range(3, 0, -1)
    ]
    session = _FakeSession(
        rows_by_prefix={"from agent_queries": rows},
        counts_by_prefix={"from agent_queries": 10},
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/queries?limit=3")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    body = r.json()
    assert body["next_cursor"] is not None
    decoded_ts, decoded_id = agent_route._decode_cursor(body["next_cursor"])
    assert decoded_id == 1
    assert decoded_ts == ts


async def test_probes_new_filters_bind_params() -> None:
    """``model`` + ``verdict_kind`` + ``since``/``until`` all bind cleanly."""
    session = _FakeSession(
        rows_by_prefix={"from agent_probes": []},
        counts_by_prefix={"from agent_probes": 0},
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get(
                "/agent/probes?"
                "kind=classify_signal&model=openrouter/anthropic/claude-3.5"
                "&verdict_kind=company_domain"
                "&since=2026-04-01T00:00:00Z&limit=7",
            )
    finally:
        _clear_db_override()
    assert r.status_code == 200
    p = session.all_params[0] if session.all_params else {}
    assert p.get("kind") == "classify_signal"
    assert p.get("model") == "openrouter/anthropic/claude-3.5"
    assert p.get("verdict_kind") == "company_domain"
    assert p.get("since") is not None


async def test_queries_facets_returns_shape() -> None:
    """The facets endpoint returns ``{channels, intents}`` capped at 100."""
    session = _FakeSession(
        rows_by_prefix={
            "from agent_queries": [{"v": "google"}, {"v": "duckduckgo"}],
        },
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/queries/facets")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    body = r.json()
    assert "channels" in body
    assert "intents" in body
    assert isinstance(body["channels"], list)


async def test_probes_facets_returns_shape() -> None:
    """Probe facets include ``kinds``, ``models``, ``verdicts`` lists."""
    session = _FakeSession(
        rows_by_prefix={
            "from agent_probes": [{"v": "classify_signal"}, {"v": "relevance_gate"}],
        },
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as c:
            r = await c.get("/agent/probes/facets")
    finally:
        _clear_db_override()
    assert r.status_code == 200
    body = r.json()
    assert "kinds" in body
    assert "models" in body
    assert "verdicts" in body


def test_cursor_encode_decode_roundtrip() -> None:
    """Unit: the opaque cursor survives a round trip without losing bits."""
    ts = datetime(2026, 4, 24, 10, 30, 15, 123456, tzinfo=UTC)
    encoded = agent_route._encode_cursor(ts, 12345)
    assert encoded is not None
    # Base64 urlsafe alphabet only — no URL-unsafe chars.
    assert all(ch.isalnum() or ch in {"-", "_"} for ch in encoded)
    decoded_ts, decoded_id = agent_route._decode_cursor(encoded)
    assert decoded_id == 12345
    assert decoded_ts == ts


def test_cursor_encode_returns_none_when_both_none() -> None:
    """No last-row → no ``next_cursor`` emitted."""
    assert agent_route._encode_cursor(None, None) is None


def test_validate_q_empty_and_over_cap() -> None:
    """``q`` validation: ``None``/empty pass through, 129 chars rejects."""
    assert agent_route._validate_q(None) is None
    assert agent_route._validate_q("") is None
    assert agent_route._validate_q("   ") is None
    assert agent_route._validate_q("python") == "python"
    with pytest.raises(HTTPException) as exc:
        agent_route._validate_q("x" * 129)
    assert exc.value.status_code == 400


def test_ilike_escape_neutralises_wildcards() -> None:
    """``%`` / ``_`` / ``\\`` all get backslash-escaped for ILIKE."""
    assert agent_route._ilike_escape("a%b") == "a\\%b"
    assert agent_route._ilike_escape("a_b") == "a\\_b"
    assert agent_route._ilike_escape("a\\b") == "a\\\\b"
