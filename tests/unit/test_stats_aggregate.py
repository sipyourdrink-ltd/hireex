"""Coverage for ``GET /stats/aggregate`` (T-504 storytelling endpoint).

Contracts under test:

* Response shape matches :class:`StatsAggregateResponse` end-to-end —
  ``headline``, ``week``, ``score_hist``, ``tier_over_time``, ``funnel``,
  ``conversion_trend``, ``hour_heatmap``, ``axis_distributions``,
  ``cost_trend``.
* ``window`` accepts the four StrEnum values and rejects everything else
  with a 422 before any SQL fires.
* ``score_hist`` is densified to ten bins (``"0-9"`` .. ``"90-100"``)
  even when the SQL returns a subset.
* ``axis_distributions`` always includes every axis key even when SQL
  returned no rows for one of them.
* ``cost_trend`` is ``[]`` when the telemetry column is not wired —
  guards the "optional telemetry" invariant in the ticket.
* The payload is cached per-window for 60 s (the second identical
  request returns ``cached=True`` without re-running SQL).
* ``/jobs/stats`` is untouched — fetching both endpoints back-to-back
  leaves the original JobStats shape intact.

DB interaction is mocked via a ``_FakeSession`` that dispatches on SQL
fingerprint — same shape as ``test_routes_jobs.py`` /
``test_stats_applied_today.py`` so the suite stays fast (no testcontainers).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from api.dependencies import get_db
from api.main import app
from api.routes.jobs import _FACETS_CACHE, _LIST_CACHE, _STATS_CACHE
from api.routes.stats import _STATS_AGG_CACHE


def _mapping_result(
    rows: list[dict[str, Any]],
    first: dict[str, Any] | None = None,
) -> MagicMock:
    """Return a SQLAlchemy ``Result`` stand-in yielding ``rows``.

    ``first`` overrides the head-of-list when the test needs a scalar-
    row shape that doesn't match the first iterable row (e.g. an empty
    iterable + a non-empty scalar).
    """
    mappings = MagicMock()
    mappings.all.return_value = rows
    mappings.first.return_value = (
        first if first is not None else (rows[0] if rows else None)
    )
    mappings.__iter__ = lambda _self: iter(rows)
    result = MagicMock()
    result.mappings.return_value = mappings
    result.scalar.return_value = len(rows)
    return result


class _FakeStatsSession:
    """Dispatches ``execute`` calls by SQL fingerprint for the aggregate route.

    One fake per test keeps the scenarios explicit — each override
    returns a pre-seeded row shape for a specific query.
    """

    def __init__(
        self,
        *,
        headline_row: dict[str, Any] | None = None,
        week_row: dict[str, Any] | None = None,
        score_hist_rows: list[dict[str, Any]] | None = None,
        tier_rows: list[dict[str, Any]] | None = None,
        funnel_row: dict[str, Any] | None = None,
        conv_rows: list[dict[str, Any]] | None = None,
        heatmap_rows: list[dict[str, Any]] | None = None,
        axis_rows: list[dict[str, Any]] | None = None,
        cost_column_present: bool = False,
        cost_rows: list[dict[str, Any]] | None = None,
    ) -> None:
        self._headline = headline_row or {
            "scored_today": 0,
            "worth_today": 0,
            "worth_yesterday": 0,
        }
        self._week = week_row or {"reviewed": 0, "applied": 0}
        self._score_hist = score_hist_rows or []
        self._tier = tier_rows or []
        self._funnel = funnel_row or {
            "fetched": 0,
            "deduped": 0,
            "scored": 0,
            "inbox": 0,
            "applied": 0,
            "interview": 0,
            "offer": 0,
        }
        self._conv = conv_rows or []
        self._heatmap = heatmap_rows or []
        self._axis = axis_rows or []
        self._cost_column_present = cost_column_present
        self._cost = cost_rows or []
        self.execute = AsyncMock(side_effect=self._dispatch)

    async def _dispatch(
        self,
        stmt: Any,
        _params: dict[str, Any] | None = None,
    ) -> MagicMock:
        sql = str(stmt).lower()
        # column-existence probe for cost telemetry (legacy probe path —
        # MT-511 reroutes cost trend to job_scores so the probe is gone,
        # but tests that pre-date the rewrite still inject it).
        if "information_schema.columns" in sql:
            if self._cost_column_present:
                return _mapping_result(
                    [{"column_name": "scoring_cost_usd"}],
                )
            return _mapping_result([])
        # headline: three filter counts from a single scalar
        if "worth_today" in sql and "worth_yesterday" in sql:
            return _mapping_result([], first=self._headline)
        # week summary: reviewed + applied
        if "reviewed" in sql and "applied" in sql and "user_action_ts" in sql:
            return _mapping_result([], first=self._week)
        # score histogram: width_bucket
        if "width_bucket" in sql:
            return _mapping_result(self._score_hist)
        # tier over time: daily stacked
        if "group by day" in sql and '"next"' in sql:
            return _mapping_result(self._tier)
        # conversion trend: per-day scored/applied ratio
        if "group by day" in sql and "applied" in sql and "scored" in sql:
            return _mapping_result(self._conv)
        # funnel: one scalar with seven filter counts
        if "fetched" in sql and "deduped" in sql and "inbox" in sql:
            return _mapping_result([], first=self._funnel)
        # hour heatmap: dow x hour grid
        if "extract(" in sql and "dow" in sql and "hour" in sql:
            return _mapping_result(self._heatmap)
        # axis distributions: UNION ALL of five per-axis groups
        if "union all" in sql and "role_fit" in sql:
            return _mapping_result(self._axis)
        # cost trend: per-day USD on either legacy
        # (job_listings.scoring_cost_usd) or post MT-511
        # (job_scores.cost_cents_charged) shape.
        if ("scoring_cost_usd" in sql and "sum" in sql) or (
            "cost_cents_charged" in sql and "sum" in sql
        ):
            return _mapping_result(self._cost)
        return _mapping_result([])

    async def commit(self) -> None:
        return None


def _override_db(session: _FakeStatsSession) -> None:
    async def _gen() -> Any:
        yield session

    app.dependency_overrides[get_db] = _gen


def _clear_override() -> None:
    app.dependency_overrides.pop(get_db, None)


def _fake_user(user_id: str | None = None) -> MagicMock:
    """Return a minimal User-shaped mock for the auth override.

    MT-511: ``/stats/aggregate`` requires ``CurrentUser``; conftest's
    autouse override stamps a fixed UUID so we override per-test only
    when we want to assert tenant isolation in the cache key.
    """
    import uuid

    u = MagicMock()
    u.id = uuid.UUID(user_id) if user_id else uuid.uuid4()
    u.is_admin = False
    return u


@pytest.fixture(autouse=True)
def _cache() -> Any:
    """Clear the aggregate cache between tests so 60 s TTL doesn't bleed."""
    _STATS_AGG_CACHE.clear()
    yield
    _STATS_AGG_CACHE.clear()


