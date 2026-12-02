"""Coverage for the new /jobs filter params, stats propagation, and facets.

The existing ``test_api_jobs.py`` exercises the pre-overhaul surface
(happy list, sort whitelist, mark_action, digest). This file targets the
ticket 2026-04-22-jobs-table-overhaul deliverables:

- per-param filter wiring (``max_score``, ``work_type_in``,
  ``posted_after``, ``company_in``, ``is_archived`` + ``include_archived``)
- the /jobs/facets endpoint shape
- /jobs/stats honoring filter params (specifically ``remote_only``)
- the archive/unarchive endpoints from A7
- sort whitelist regression for the T1 additions

DB interaction is mocked the same way as ``test_api_jobs.py`` — an
``AsyncSession``-shaped fake whose ``execute`` returns pre-seeded row
mappings and captures the last bound param set so we can assert
parameters reached SQL safely.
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
    # No impersonation: a bare MagicMock would auto-create a truthy
    # ``_real_user`` and let ``require_admin`` treat it as an admin actor.
    u._real_user = None
    return u


# ---------------------------------------------------------------------------
# Fake AsyncSession plumbing
# ---------------------------------------------------------------------------


def _mapping_result(rows: list[dict[str, Any]]) -> MagicMock:
    """Return a fake SQLAlchemy ``Result`` that yields ``rows``."""
    mappings = MagicMock()
    mappings.all.return_value = rows
    mappings.first.return_value = rows[0] if rows else None
    mappings.__iter__ = lambda self: iter(rows)
    result = MagicMock()
    result.mappings.return_value = mappings
    result.scalar.return_value = len(rows)
    result.rowcount = 1
    return result


class _FakeSession:
    """Minimal ``AsyncSession`` stand-in used across the tests below.

    ``execute`` is routed based on the SQL text. List/stat queries share
    the same row fixture since the tests assert on params / status codes
    rather than the row payload.
    """

    def __init__(
        self,
        *,
        list_rows: list[dict[str, Any]] | None = None,
        facet_work_type: list[dict[str, Any]] | None = None,
        facet_company: list[dict[str, Any]] | None = None,
        facet_country: list[dict[str, Any]] | None = None,
        facet_action: list[dict[str, Any]] | None = None,
        stats_scalar_row: dict[str, Any] | None = None,
        stats_day_rows: list[dict[str, Any]] | None = None,
    ) -> None:
        self._list_rows = list_rows or []
        self._facet_work_type = facet_work_type or []
        self._facet_company = facet_company or []
        self._facet_country = facet_country or []
        self._facet_action = facet_action or []
        self._stats_scalar_row = stats_scalar_row or {
            "total": len(self._list_rows),
            "scored": 0,
            "applied": 0,
            "skipped": 0,
            "b_applied": 0,
            "b_next": 0,
            "b_maybe": 0,
            "b_skip": 0,
        }
        self._stats_day_rows = stats_day_rows or []
        self.committed = False
        self.last_params: dict[str, Any] | None = None
        self.seen_sqls: list[str] = []
        self.execute = AsyncMock(side_effect=self._execute)

    async def _execute(
        self,
        stmt: Any,
        params: dict[str, Any] | None = None,
    ) -> MagicMock:
        self.last_params = params or {}
        sql = str(stmt).lower()
        self.seen_sqls.append(sql)
        # Facet queries are distinguished by their GROUP BY column.
        if "group by wt" in sql:
            return _mapping_result(self._facet_work_type)
        if "group by jl.company_title" in sql:
            return _mapping_result(self._facet_company)
        if "group by name" in sql and "role_location" in sql:
            return _mapping_result(self._facet_country)
        if "group by action" in sql:
            return _mapping_result(self._facet_action)
        if "group by day" in sql:
            return _mapping_result(self._stats_day_rows)
        # Stats scalar funnel query — now uses js.user_action after MT-37 join.
        if (
            "count(*) filter (where js.user_action" in sql
            or "select count(*) from job_scores" in sql
        ):
            result = MagicMock()
            result.mappings.return_value.first.return_value = self._stats_scalar_row
            return result
        if "count(*)" in sql and "from job_listings" in sql and "group by" not in sql:
            r = MagicMock()
            r.scalar.return_value = len(self._list_rows)
            return r
        if "update job_listings" in sql:
            r = MagicMock()
            r.rowcount = 1 if params and params.get("id") == 1 else 0
            return r
        # MT-510 / MT-600: mark_action / archive paths probe
        # job_listings first then UPSERT into job_scores. The probe
        # returns a single row for id=1, missing for everything else
        # (drives the 404 path). Routes call ``.scalar()`` directly.
        if "select 1 from job_listings" in sql:
            r = MagicMock()
            if params and params.get("id") == 1:
                r.first.return_value = (1,)
                r.scalar.return_value = 1
            else:
                r.first.return_value = None
                r.scalar.return_value = None
            return r
        # MT-600: bulk paths probe `SELECT id FROM job_listings WHERE
        # id = ANY(:ids)` to drop ids the caller cannot see; echo back
        # whatever was requested so the bulk UPSERT exercises the
        # full id list.
        if "select id from job_listings" in sql:
            ids = (params or {}).get("ids") or []
            return _mapping_result([{"id": int(i)} for i in ids])
        if "insert into job_scores" in sql:
            r = MagicMock()
            r.rowcount = 1
            return r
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


_JOB_ROW: dict[str, Any] = {
    "id": 1,
    "role_title": "Forward Deployed Engineer",
    "company_title": "Anthropic",
    "role_location": "London, United Kingdom",
    "work_type": "remote",
    "salary": "GBP 140000-255000",
    "url": "https://example.com/job/1",
    "source": "linkedin",
    "posting_date": datetime(2026, 4, 20, tzinfo=UTC),
    "match_score": 93,
    "penalty_score": 10,
    "risk_score": 15,
    "friction_score": 20,
    "final_score": 88.0,
    "role_fit": 10,
    "stack_match": 10,
    "ai_depth": 10,
    "salary_potential": 9,
    "growth": 9,
    "reasoning": "Strong remote FDE match.",
    "tailoring_hint": "lead with your strongest project",
    "user_action": None,
    "user_action_ts": None,
    "user_action_reason": None,
    "is_archived": False,
    "duplicate_of": None,
    "semantic_sim": None,
    "score_reused_from": None,
}


def _clear_caches() -> None:
    """Drop all three module caches so each test starts from a clean slate."""
    from api.routes.jobs import _FACETS_CACHE, _LIST_CACHE, _STATS_CACHE

    _LIST_CACHE.clear()
    _STATS_CACHE.clear()
    _FACETS_CACHE.clear()


@pytest.fixture(autouse=True)
def _caches() -> None:
    _clear_caches()
    yield
    _clear_caches()


# ---------------------------------------------------------------------------
# Filter params (one per new knob)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_jobs_max_score_bounds_passed_to_sql() -> None:
    """``max_score`` binds as ``:max_score`` and narrows the result set."""
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?min_score=10&max_score=90")
        assert resp.status_code == 200
        params = session.last_params or {}
        assert params.get("min_score") == 10.0
        assert params.get("max_score") == 90.0
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_max_score_rejects_out_of_range() -> None:
    """``max_score`` above 100 is rejected by FastAPI's ``le`` bound."""
    session = _FakeSession()
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?max_score=150")
        assert resp.status_code == 422
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_work_type_in_passes_lowercase_list() -> None:
    """Uppercase ``REMOTE,HYBRID`` normalizes to lowercase array bind."""
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?work_type_in=REMOTE,HYBRID")
        assert resp.status_code == 200
        params = session.last_params or {}
        assert params.get("work_types") == ["remote", "hybrid"]
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_work_type_in_rejects_unknown_value() -> None:
    """Unknown tokens 400 out before any SQL runs."""
    session = _FakeSession()
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?work_type_in=REMOTE,FLEX")
        assert resp.status_code == 400
        assert "FLEX" in resp.json()["detail"]
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_posted_after_binds_datetime() -> None:
    """ISO-8601 ``posted_after`` reaches SQL as a bound datetime."""
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?posted_after=2026-04-01T00:00:00Z")
        assert resp.status_code == 200
        params = session.last_params or {}
        assert isinstance(params.get("posted_after"), datetime)
        assert params["posted_after"].year == 2026
        assert params["posted_after"].month == 4
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_company_in_lowercases_tokens() -> None:
    """Company names arrive lower-cased for ``LOWER(company_title)`` match."""
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?company_in=Anthropic,OpenAI")
        assert resp.status_code == 200
        params = session.last_params or {}
        assert params.get("companies_lower") == ["anthropic", "openai"]
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_hides_archived_by_default() -> None:
    """Default list must not show archived rows.

    MT-510: archive is per-user, so the predicate combines the global
    ``jl.is_archived`` flag with the per-user ``js.is_archived``
    overlay via ``COALESCE(js.is_archived, FALSE) OR jl.is_archived``.
    """
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs")
        assert resp.status_code == 200
        # The last executed SQL is the COUNT(*) total query — it must
        # still carry the effective-archived = FALSE predicate.
        last_sql = session.seen_sqls[-1]
        assert "(coalesce(js.is_archived, false) or jl.is_archived) = false" in last_sql
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_include_archived_returns_both() -> None:
    """``include_archived=true`` drops the default is_archived filter."""
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?include_archived=true")
        assert resp.status_code == 200
        # ``is_archived`` appears as a projected column in the SELECT list
        # regardless of filters — we care about the WHERE predicate only.
        # MT-510: the effective-archived expression carries an OR over
        # the per-user pivot; checking the literal predicate substring
        # captures both shapes.
        assert all(
            "(coalesce(js.is_archived, false) or jl.is_archived) = false" not in sql
            and "(coalesce(js.is_archived, false) or jl.is_archived) = true" not in sql
            for sql in session.seen_sqls
        )
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_is_archived_true_filters_in() -> None:
    """``is_archived=true`` narrows to archived rows only.

    MT-510: combined per-user + global predicate.
    """
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?is_archived=true")
        assert resp.status_code == 200
        assert any(
            "(coalesce(js.is_archived, false) or jl.is_archived) = true" in sql
            for sql in session.seen_sqls
        )
    finally:
        _clear_override()


