"""Unit tests for :func:`core.agents.dispatch_fire_query.fire_query` (A-15).

The tests stub the web-search tool + ``dedup`` primitive so the path
runs without a live search API, without Postgres, and without
``fastembed`` weights. Every external boundary is stubbed; the
assertions check the outcome-dict shape, the per-row INSERT count, and
the metrics counter bump.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from core.agents.config import AgentConfig
from core.agents.dedup import DedupResult
from core.agents.dispatch_fire_query import fire_query
from core.agents.tasks import Task, TaskKind

pytestmark = pytest.mark.asyncio


# --------------------------------------------------------------------------- #
# In-memory fakes.
# --------------------------------------------------------------------------- #


class _FakeResult:
    """Stand-in for SQLAlchemy ``Result`` exposing ``first``/``all``."""

    def __init__(self, rows: list[Any] | None = None) -> None:
        self._rows = list(rows or [])

    def first(self) -> Any | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[Any]:
        return list(self._rows)


class _FakeSavepoint:
    """Stand-in for ``session.begin_nested()`` return value."""

    def __init__(self, session: _FakeSession) -> None:
        self._session = session
        self.committed = False
        self.rolled_back = False

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        self.rolled_back = True
        self._session.rollbacks += 1


class _FakeSession:
    """Async session stub: records ``add`` calls + canned ``execute`` rows.

    ``execute`` returns an empty ``_FakeResult`` by default so the
    company-lookup SELECTs report "absent" on every call — this routes
    the fire_query path through the insert branch for every DTO.
    """

    def __init__(self) -> None:
        self.added: list[Any] = []
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.committed = False
        self.flushed = 0
        self.rollbacks = 0
        self.savepoints: list[_FakeSavepoint] = []

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def execute(
        self,
        stmt: Any,
        params: dict[str, Any] | None = None,
    ) -> _FakeResult:
        self.executed.append((str(stmt).strip(), params or {}))
        return _FakeResult([])

    async def flush(self) -> None:
        self.flushed += 1

    async def commit(self) -> None:
        self.committed = True

    async def begin_nested(self) -> _FakeSavepoint:
        """Return a fresh SAVEPOINT handle mirroring SQLAlchemy's API."""
        sp = _FakeSavepoint(self)
        self.savepoints.append(sp)
        return sp


def _session_factory() -> _FakeSession:
    """Return a fresh session per call — mirrors ``get_session``."""
    return _FakeSession()


class _CannedHit:
    """Mirror of :class:`WebSearchResult` — only the attrs dispatch reads."""

    def __init__(self, title: str, url: str, snippet: str = "") -> None:
        self.title = title
        self.url = url
        self.snippet = snippet
        self.score = 0.9


class _StubSearchTool:
    """Canned web-search tool — returns two careers-page hits."""

    name = "stub-search"
    enabled = True

    HITS: list[_CannedHit] = [
        _CannedHit(
            title="Applied AI Engineer",
            url="https://acme.example/careers/applied-ai-engineer",
            snippet="Applied AI role at Acme.",
        ),
        _CannedHit(
            title="Senior AI Engineer",
            url="https://beta.example/jobs/senior-ai-engineer",
            snippet="Senior AI role at Beta.",
        ),
    ]

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def search(
        self,
        query: str,
        *,
        max_results: int = 10,
    ) -> list[_CannedHit]:
        del max_results
        self.calls.append(query)
        return list(self.HITS)


def _install_tool(monkeypatch: pytest.MonkeyPatch, tool: Any) -> None:
    """Route ``get_enabled_web_search`` to ``tool``."""
    monkeypatch.setattr(
        "core.agents.adapters.web_search.get_enabled_web_search",
        lambda _cfg, **_kw: tool,
    )


def _make_coord(session_factory: Any = _session_factory) -> Any:
    """Build a tiny ``Coordinator`` stand-in with only the attrs we use."""
    cfg = AgentConfig(enabled=True)
    return SimpleNamespace(
        config=cfg,
        session_factory=session_factory,
    )


def _make_task(channel: str = "web", query: str = "Applied AI Engineer") -> Task:
    """Build a FIRE_QUERY task with the given channel + text."""
    return Task(
        priority=1.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.FIRE_QUERY,
        target_id=uuid4(),
        metadata={"text": query, "channel": channel},
    )


# --------------------------------------------------------------------------- #
# Web happy path — two unique rows → two INSERTs.
# --------------------------------------------------------------------------- #