@pytest.mark.asyncio
async def test_stats_aggregate_returns_full_shape() -> None:
    """Happy-path: the response carries every documented field."""
    session = _FakeStatsSession(
        headline_row={
            "scored_today": 87,
            "worth_today": 14,
            "worth_yesterday": 11,
        },
        week_row={"reviewed": 62, "applied": 9},
        score_hist_rows=[{"bin": 8, "n": 3}, {"bin": 10, "n": 5}],
        tier_rows=[],
        funnel_row={
            "fetched": 820,
            "deduped": 790,
            "scored": 650,
            "inbox": 140,
            "applied": 24,
            "interview": 3,
            "offer": 1,
        },
        conv_rows=[],
        heatmap_rows=[{"dow": 2, "hour": 14, "n": 7}],
        axis_rows=[
            {"axis": "role_fit", "bucket": 9, "n": 12},
            {"axis": "stack_match", "bucket": 7, "n": 8},
        ],
        cost_column_present=False,
        cost_rows=[],
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/stats/aggregate?window=30d")
        assert resp.status_code == 200
        body = resp.json()
        assert body["window"] == "30d"
        # headline
        assert body["headline"]["worth_today"] == 14
        assert body["headline"]["delta_vs_yesterday"] == 3
        assert body["headline"]["scored_today"] == 87
        assert body["headline"]["threshold"] == 70
        # week
        assert body["week"]["reviewed"] == 62
        assert body["week"]["applied"] == 9
        assert body["week"]["conversion"] == round(9 / 62, 4)
        # score histogram densified to ten bins
        assert len(body["score_hist"]) == 10
        assert body["score_hist"][0]["bin"] == "0-9"
        assert body["score_hist"][-1]["bin"] == "90-100"
        # bin 8 -> "70-79", bin 10 -> "90-100"
        hist_by_bin = {b["bin"]: b["count"] for b in body["score_hist"]}
        assert hist_by_bin["70-79"] == 3
        assert hist_by_bin["90-100"] == 5
        # funnel steps in canonical order
        steps = [s["step"] for s in body["funnel"]]
        assert steps == [
            "Fetched",
            "Deduped",
            "Scored",
            "Inbox",
            "Applied",
            "Interview",
            "Offer",
        ]
        assert body["funnel"][0]["count"] == 820
        # heatmap cell
        assert body["hour_heatmap"][0] == {"dow": 2, "hour": 14, "count": 7}
        # axis distributions: every key is present even with no rows
        assert set(body["axis_distributions"].keys()) == {
            "role_fit",
            "stack_match",
            "ai_depth",
            "salary_potential",
            "growth",
        }
        # cost telemetry absent -> empty list, chart will render empty state
        assert body["cost_trend"] == []
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_stats_aggregate_rejects_unknown_window() -> None:
    """``window=nonsense`` 422s before SQL runs."""
    session = _FakeStatsSession()
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/stats/aggregate?window=nonsense")
        assert resp.status_code == 422
        session.execute.assert_not_called()
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_stats_aggregate_accepts_all_four_windows() -> None:
    """Each documented window value returns 200."""
    for window in ("today", "7d", "30d", "lifetime"):
        _STATS_AGG_CACHE.clear()
        session = _FakeStatsSession()
        _override_db(session)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://test",
            ) as client:
                resp = await client.get(
                    f"/stats/aggregate?window={window}",
                )
            assert resp.status_code == 200, window
            assert resp.json()["window"] == window
        finally:
            _clear_override()