# ---------------------------------------------------------------------------
# Facets
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_facets_shape() -> None:
    """``/jobs/facets`` returns the dense work_type map + top-N lists."""
    session = _FakeSession(
        facet_work_type=[
            {"wt": "remote", "n": 7},
            {"wt": "hybrid", "n": 3},
        ],
        facet_company=[
            {"name": "Anthropic", "n": 5},
            {"name": "OpenAI", "n": 2},
        ],
        facet_country=[
            {"name": "United Kingdom", "n": 4},
            {"name": "Germany", "n": 1},
        ],
        facet_action=[
            {"action": "applied", "n": 2},
            {"action": "none", "n": 8},
        ],
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs/facets")
        assert resp.status_code == 200
        body = resp.json()
        # Dense work_type map contains every enum value (zeros for absent).
        assert set(body["work_type"].keys()) == {
            "remote",
            "hybrid",
            "onsite",
            "unknown",
        }
        assert body["work_type"]["remote"] == 7
        assert body["work_type"]["hybrid"] == 3
        assert body["work_type"]["onsite"] == 0
        # Top-N company / country lists.
        assert body["company"][0] == {"name": "Anthropic", "count": 5}
        assert body["country"][0] == {"name": "United Kingdom", "count": 4}
        # Dense action map.
        assert body["action"]["applied"] == 2
        assert body["action"]["none"] == 8
        assert body["action"]["interview"] == 0
        assert body["action"]["offer"] == 0
    finally:
        _clear_override()


# ---------------------------------------------------------------------------
# Stats filter propagation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stats_honors_remote_only() -> None:
    """``/jobs/stats?remote_only=true`` pushes the remote predicate into SQL."""
    session = _FakeSession(
        list_rows=[_JOB_ROW],
        stats_scalar_row={
            "total": 1,
            "scored": 1,
            "applied": 0,
            "skipped": 0,
            "b_applied": 0,
            "b_next": 1,
            "b_maybe": 0,
            "b_skip": 0,
        },
    )
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs/stats?remote_only=true")
        assert resp.status_code == 200
        # Both the scalar and the by_day queries must carry the remote-only
        # predicate. We check the scalar query — it runs first.
        assert any(
            "lower(coalesce(jl.work_type::text,'')) like '%remote%'" in sql
            for sql in session.seen_sqls
        )
    finally:
        _clear_override()


# ---------------------------------------------------------------------------
# Archive endpoints (A7)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_archive_job_ok() -> None:
    """``POST /jobs/1/archive`` flips is_archived and commits."""
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post("/jobs/1/archive")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["is_archived"] == "true"
        assert session.committed is True
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_unarchive_job_404_when_missing() -> None:
    """404 when no row matches the supplied id."""
    session = _FakeSession(list_rows=[])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post("/jobs/999/unarchive")
        assert resp.status_code == 404
    finally:
        _clear_override()


# ---------------------------------------------------------------------------
# Sort whitelist regression (T1)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sort_by_salary_max_accepted() -> None:
    """``sort=-salary_max`` is whitelisted after T1."""
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?sort=-salary_max")
        assert resp.status_code == 200
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_sort_by_role_description_still_rejected() -> None:
    """TEXT columns stay off the whitelist to protect the query plan."""
    session = _FakeSession()
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?sort=-role_description")
        assert resp.status_code == 400
    finally:
        _clear_override()


# ---------------------------------------------------------------------------
# MT-952 — score_list ordering regression (deterministic tiebreaker)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_score_list_ordering_appends_posting_date_tiebreaker() -> None:
    """Ties on the user-chosen sort key resolve to ``posting_date DESC``.

    Pre-fix the SELECT ran ``ORDER BY <user_key> NULLS LAST`` with no
    secondary key, so when many rows shared the same ``unified_score``
    (the default sort) Postgres returned them in heap-order — typically
    surfacing the OLDEST rows. Production symptom (MT-952): dana's
    ``/score`` rendered 6-14 d-old listings at the top while fresh roles
    sat below the fold. The fix appends ``jl.posting_date DESC NULLS
    LAST, jl.id DESC`` after the user-chosen key, keeping the primary
    sort intact and breaking ties freshest-first.
    """
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?sort=-final_score")
        assert resp.status_code == 200
        # The list query is the only SQL with both ``LIMIT`` and ``OFFSET``;
        # facet/stats queries don't paginate. Pick it explicitly.
        list_sqls = [s for s in session.seen_sqls if "limit :limit" in s]
        assert list_sqls, "list query never reached SQL"
        sql = list_sqls[0]
        # Primary key: js.unified_score DESC (the API alias ``final_score``).
        # Tiebreaker: jl.posting_date DESC NULLS LAST, jl.id DESC.
        assert "order by js.unified_score desc nulls last" in sql
        assert "jl.posting_date desc nulls last" in sql
        assert "jl.id desc" in sql
        # Tiebreaker MUST come AFTER the user-chosen key — otherwise
        # we'd silently override the caller's sort intent.
        unified_idx = sql.index("js.unified_score desc nulls last")
        posting_idx = sql.index("jl.posting_date desc nulls last")
        assert unified_idx < posting_idx
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_score_list_ordering_skips_redundant_posting_date_tiebreak() -> None:
    """Sorting by ``posting_date`` keeps only ``id DESC`` as tiebreaker.

    Re-emitting ``posting_date`` after ``posting_date`` would be a no-op
    that planners can collapse — but it's noise, and the explicit ``id``
    tiebreaker is enough to keep the order deterministic when two
    listings share the same posting timestamp.
    """
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?sort=-posting_date")
        assert resp.status_code == 200
        list_sqls = [s for s in session.seen_sqls if "limit :limit" in s]
        assert list_sqls
        sql = list_sqls[0]
        # ``posting_date`` is the user key; the tiebreaker should NOT
        # repeat it but MUST still pin id for determinism.
        assert "order by jl.posting_date desc nulls last" in sql
        assert sql.count("jl.posting_date desc nulls last") == 1
        assert "jl.id desc" in sql
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_score_list_ordering_skips_tiebreak_when_sorting_by_id() -> None:
    """Sorting by id is already total — no tiebreaker needed."""
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?sort=-id")
        assert resp.status_code == 200
        list_sqls = [s for s in session.seen_sqls if "limit :limit" in s]
        assert list_sqls
        sql = list_sqls[0]
        assert "order by jl.id desc nulls last" in sql
        # No spurious ``jl.posting_date`` tiebreaker for the id sort.
        assert "jl.posting_date desc nulls last" not in sql
    finally:
        _clear_override()


# ---------------------------------------------------------------------------
# MT-510 — mutation handlers UPSERT into job_scores (per-user)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mark_action_upserts_into_job_scores_not_job_listings() -> None:
    """``POST /jobs/{id}/action`` writes to ``job_scores``, not ``job_listings``.

    Regression for MT-510: the legacy ``UPDATE job_listings`` overwrote
    every other tenant's triage state on the SHARED corpus row. The fix
    re-routes writes to the per-(user, job) ``job_scores`` pivot. The
    test confirms an INSERT … ON CONFLICT lands and that NO bare
    UPDATE/INSERT against ``job_listings`` happens (other than the
    existence probe).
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
                json={"action": "applied", "reason": None},
            )
        assert resp.status_code == 200
        # Per-(user, job) UPSERT must reach SQL.
        assert any("insert into job_scores" in sql for sql in session.seen_sqls)
        # The legacy global UPDATE on the shared corpus row must NOT.
        assert not any(
            "update job_listings" in sql and "user_action" in sql
            for sql in session.seen_sqls
        ), "MT-510 regression: writes still hit the shared job_listings row"
        assert session.committed is True
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_archive_job_upserts_into_job_scores() -> None:
    """``POST /jobs/{id}/archive`` flips the per-user ``js.is_archived`` flag.

    Regression for MT-510: the legacy ``UPDATE job_listings SET
    is_archived=TRUE`` hid jobs fleet-wide; the fix scopes the archive
    to ``(current_user, job_id)`` on ``job_scores``.
    """
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post("/jobs/1/archive")
        assert resp.status_code == 200
        assert resp.json()["is_archived"] == "true"
        assert any(
            "insert into job_scores" in sql and "is_archived" in sql
            for sql in session.seen_sqls
        )
        # Cross-tenant guard: the shared job_listings row must not be
        # mutated by a non-admin archive call.
        assert not any(
            "update job_listings" in sql and "is_archived" in sql
            for sql in session.seen_sqls
        ), "MT-510 regression: archive still mutates shared job_listings row"
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_bulk_action_writes_to_job_scores_per_user() -> None:
    """``POST /jobs/bulk/action`` UPSERTs into ``job_scores`` per caller.

    Regression for MT-600: the legacy ``UPDATE job_listings SET
    user_action=...`` stamped every other tenant's row in one call.
    The fix routes the write through the per-(user, job) pivot so a
    bulk-mark by UserA cannot game UserB's funnel KPIs.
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
                json={"ids": [1, 2, 3], "action": "applied"},
            )
        assert resp.status_code == 200
        assert any(
            "insert into job_scores" in sql and "user_action" in sql
            for sql in session.seen_sqls
        ), "bulk_action did not UPSERT into job_scores"
        assert not any(
            "update job_listings" in sql and "user_action" in sql
            for sql in session.seen_sqls
        ), "MT-600 regression: bulk_action still writes to shared row"
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_bulk_archive_writes_to_job_scores_per_user() -> None:
    """``POST /jobs/bulk/archive`` UPSERTs ``js.is_archived`` per caller.

    Regression for MT-600: the legacy ``UPDATE job_listings SET
    is_archived=TRUE`` archived rows fleet-wide. The fix scopes the
    flip to ``(current_user, job_id)`` so a free-tier user cannot
    wipe a Pro user's queue with one POST.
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
                "/jobs/bulk/archive",
                json={"ids": [1, 2]},
            )
        assert resp.status_code == 200
        assert any(
            "insert into job_scores" in sql and "is_archived" in sql
            for sql in session.seen_sqls
        ), "bulk_archive did not UPSERT into job_scores"
        assert not any(
            "update job_listings" in sql and "is_archived" in sql
            for sql in session.seen_sqls
        ), "MT-600 regression: bulk_archive still writes to shared row"
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_q_escapes_ilike_wildcards() -> None:
    """MT-608: ``%`` / ``_`` / ``\\`` in ``q`` are escaped before ILIKE.

    The legacy path forwarded user input verbatim into the pattern,
    so a paste of ``100%`` matched every row and ``__`` triggered a
    seq-scan over every position in long text columns.
    """
    session = _FakeSession(list_rows=[_JOB_ROW])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/jobs?q=100%25_match")
        assert resp.status_code == 200
        # The pattern reaching SQL must escape ``%`` and ``_`` and use
        # ``ESCAPE '\\'`` — the bind value carries the escaped literals.
        assert (session.last_params or {}).get("q_pat") == "%100\\%\\_match%"
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_list_jobs_q_rejects_oversized() -> None:
    """MT-608: ``q`` capped at 128 chars to bound the ILIKE seq-scan."""
    session = _FakeSession(list_rows=[])
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/jobs?q={'a' * 129}")
        assert resp.status_code == 422
    finally:
        _clear_override()


@pytest.mark.asyncio
async def test_blacklist_company_requires_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``POST /jobs/{id}/blacklist-company`` is admin-gated post-MT-510.

    A free-tier caller could otherwise poison ``settings.toml`` and
    archive every paid tenant's results for that company.
    """
    # Keep the test hermetic: if the gate ever regresses, the route must
    # not write the job's company into the real ``config/settings.toml``.
    from core.filters import stoplists as _stoplists

    writes: list[str] = []
    monkeypatch.setattr(
        _stoplists.Stoplists,
        "add_company",
        staticmethod(lambda company, settings_path="": writes.append(company) or True),
    )
    session = _FakeSession(list_rows=[_JOB_ROW])
    # Default override returns is_admin=False — see _fake_user above.
    _override_db(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post("/jobs/1/blacklist-company")
        assert resp.status_code == 403, (
            "MT-510 regression: non-admin caller can still poison the "
            "global company blacklist."
        )
        assert resp.json() == {"detail": "Admin only."}
        assert writes == [], "non-admin request reached the stoplist write"
    finally:
        _clear_override()


def _admin_user() -> MagicMock:
    """Admin User-shaped mock: passes ``require_admin`` and carries an email.

    MT-585 added an ``admin_audit`` insert keyed on the resolved actor
    email; the unit-test fixture must therefore expose ``email`` so the
    audit writer's NOT-NULL fallback (``<unknown>``) doesn't mask a
    regression that drops the actor from the row.
    """
    u = MagicMock()
    u.id = uuid.UUID("8b23d90e-3e15-48fa-997c-fa23f5778934")
    u.is_admin = True
    u.is_ultra_admin = False
    u.email = "admin@example.com"
    u._real_user = None
    return u


@pytest.mark.asyncio
async def test_blacklist_company_scopes_archive_to_caller(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    """MT-585: blacklist UPSERTs ``job_scores`` per caller; no global UPDATE.

    Pre-fix the route ``UPDATE job_listings SET is_archived=TRUE`` for
    every row of the company — leaking the calling admin's intent into
    every other tenant's view. The fix moves the retroactive archive
    onto ``job_scores`` scoped to the admin's user_id, leaves
    ``job_listings`` untouched, and writes an ``admin_audit`` row inside
    the same transaction so the GDPR/finance audit trail survives.
    """
    # Re-route the TOML write to ``tmp_path`` so the test never touches
    # the real ``config/settings.toml`` and the assertion is hermetic.
    # The route imports ``Stoplists`` lazily so monkeypatching the
    # class attribute reaches the route's call site at request time.
    from core.filters import stoplists as _stoplists

    settings_file = tmp_path / "settings.toml"
    monkeypatch.setattr(
        _stoplists.Stoplists,
        "add_company",
        staticmethod(
            lambda company, settings_path=str(settings_file): True,
        ),
    )

    session = _FakeSession(list_rows=[_JOB_ROW])
    # MT-585: admin actor — ``require_admin`` lets the route through.
    app.dependency_overrides[get_current_user] = _admin_user

    async def _gen():  # type: ignore[no-untyped-def]
        yield session

    app.dependency_overrides[get_db] = _gen
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post("/jobs/1/blacklist-company")
        assert resp.status_code == 200, resp.text
        seen = "\n".join(session.seen_sqls)
        # MT-585: per-user UPSERT into job_scores must reach SQL.
        assert any(
            "insert into job_scores" in sql
            and "is_archived" in sql
            and "company_title" in sql
            for sql in session.seen_sqls
        ), f"MT-585: blacklist did not UPSERT into job_scores per-user.\nsaw:\n{seen}"
        # MT-585: the global UPDATE on the shared job_listings row is
        # the bug — it must NOT happen.
        assert not any(
            "update job_listings" in sql and "is_archived" in sql
            for sql in session.seen_sqls
        ), (
            "MT-585 regression: blacklist still mutates shared "
            "job_listings.is_archived (cross-tenant leak)."
        )
        # MT-585 acceptance: an admin_audit row is appended.
        assert any("insert into admin_audit" in sql for sql in session.seen_sqls), (
            "MT-585: admin_audit row missing from blacklist transaction."
        )
    finally:
        _clear_override()
