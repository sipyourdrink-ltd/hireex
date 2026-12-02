"""MT-806 — ``/admin/jobs/*`` browse + per-row score breakdown.

Two contract guarantees pinned by this suite:

* ``GET /admin/jobs/browse`` is admin-gated (the outer
  ``Depends(require_admin)`` 403s any non-admin); admins receive the
  paginated job listings + aggregated score stats.
* ``GET /admin/jobs/{id}/scores`` returns the per-user score breakdown
  for a single ``job_listings`` row, ordered by ``unified_score DESC``.

The route is a thin SQL wrapper, so the suite drives a stub
``AsyncSession`` that pattern-matches the SQL fragments emitted by the
route and returns deterministic fake rows. Mirrors the harness shape
used in :mod:`tests.integration.test_admin_users_pagination_search` so
the two admin surfaces stay calibrated against the same fake-session
contract.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows or []

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)

    def first(self) -> Any:
        if not self._rows:
            return None
        row = self._rows[0]
        # The route's head probe reads positional indices.
        return tuple(row.get(k) for k in ("id", "role_title", "company_title"))

    def scalar_one_or_none(self) -> Any:
        return None


class _FakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _JobsFakeSession:
    """Pattern-matches the SQL the route emits and returns fake rows.

    Captures every ``execute`` call's bound params so individual tests
    can assert on filter / pagination semantics without hitting Postgres.
    """

    def __init__(
        self,
        *,
        jobs_rows: list[dict[str, Any]] | None = None,
        score_rows: list[dict[str, Any]] | None = None,
        head_row: dict[str, Any] | None = None,
    ) -> None:
        self.jobs_rows = jobs_rows or []
        self.score_rows = score_rows or []
        self.head_row = head_row
        self.calls: list[dict[str, Any]] = []
        self.audit_rows: list[dict[str, Any]] = []

    async def execute(self, stmt: Any, *args: Any, **kwargs: Any) -> _FakeResult:
        sql = str(stmt)
        # The route uses ``session.execute(text(sql), {bind: ...})`` so
        # the runtime params come in as the first positional arg, NOT
        # via ``stmt.compile().params``. Audit-row INSERTs use
        # ``.bindparams`` so those land on ``compile().params``.
        runtime_params: dict[str, Any] = {}
        if args and isinstance(args[0], dict):
            runtime_params = dict(args[0])
        compile_params = dict(stmt.compile().params) if hasattr(stmt, "compile") else {}
        params = {**compile_params, **runtime_params}
        self.calls.append({"sql": sql, "params": dict(params)})
        if "FROM job_listings jl" in sql and "LATERAL" in sql:
            # /browse main SELECT
            offset = int(params.get("off") or 0)
            limit = int(params.get("lim") or 50)
            page = self.jobs_rows[offset : offset + limit]
            return _FakeResult(page)
        if "SELECT id, role_title, company_title FROM job_listings" in sql:
            # /scores head probe
            return _FakeResult([self.head_row] if self.head_row else [])
        if "FROM job_scores js" in sql and "JOIN users u" in sql:
            return _FakeResult(self.score_rows)
        if "INSERT INTO admin_audit" in sql:
            self.audit_rows.append(dict(params))
            return _FakeResult([])
        return _FakeResult([])

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


def _admin_user() -> User:
    return User(
        id=uuid4(),
        email="admin@hireex.ai",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )


def _build_app(session: _JobsFakeSession, user: User) -> FastAPI:
    app = FastAPI()
    app.include_router(build_admin_router())

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test"
        s.admin.ultra_admins = ["admin@hireex.ai"]
        s.resend.api_key = ""
        return s

    async def _db_override() -> AsyncIterator[Any]:
        yield session

    app.dependency_overrides[get_settings] = _settings_override
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[require_admin] = lambda: user
    app.dependency_overrides[require_ultra_admin] = lambda: user
    return app


def _job_row(jid: int, **overrides: Any) -> dict[str, Any]:
    base = {
        "id": jid,
        "uuid": str(uuid4()),
        "source": "linkedin",
        "external_id": f"ext-{jid}",
        "role_title": f"Role {jid}",
        "company_title": f"Co {jid}",
        "role_location": "Remote",
        "work_type": "remote",
        "job_posting_url": f"https://example.com/{jid}",
        "posting_date": datetime(2026, 4, 1, tzinfo=UTC),
        "collection_date": datetime(2026, 4, 30, tzinfo=UTC),
        "application_status": "not_applied",
        "scored_users": 2,
        "avg_unified_score": 75.5,
        "max_unified_score": 88.0,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# /browse — happy path + filter contract
# ---------------------------------------------------------------------------


def test_admin_jobs_browse_returns_paginated_jobs() -> None:
    """200 with a filled page + ``has_more=False`` when page < limit."""
    rows = [_job_row(i) for i in range(3)]
    session = _JobsFakeSession(jobs_rows=rows)
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/jobs/browse?limit=50")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["jobs"]) == 3
    assert body["limit"] == 50
    assert body["offset"] == 0
    assert body["has_more"] is False
    assert body["sort"] == "posting_date_desc"
    # Datetimes must be ISO-formatted (the JSON serializer would
    # otherwise blow up on a raw datetime).
    assert isinstance(body["jobs"][0]["posting_date"], str)
    assert isinstance(body["jobs"][0]["collection_date"], str)
    # Aggregates roundtrip as floats.
    assert body["jobs"][0]["max_unified_score"] == 88.0


def test_admin_jobs_browse_invalid_sort_returns_400() -> None:
    """A sort token outside the whitelist is rejected at the route."""
    session = _JobsFakeSession()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/jobs/browse?sort=hax")
    assert r.status_code == 400, r.text
    assert "invalid sort" in r.json()["detail"].lower()


def test_admin_jobs_browse_invalid_work_type_returns_400() -> None:
    """A ``work_type=hax`` token is rejected before it reaches SQL."""
    session = _JobsFakeSession()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/jobs/browse?work_type=hax")
    assert r.status_code == 400, r.text


def test_admin_jobs_browse_caps_q_length() -> None:
    """``q`` longer than 128 chars is rejected at the FastAPI boundary."""
    session = _JobsFakeSession()
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get(f"/admin/jobs/browse?q={'a' * 200}")
    assert r.status_code == 422, r.text


def test_admin_jobs_browse_threads_filters_into_sql() -> None:
    """Filters land as bind params; whitelist values map to lowercase."""
    session = _JobsFakeSession(jobs_rows=[_job_row(1)])
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get(
            "/admin/jobs/browse"
            "?source=linkedin,greenhouse"
            "&work_type=REMOTE,Hybrid"
            "&min_score=70"
            "&max_score=95"
            "&sort=max_score_desc",
        )
    assert r.status_code == 200, r.text
    main_call = next(c for c in session.calls if "FROM job_listings jl" in c["sql"])
    assert main_call["params"]["sources"] == ["linkedin", "greenhouse"]
    assert main_call["params"]["work_types"] == ["remote", "hybrid"]
    assert main_call["params"]["min_score"] == 70.0
    assert main_call["params"]["max_score"] == 95.0
    # The order_by fragment is selected via lookup, NOT bound — so the
    # SQL string itself contains the canonical sort fragment.
    assert "agg.max_unified_score DESC" in main_call["sql"]


def test_admin_jobs_browse_writes_audit_row() -> None:
    """Every browse persists one ``admin_audit`` row (best-effort)."""
    session = _JobsFakeSession(jobs_rows=[_job_row(1)])
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/jobs/browse?q=Eng")
    assert r.status_code == 200, r.text
    actions = [row.get("action") for row in session.audit_rows]
    assert "admin_jobs_browse" in actions


# ---------------------------------------------------------------------------
# /scores drawer
# ---------------------------------------------------------------------------


def test_admin_jobs_score_breakdown_404_on_missing_job() -> None:
    """Unknown ``job_id`` → 404 ``Job not found``."""
    session = _JobsFakeSession(head_row=None)
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/jobs/9999/scores")
    assert r.status_code == 404, r.text


def test_admin_jobs_score_breakdown_returns_per_user_rows() -> None:
    """Existing job → ``scores`` array with one row per user."""
    head = {"id": 42, "role_title": "Sr SRE", "company_title": "Acme"}
    score_rows = [
        {
            "user_id": str(uuid4()),
            "email": "alice@example.com",
            "plan": "pro",
            "is_admin": False,
            "unified_score": 88.5,
            "match_score": 92.0,
            "user_action": None,
            "is_archived": False,
            "score_origin": "native",
            "scored_at": datetime(2026, 4, 30, tzinfo=UTC),
            "updated_at": datetime(2026, 4, 30, tzinfo=UTC),
        },
        {
            "user_id": str(uuid4()),
            "email": "bob@example.com",
            "plan": "plus",
            "is_admin": False,
            "unified_score": 72.0,
            "match_score": 85.0,
            "user_action": "applied",
            "is_archived": False,
            "score_origin": "copied_from_user_xyz",
            "scored_at": datetime(2026, 4, 29, tzinfo=UTC),
            "updated_at": datetime(2026, 4, 30, tzinfo=UTC),
        },
    ]
    session = _JobsFakeSession(head_row=head, score_rows=score_rows)
    app = _build_app(session, _admin_user())
    with TestClient(app) as client:
        r = client.get("/admin/jobs/42/scores")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["job_id"] == 42
    assert body["role_title"] == "Sr SRE"
    assert body["company_title"] == "Acme"
    assert len(body["scores"]) == 2
    assert body["scores"][0]["email"] == "alice@example.com"
    assert body["scores"][0]["unified_score"] == 88.5
    # The ``scored_at`` datetime must roundtrip as ISO-8601 string.
    assert isinstance(body["scores"][0]["scored_at"], str)
    actions = [row.get("action") for row in session.audit_rows]
    assert "admin_jobs_score_breakdown" in actions


# ---------------------------------------------------------------------------
# Outer admin gate — non-admin gets 403 (matches /admin/users)
# ---------------------------------------------------------------------------


def test_admin_jobs_browse_blocks_non_admin() -> None:
    """A non-admin user hits ``require_admin`` and 403s on /browse.

    Mirrors the production wiring in ``api.main.create_app``: the
    admin router is included with ``dependencies=[Depends(require_admin)]``
    so a non-admin user 403s before the route body runs.
    """
    from fastapi import Depends

    non_admin = User(
        id=uuid4(),
        email="alice@example.com",
        is_admin=False,
        is_ultra_admin=False,
        plan="free",
    )
    session = _JobsFakeSession()
    app = FastAPI()
    app.include_router(
        build_admin_router(),
        dependencies=[Depends(require_admin)],
    )

    def _settings_override() -> Settings:
        s = Settings()
        s.admin.ultra_admins = ["admin@hireex.ai"]
        return s

    async def _db_override() -> AsyncIterator[Any]:
        yield session

    app.dependency_overrides[get_settings] = _settings_override
    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_current_user] = lambda: non_admin

    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/admin/jobs/browse")
    assert r.status_code == 403, r.text