async def test_web_two_unique_rows_insert_one_each(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two careers-page hits → dedup returns is_new → 2 INSERTs."""
    _install_tool(monkeypatch, _StubSearchTool())
    # ``dedup`` reports is_new for every row.
    dedup_mock = AsyncMock(
        return_value=DedupResult(
            is_new=True,
            duplicate_of_id=None,
            sim=None,
            layer_hit=None,
        ),
    )
    monkeypatch.setattr(
        "core.agents.dispatch_fire_query.dedup",
        dedup_mock,
    )

    coord = _make_coord()
    task = _make_task(channel="web")

    outcome = await fire_query(coord, task)

    assert outcome["outcome"] == "ok"
    assert outcome["kind"] == "fire_query"
    assert outcome["new"] == 2
    assert outcome["dup"] == 0
    assert outcome["channel"] == "web"
    assert dedup_mock.await_count == 2


# --------------------------------------------------------------------------- #
# Web dedup — one new, one duplicate.
# --------------------------------------------------------------------------- #


async def test_web_mixed_new_and_dup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One L1 dup + one new row → outcome carries new=1, dup=1."""
    _install_tool(monkeypatch, _StubSearchTool())
    results = [
        DedupResult(
            is_new=False,
            duplicate_of_id=42,
            sim=None,
            layer_hit=1,
        ),
        DedupResult(
            is_new=True,
            duplicate_of_id=None,
            sim=None,
            layer_hit=None,
        ),
    ]
    dedup_mock = AsyncMock(side_effect=results)
    monkeypatch.setattr(
        "core.agents.dispatch_fire_query.dedup",
        dedup_mock,
    )

    coord = _make_coord()
    task = _make_task(channel="web")

    outcome = await fire_query(coord, task)
    assert outcome["outcome"] == "ok"
    assert outcome["new"] == 1
    assert outcome["dup"] == 1


# --------------------------------------------------------------------------- #
# Search tool raises — swallowed, no crash.
# --------------------------------------------------------------------------- #


async def test_web_search_raises_is_caught(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Search exception (e.g. 429) → outcome=ok with new=0, dup=0."""

    class _Raising(_StubSearchTool):
        async def search(
            self,
            query: str,
            *,
            max_results: int = 10,
        ) -> list[_CannedHit]:
            del query, max_results
            raise RuntimeError("429 Too Many Requests")

    _install_tool(monkeypatch, _Raising())
    coord = _make_coord()
    task = _make_task(channel="web")

    outcome = await fire_query(coord, task)
    assert outcome["outcome"] == "ok"
    assert outcome["new"] == 0
    assert outcome["dup"] == 0


async def test_mid_batch_dedup_failure_does_not_poison_next_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dedup exception mid-batch must not corrupt the next row's txn.

    Regression: before the per-row SAVEPOINT wrap, a dedup embedder
    timeout on row 1 left the outer txn in an aborted state and every
    subsequent row's ``session.execute`` failed with
    ``InvalidRequestError``, collapsing the whole batch's yield to 0.
    Now each row runs in ``session.begin_nested()`` so row 2 lands on a
    clean cursor.
    """
    _install_tool(monkeypatch, _StubSearchTool())
    # Row 1 raises inside dedup; row 2 returns is_new=True.
    results = [
        RuntimeError("embedder timeout"),
        DedupResult(
            is_new=True,
            duplicate_of_id=None,
            sim=None,
            layer_hit=None,
        ),
    ]
    dedup_mock = AsyncMock(side_effect=results)
    monkeypatch.setattr(
        "core.agents.dispatch_fire_query.dedup",
        dedup_mock,
    )
    captured_sessions: list[_FakeSession] = []

    def _capturing_factory() -> _FakeSession:
        sess = _FakeSession()
        captured_sessions.append(sess)
        return sess

    coord = _make_coord(session_factory=_capturing_factory)
    task = _make_task(channel="web")

    outcome = await fire_query(coord, task)

    # Row 1's dedup RuntimeError was rolled back; row 2 still landed.
    assert outcome["outcome"] == "ok"
    assert outcome["new"] == 1
    assert outcome["dup"] == 0
    # At least one savepoint was rolled back for the failing row.
    assert captured_sessions, "session_factory was not invoked"
    assert captured_sessions[0].rollbacks >= 1


# --------------------------------------------------------------------------- #
# Skipped branches.
# --------------------------------------------------------------------------- #


async def test_empty_text_skips() -> None:
    """Missing ``text`` metadata → skipped with ``no_text`` reason."""
    coord = _make_coord()
    task = Task(
        priority=1.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.FIRE_QUERY,
        target_id=uuid4(),
        metadata={"text": "", "channel": "web"},
    )
    outcome = await fire_query(coord, task)
    assert outcome == {"outcome": "skipped", "reason": "no_text"}


@pytest.mark.parametrize("channel", ["greenhouse", "hn", "linkedin"])
async def test_unwired_channel_skips(channel: str) -> None:
    """Channels other than the web-search ones → ``channel_not_wired``."""
    coord = _make_coord()
    task = _make_task(channel=channel)
    outcome = await fire_query(coord, task)
    assert outcome == {"outcome": "skipped", "reason": "channel_not_wired"}


async def test_web_channel_no_tool_skips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``channel=web`` with Tavily disabled → ``no_web_search_tool``."""
    # MT-593 added a kw-only ``user_id``; the stub must accept it.
    monkeypatch.setattr(
        "core.agents.adapters.web_search.get_enabled_web_search",
        lambda _cfg, **_kw: None,
    )
    coord = _make_coord()
    task = _make_task(channel="web")
    outcome = await fire_query(coord, task)
    assert outcome == {"outcome": "skipped", "reason": "no_web_search_tool"}


# --------------------------------------------------------------------------- #
# Web channel — Tavily /extract enrichment path (Site 3).
# --------------------------------------------------------------------------- #


class _FakeWebResult:
    """Mirror of :class:`WebSearchResult` — only the attrs dispatch reads."""

    def __init__(self, title: str, url: str, snippet: str = "") -> None:
        self.title = title
        self.url = url
        self.snippet = snippet
        self.score = 0.9


class _WebToolSearchOnly:
    """Minimal WebSearchTool — ``.search`` only, no ``.extract``.

    Exercises the "no extract capability" branch of ``_fetch_web`` so we
    prove the enrichment is gated behind the SupportsExtract isinstance
    check instead of a hard attribute lookup.
    """

    name = "stub-search"
    enabled = True

    def __init__(self, results: list[_FakeWebResult]) -> None:
        self._results = results

    async def search(
        self,
        query: str,
        *,
        max_results: int = 10,
    ) -> list[_FakeWebResult]:
        del query, max_results
        return list(self._results)


class _WebToolWithExtract(_WebToolSearchOnly):
    """WebSearchTool with ``.extract`` — enrichment must fire."""

    def __init__(
        self,
        results: list[_FakeWebResult],
        extract_payload: dict[str, Any] | None,
    ) -> None:
        super().__init__(results)
        self._payload = extract_payload
        self.extract_calls: list[str] = []

    async def extract(
        self,
        url: str,
        *,
        extract_depth: str = "advanced",
        fmt: str = "markdown",
    ) -> dict[str, Any] | None:
        del extract_depth, fmt
        self.extract_calls.append(url)
        return self._payload


async def test_web_channel_without_extract_capability_uses_snippet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tool with ``.search`` only → description comes straight from the snippet."""
    hits = [
        _FakeWebResult(
            title="Acme Careers",
            url="https://acme.com/careers",
            snippet="original snippet",
        ),
    ]
    tool = _WebToolSearchOnly(results=hits)
    monkeypatch.setattr(
        "core.agents.adapters.web_search.get_enabled_web_search",
        lambda _cfg, **_kw: tool,
    )
    # dedup reports fresh row so we land one INSERT and can inspect the DTO.
    captured_dtos: list[Any] = []

    async def _capture_dedup(dto: Any, _session: Any) -> DedupResult:
        captured_dtos.append(dto)
        return DedupResult(
            is_new=True,
            duplicate_of_id=None,
            sim=None,
            layer_hit=None,
        )

    monkeypatch.setattr(
        "core.agents.dispatch_fire_query.dedup",
        _capture_dedup,
    )

    coord = _make_coord()
    task = _make_task(channel="web", query="python jobs")
    outcome = await fire_query(coord, task)
    assert outcome["outcome"] == "ok"
    assert outcome["new"] == 1
    assert captured_dtos, "dedup captured no DTOs"
    # No ``.extract`` called → description is the original snippet.
    assert captured_dtos[0].description_text == "original snippet"


async def test_web_channel_extract_enriches_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tool with ``.extract`` → description is replaced with Tavily markdown."""
    hits = [
        _FakeWebResult(
            title="Acme Careers",
            url="https://acme.com/careers",
            snippet="short snippet",
        ),
        _FakeWebResult(
            title="Beta Jobs",
            url="https://beta.io/jobs/eng",
            snippet="another short snippet",
        ),
    ]
    tool = _WebToolWithExtract(
        results=hits,
        extract_payload={
            "title": "Careers",
            "markdown": "# Full page markdown\nSenior Engineer + perks.",
            "raw_content": "redundant",
            "url": "https://acme.com/careers",
        },
    )
    monkeypatch.setattr(
        "core.agents.adapters.web_search.get_enabled_web_search",
        lambda _cfg, **_kw: tool,
    )
    captured_dtos: list[Any] = []

    async def _capture_dedup(dto: Any, _session: Any) -> DedupResult:
        captured_dtos.append(dto)
        return DedupResult(
            is_new=True,
            duplicate_of_id=None,
            sim=None,
            layer_hit=None,
        )

    monkeypatch.setattr(
        "core.agents.dispatch_fire_query.dedup",
        _capture_dedup,
    )

    coord = _make_coord()
    task = _make_task(channel="web", query="python jobs")
    outcome = await fire_query(coord, task)
    assert outcome["outcome"] == "ok"
    assert outcome["new"] == 2
    # Both careers-page URLs were extracted.
    assert sorted(tool.extract_calls) == sorted(
        ["https://acme.com/careers", "https://beta.io/jobs/eng"],
    )
    # Every DTO picked up the Tavily markdown instead of the short snippet.
    assert captured_dtos
    for dto in captured_dtos:
        assert dto.description_text == (
            "# Full page markdown\nSenior Engineer + perks."
        )


async def test_web_channel_extract_failure_keeps_snippet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A raising ``.extract`` falls back cleanly to the original snippet."""

    class _Raising(_WebToolWithExtract):
        async def extract(
            self,
            url: str,
            *,
            extract_depth: str = "advanced",
            fmt: str = "markdown",
        ) -> dict[str, Any] | None:
            del url, extract_depth, fmt
            raise RuntimeError("tavily outage")

    hits = [
        _FakeWebResult(
            title="Acme Careers",
            url="https://acme.com/careers",
            snippet="short snippet",
        ),
    ]
    tool = _Raising(results=hits, extract_payload=None)
    monkeypatch.setattr(
        "core.agents.adapters.web_search.get_enabled_web_search",
        lambda _cfg, **_kw: tool,
    )
    captured_dtos: list[Any] = []

    async def _capture_dedup(dto: Any, _session: Any) -> DedupResult:
        captured_dtos.append(dto)
        return DedupResult(
            is_new=True,
            duplicate_of_id=None,
            sim=None,
            layer_hit=None,
        )

    monkeypatch.setattr(
        "core.agents.dispatch_fire_query.dedup",
        _capture_dedup,
    )
    coord = _make_coord()
    task = _make_task(channel="web", query="python jobs")
    outcome = await fire_query(coord, task)
    assert outcome["outcome"] == "ok"
    assert outcome["new"] == 1
    # Snippet survives the extract failure.
    assert captured_dtos[0].description_text == "short snippet"


# --------------------------------------------------------------------------- #
# Metric counter.
# --------------------------------------------------------------------------- #


async def test_metric_counter_bumped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``agent_queries_fired_total{channel}`` is incremented per call."""
    _install_tool(monkeypatch, _StubSearchTool())
    monkeypatch.setattr(
        "core.agents.dispatch_fire_query.dedup",
        AsyncMock(
            return_value=DedupResult(
                is_new=True,
                duplicate_of_id=None,
                sim=None,
                layer_hit=None,
            ),
        ),
    )
    calls: list[dict[str, Any]] = []

    class _Counter:
        def labels(self, **kwargs: Any) -> _Counter:
            calls.append(kwargs)
            return self

        def inc(self) -> None:
            calls.append({"inc": True})

    monkeypatch.setattr(
        "core.agents.dispatch_fire_query.agent_queries_fired_total",
        _Counter(),
    )
    coord = _make_coord()
    task = _make_task(channel="web")
    await fire_query(coord, task)
    # Two observations per call: one label() + one inc().
    assert {"channel": "web"} in calls
    assert {"inc": True} in calls