@pytest.mark.asyncio
async def test_stats_aggregate_cost_trend_empty_when_column_missing() -> None:
    """``cost_trend`` stays ``[]`` on a DB without the telemetry column.

    Encodes the "Cost telemetry is optional" invariant in the ticket —
    the stats page must still render even when T-505's meter hasn't
    landed.
    """
    session = _FakeStatsSession(cost_column_present=False)
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/stats/aggregate?window=30d")
        assert resp.status_code == 200
        assert resp.json()["cost_trend"] == []
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_stats_aggregate_caches_per_window() -> None:
    """A second identical request hits the 60s TTL cache; no extra SQL fires.

    MT-511: cache is now keyed on ``(window, user_id)`` so the test
    pins a fixed user override so both reads land on the same cache
    slot.
    """
    from api.deps.auth import get_current_user

    session = _FakeStatsSession()
    _override_db(session)
    pinned_user = _fake_user("11111111-1111-1111-1111-111111111111")
    app.dependency_overrides[get_current_user] = lambda: pinned_user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            first = await client.get("/stats/aggregate?window=7d")
            call_count_after_first = session.execute.call_count
            second = await client.get("/stats/aggregate?window=7d")
        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json()["cached"] is False
        assert second.json()["cached"] is True
        # The second hit must not have run any additional SQL.
        assert session.execute.call_count == call_count_after_first
    finally:
        _clear_override()
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_stats_aggregate_does_not_break_jobs_stats() -> None:
    """Both endpoints coexist: /jobs/stats still returns the JobStats shape.

    Regression guard for the "/jobs/stats contract unchanged" invariant
    in the ticket. We route one fake session for /stats/aggregate and a
    different one for /jobs/stats to keep the SQL dispatchers distinct;
    the assertion is that the /jobs/stats response body still has the
    legacy keys (``by_bucket``, ``by_day``, ``scored_today``).
    """
    # Mount both routes against the same fake (it dispatches by SQL
    # fingerprint so either endpoint's queries resolve cleanly). Seeds
    # a valid JobStats scalar so /jobs/stats returns a 200 body.
    _LIST_CACHE.clear()
    _STATS_CACHE.clear()
    _FACETS_CACHE.clear()

    class _BothRoutesSession(_FakeStatsSession):
        """Inherits /stats/aggregate dispatch + adds /jobs/stats fingerprints."""

        def __init__(self) -> None:
            super().__init__()
            self._jobs_stats_scalar = {
                "total": 100,
                "scored": 80,
                "applied": 10,
                "skipped": 5,
                "active": 60,
                "found_today": 20,
                "scored_today": 15,
                "applied_today": 2,
                "avg_unified": 72.5,
                "avg_match": 68.0,
                "avg_role_fit": 7.5,
                "b_applied": 12,
                "b_next": 18,
                "b_maybe": 30,
                "b_skip": 40,
            }

        async def _dispatch(
            self,
            stmt: Any,
            _params: dict[str, Any] | None = None,
        ) -> MagicMock:
            sql = str(stmt).lower()
            # /jobs/stats scalar funnel query — fingerprinted by the
            # b_applied/b_next/b_maybe/b_skip bucket aliases unique to
            # that route (the new /stats/aggregate doesn't use them).
            if "b_applied" in sql and "b_maybe" in sql:
                return _mapping_result([], first=self._jobs_stats_scalar)
            if "group by day" in sql and '"next"' not in sql:
                # /jobs/stats by_day — plain day count
                return _mapping_result([])
            return await super()._dispatch(stmt, _params)

    session = _BothRoutesSession()
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            agg = await client.get("/stats/aggregate?window=30d")
            stats = await client.get("/jobs/stats")
        assert agg.status_code == 200
        assert stats.status_code == 200
        # Legacy JobStats keys intact.
        jobs_body = stats.json()
        for key in (
            "total",
            "scored",
            "applied",
            "skipped",
            "by_bucket",
            "by_day",
            "scored_today",
            "applied_today",
        ):
            assert key in jobs_body, f"/jobs/stats dropped {key}"
        assert jobs_body["by_bucket"] == {
            "applied": 12,
            "next": 18,
            "maybe": 30,
            "skip": 40,
        }
        # New aggregate keys present only on the new route.
        agg_body = agg.json()
        for key in (
            "headline",
            "week",
            "score_hist",
            "tier_over_time",
            "funnel",
            "conversion_trend",
            "hour_heatmap",
            "axis_distributions",
            "cost_trend",
        ):
            assert key in agg_body
    finally:
        _clear_override()
        _LIST_CACHE.clear()
        _STATS_CACHE.clear()
        _FACETS_CACHE.clear()


