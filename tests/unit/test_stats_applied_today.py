"""Coverage for the ``applied_today`` KPI on ``GET /jobs/stats``.

Contract under test:

- ``applied_today`` counts rows where ``user_action = 'applied'`` and
  ``user_action_ts::date = today (UTC)``.
- Archived rows are excluded (``is_archived = FALSE``).
- The value reaches the Pydantic ``JobStats`` response under the same
  key and survives a round-trip through the route serializer.

The route wires the SELECT column into a single scalar query, so this
test asserts on the shape of ``row.get("applied_today")`` propagation
rather than on raw SQL — the ``_FakeSession`` pattern from
``test_routes_jobs.py`` keeps the suite fast (no docker Postgres).

The "3 applied-today, one yesterday, one archived-today" scenario the
ticket spells out is encoded as a pre-counted scalar: upstream SQL does
the ``DATE(user_action_ts) = CURRENT_DATE AND is_archived = FALSE``
filtering, so the dict we seed represents "the DB already dropped the
yesterday + archived rows" — ``applied_today == 2``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from api.dependencies import get_db
from api.main import app
from api.routes.jobs import _FACETS_CACHE, _LIST_CACHE, _STATS_CACHE


def _mapping_result(rows: list[dict[str, Any]]) -> MagicMock:
    """Return a fake SQLAlchemy ``Result`` that yields ``rows``."""
    mappings = MagicMock()
    mappings.all.return_value = rows
    mappings.first.return_value = rows[0] if rows else None
    mappings.__iter__ = lambda _self: iter(rows)
    result = MagicMock()
    result.mappings.return_value = mappings
    result.scalar.return_value = len(rows)
    result.rowcount = 0
    return result


class _FakeSession:
    """Minimal ``AsyncSession`` stand-in for the stats endpoint.

    Routes ``execute`` based on the SQL fingerprint. The scalar funnel
    query carries ``applied_today`` through ``stats_scalar_row``; the
    by-day aggregate is empty because this test only asserts on KPI
    counters, not on the 14-day recency series.
    """

    def __init__(self, *, stats_scalar_row: dict[str, Any]) -> None:
        self._stats_scalar_row = stats_scalar_row
        self.execute = AsyncMock(side_effect=self._execute)

    async def _execute(
        self,
        stmt: Any,
        _params: dict[str, Any] | None = None,
    ) -> MagicMock:
        sql = str(stmt).lower()
        # by-day aggregate
        if "group by day" in sql:
            return _mapping_result([])
        # scalar funnel query (contains COUNT(*) FILTER clauses)
        if "count(*) filter" in sql:
            result = MagicMock()
            result.mappings.return_value.first.return_value = self._stats_scalar_row
            return result
        return _mapping_result([])

    async def commit(self) -> None:
        return None


def _override_db(session: _FakeSession) -> None:
    async def _gen() -> Any:
        yield session

    app.dependency_overrides[get_db] = _gen


def _clear_override() -> None:
    app.dependency_overrides.pop(get_db, None)


def _clear_caches() -> None:
    _LIST_CACHE.clear()
    _STATS_CACHE.clear()
    _FACETS_CACHE.clear()


@pytest.fixture(autouse=True)
def _caches() -> None:
    _clear_caches()
    yield
    _clear_caches()


def _scalar_row(applied_today: int) -> dict[str, Any]:
    """Canonical funnel-row with a configurable ``applied_today`` count."""
    return {
        "total": 4,
        "scored": 0,
        "applied": 3,  # lifetime (two today + one yesterday)
        "skipped": 0,
        "active": 0,
        "found_today": 0,
        "scored_today": 0,
        "applied_today": applied_today,
        "avg_unified": None,
        "avg_match": None,
        "avg_role_fit": None,
        "b_applied": 0,
        "b_next": 0,
        "b_maybe": 0,
        "b_skip": 0,
    }


@pytest.mark.asyncio
async def test_stats_exposes_applied_today() -> None:
    """``applied_today`` round-trips from SQL scalar to response body.

    Scenario: two rows applied today (UTC), one applied yesterday, one
    archived-applied-today. The DB-side ``DATE(... AT TIME ZONE 'UTC')
    = CURRENT_DATE AND is_archived = FALSE`` predicate narrows the four
    to two before aggregation; the JSON response must echo that 2.
    """
    session = _FakeSession(stats_scalar_row=_scalar_row(applied_today=2))
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs/stats")
        assert resp.status_code == 200
        body = resp.json()
        assert "applied_today" in body
        assert body["applied_today"] == 2
        # Lifetime applied is unchanged by the swap — both KPIs coexist.
        assert body["applied"] == 3
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_stats_applied_today_defaults_to_zero_when_absent() -> None:
    """A missing ``applied_today`` column falls back to 0, not an error.

    Guards against a rollback scenario where the route runs ahead of the
    SELECT update: the Pydantic default must absorb the gap so the
    dashboard doesn't 500 during the deploy window.
    """
    row = _scalar_row(applied_today=0)
    row.pop("applied_today")
    session = _FakeSession(stats_scalar_row=row)
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs/stats")
        assert resp.status_code == 200
        assert resp.json()["applied_today"] == 0
    finally:
        _clear_override()
