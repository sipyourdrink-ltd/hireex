"""Unit tests for the jobs routes.

DB interaction is mocked by overriding ``api.dependencies.get_db`` to
yield a ``MagicMock`` session whose ``execute`` is an ``AsyncMock``. We
do not exercise SQL itself here; T230 is a thin adapter and the
behavior we care about is: route wiring, parameter validation, response
shape, and error mapping.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock
import uuid

import httpx
import pytest

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.main import app


def _fake_user() -> MagicMock:
    """Return a minimal User-shaped mock for auth override."""
    u = MagicMock()
    u.id = uuid.UUID("8b23d90e-3e15-48fa-997c-fa23f5778934")
    u.is_admin = False
    return u


def _mapping_result(rows: list[dict[str, Any]]) -> MagicMock:
    """Fake SQLAlchemy ``Result`` whose ``.mappings()`` returns ``rows``."""
    mappings = MagicMock()
    mappings.all.return_value = rows
    mappings.first.return_value = rows[0] if rows else None
    mappings.__iter__ = lambda self: iter(rows)  # for ``for r in rows.mappings()``
    result = MagicMock()
    result.mappings.return_value = mappings
    result.scalar.return_value = len(rows)
    result.rowcount = 1
    return result


class _FakeSession:
    """Replaces ``AsyncSession``; each ``execute`` returns the next queued row set."""

    def __init__(self, *, list_rows: list[dict[str, Any]] | None = None) -> None:
        self._list_rows = list_rows or []
        self.committed = False
        self.last_params: dict[str, Any] | None = None
        # ``execute`` is called twice in list_jobs (rows then count), once
        # in get_job, once in mark_action. We branch on the last SQL seen.
        self.execute = AsyncMock(side_effect=self._execute)

    async def _execute(
        self, stmt: Any, params: dict[str, Any] | None = None
    ) -> MagicMock:
        self.last_params = params or {}
        sql = str(stmt).lower()
        if "count(*)" in sql:
            r = MagicMock()
            r.scalar.return_value = len(self._list_rows)
            return r
        # MT-600: existence probe before per-user job_scores upsert.
        # Rowcount-based 404 logic moved into this path.
        if "select 1 from job_listings" in sql:
            r = MagicMock()
            present = bool(self._list_rows) and (
                params is None or params.get("id") in {1, None}
            )
            r.scalar.return_value = 1 if present else None
            return r
        if "update job_listings" in sql:
            r = MagicMock()
            r.rowcount = 1 if params and params.get("id") == 1 else 0
            return r
        if "insert into job_scores" in sql:
            r = MagicMock()
            r.rowcount = len(params.get("ids", [])) if params else 1
            return r
        # SELECT path — return the queued rows.
        return _mapping_result(self._list_rows)

    async def commit(self) -> None:
        self.committed = True


def _override_db(session: _FakeSession) -> None:
    async def _gen():  # type: ignore[no-untyped-def]
        yield session

    app.dependency_overrides[get_db] = _gen
    app.dependency_overrides[get_current_user] = _fake_user


def _clear_override() -> None:
    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_user, None)


_JOB_ROW = {
    "id": 1,
    "role_title": "Forward Deployed Engineer",
    "company_title": "Anthropic",
    "role_location": "London",
    "work_type": "hybrid",
    "salary": "GBP 140000-255000",
    "url": "https://example.com/job/1",
    "source": "greenhouse",
    "posting_date": datetime(2026, 4, 20, tzinfo=UTC),
    "match_score": 93,
    "penalty_score": 10,
    "risk_score": 15,
    "friction_score": 20,
    "final_score": 74.5,
    "role_fit": 10,
    "stack_match": 10,
    "ai_depth": 10,
    "salary_potential": 9,
    "growth": 9,
    "reasoning": "Literal FDE match.",
    "tailoring_hint": "lead with your strongest project",
    "user_action": None,
    "user_action_ts": None,
    "user_action_reason": None,
    "is_archived": False,
    "duplicate_of": None,
    "semantic_sim": None,
    "score_reused_from": None,
}


@pytest.mark.asyncio
async def test_list_jobs_happy_path() -> None:
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.get("/jobs?limit=5&sort=-final_score")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        assert len(body["items"]) == 1
        assert body["items"][0]["role_title"] == "Forward Deployed Engineer"
        assert body["items"][0]["final_score"] == 74.5
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_rejects_bad_sort() -> None:
    session = _FakeSession(list_rows=[])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            # ``role_description`` is not in the sort whitelist — trying to
            # sort by the raw job description would scan-and-collate huge
            # TEXT columns, so the API 400s before the query runs.
            resp = await client.get("/jobs?sort=-role_description")
        assert resp.status_code == 400
        assert "cannot sort" in resp.json()["detail"]
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_filters_pass_through() -> None:
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.get(
                "/jobs?action=applied&min_score=50&remote_only=true&limit=3",
            )
        assert resp.status_code == 200
        # final execute call saw our filter params
        params = session.last_params or {}
        assert params.get("action") == "applied"
        assert params.get("min_score") == 50.0
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_get_job_found() -> None:
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.get("/jobs/1")
        assert resp.status_code == 200
        assert resp.json()["id"] == 1
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_get_job_404() -> None:
    session = _FakeSession(list_rows=[])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.get("/jobs/999")
        assert resp.status_code == 404
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_mark_action_ok() -> None:
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.post(
                "/jobs/1/action",
                json={"action": "applied", "reason": None},
            )
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}
        assert session.committed is True
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_mark_action_404_when_no_row() -> None:
    session = _FakeSession(list_rows=[])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.post(
                "/jobs/999/action",
                json={"action": "skipped"},
            )
        assert resp.status_code == 404
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_mark_action_rejects_bad_action() -> None:
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.post(
                "/jobs/1/action",
                json={"action": "ghosted"},
            )
        assert resp.status_code == 422
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_mark_action_rejects_oversized_reason() -> None:
    """MT-607: ``reason`` capped at 500 chars on /jobs/{id}/action.

    The legacy unbounded field accepted multi-MB payloads that landed
    verbatim in ``user_action_reason``; one POST could TOAST-bloat
    Postgres or smuggle a prompt-injection blob into the next scoring
    cycle.
    """
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/jobs/1/action",
                json={"action": "skipped", "reason": "x" * 501},
            )
        assert resp.status_code == 422
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_bulk_action_rejects_oversized_reason() -> None:
    """MT-607: same cap applies to /jobs/bulk/action.

    Multiplied by 500 ids per request, the legacy unbounded field
    let one POST write hundreds of MB across the corpus.
    """
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/jobs/bulk/action",
                json={
                    "ids": [1],
                    "action": "skipped",
                    "reason": "y" * 501,
                },
            )
        assert resp.status_code == 422
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_mark_action_invalidates_only_actor_cache() -> None:
    """MT-515 regression: POST /action drops only the actor's slice.

    Pre-MT-515 the handler called ``_LIST_CACHE.clear()`` which flushed
    every tenant's hot cache pages on a single user's mark-action — one
    Free user's "skipped" forced every Pro tenant to re-execute the
    full 30 K-row sort+count on the next poll. The fixed handler calls
    ``clear_for_user(actor_id)`` so the actor's stale entries go and
    every other tenant's hot path survives.
    """
    from api.routes.jobs import _LIST_CACHE, _STATS_CACHE

    actor_id = "8b23d90e-3e15-48fa-997c-fa23f5778934"  # _fake_user above
    other_id = "11111111-1111-1111-1111-111111111111"
    # Seed both tenants so we can prove only the actor's slice clears.
    _LIST_CACHE.set("actor-list", {"items": [], "total": 0}, owner=actor_id)
    _LIST_CACHE.set("other-list", {"items": [], "total": 0}, owner=other_id)
    _STATS_CACHE.set("actor-stats", {"total": 0}, owner=actor_id)
    _STATS_CACHE.set("other-stats", {"total": 0}, owner=other_id)
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.post(
                "/jobs/1/action",
                json={"action": "applied"},
            )
        assert resp.status_code == 200
        # Actor's stale entries are gone — next poll reflects truth.
        actor_list_body, actor_list_hit = _LIST_CACHE.get("actor-list")
        actor_stats_body, actor_stats_hit = _STATS_CACHE.get("actor-stats")
        assert actor_list_hit is False
        assert actor_list_body is None
        assert actor_stats_hit is False
        assert actor_stats_body is None
        # Other tenant's hot pages survive — MT-515 invariant.
        _other_list_body, other_list_hit = _LIST_CACHE.get("other-list")
        _other_stats_body, other_stats_hit = _STATS_CACHE.get("other-stats")
        assert other_list_hit is True
        assert other_stats_hit is True
    finally:
        _clear_override()
        _LIST_CACHE.clear()
        _STATS_CACHE.clear()


@pytest.mark.asyncio
async def test_digest_top_k() -> None:
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.get("/jobs/digest?limit=5&hours=24&min_score=70")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        # Bound params made it to the query.
        params = session.last_params or {}
        assert params.get("limit") == 5
        assert params.get("hours") == 24
        assert params.get("min_score") == 70.0
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_digest_validates_bounds() -> None:
    """Query-param bounds protect Postgres from absurd digest scans."""
    session = _FakeSession(list_rows=[])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            resp = await client.get("/jobs/digest?hours=9999")
        assert resp.status_code == 422
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_returns_final_score() -> None:
    """MT-37: /jobs?limit=5 returns 200 + at least one row with final_score.

    Validates that the LEFT JOIN on job_scores correctly surfaces the
    per-user score column in the response payload.
    """
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?limit=5")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] >= 1
        assert len(body["items"]) >= 1
        first = body["items"][0]
        assert "final_score" in first
        assert first["final_score"] == 74.5
        # user_id must have been bound in the params (MT-37 join key).
        params = session.last_params or {}
        assert "user_id" in params
    finally:
        _clear_override()