# ---------------------------------------------------------------------------
# MT-511 — per-tenant scoping + tenant-keyed cache
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stats_aggregate_threads_user_id_into_every_query() -> None:
    """Every aggregate helper must bind ``:user_id`` to the calling tenant.

    Regression for MT-511: the legacy variant queried ``job_listings``
    with no user predicate so every signed-in user saw the fleet roll-
    up. The fix routes every helper through ``job_scores`` filtered by
    ``user_id``; the test asserts the param reaches SQL.
    """
    import uuid

    from api.deps.auth import get_current_user

    captured_params: list[dict[str, Any]] = []
    fixed_user = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")

    class _CapturingSession(_FakeStatsSession):
        async def _dispatch(
            self,
            stmt: Any,
            params: dict[str, Any] | None = None,
        ) -> MagicMock:
            if params:
                captured_params.append(dict(params))
            return await super()._dispatch(stmt, params)

    session = _CapturingSession()
    _override_db(session)
    app.dependency_overrides[get_current_user] = lambda: _fake_user(
        str(fixed_user),
    )
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/stats/aggregate?window=30d")
        assert resp.status_code == 200
        # At least the headline / week / score-hist / funnel / heatmap /
        # axis / cost queries must have stamped the user_id param.
        user_bound = sum(
            1 for p in captured_params if p.get("user_id") == str(fixed_user)
        )
        assert user_bound >= 5, (
            f"MT-511 regression: only {user_bound} aggregate queries "
            f"bound user_id. Without the binding, the response leaks "
            f"every other tenant's activity."
        )
    finally:
        _clear_override()
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_stats_aggregate_cache_isolates_tenants() -> None:
    """Tenant A's payload must not be returned to tenant B from the cache.

    Regression for MT-511: the cache key only encoded ``window`` so the
    first user's payload poisoned every subsequent tenant's read until
    the 60 s TTL expired.
    """

    from api.deps.auth import get_current_user

    user_a = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    user_b = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"

    session_a = _FakeStatsSession(
        headline_row={
            "scored_today": 50,
            "worth_today": 7,
            "worth_yesterday": 3,
        },
    )
    session_b = _FakeStatsSession(
        headline_row={
            "scored_today": 5,
            "worth_today": 1,
            "worth_yesterday": 0,
        },
    )

    transport = httpx.ASGITransport(app=app)
    try:
        # User A's request — populates cache under (window, user_a).
        _override_db(session_a)
        app.dependency_overrides[get_current_user] = lambda: _fake_user(
            user_a,
        )
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp_a = await client.get("/stats/aggregate?window=30d")
        assert resp_a.status_code == 200
        body_a = resp_a.json()
        assert body_a["headline"]["worth_today"] == 7

        # User B's request — must fan out fresh queries against
        # session_b, NOT replay the cached payload.
        _override_db(session_b)
        app.dependency_overrides[get_current_user] = lambda: _fake_user(
            user_b,
        )
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp_b = await client.get("/stats/aggregate?window=30d")
        assert resp_b.status_code == 200
        body_b = resp_b.json()
        # Must be tenant B's value, not the cached A value.
        assert body_b["headline"]["worth_today"] == 1, (
            "MT-511 regression: tenant A's stats payload poisoned "
            "tenant B's cached read."
        )
        assert body_b["cached"] is False
    finally:
        _clear_override()
        app.dependency_overrides.pop(get_current_user, None)
