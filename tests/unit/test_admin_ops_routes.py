"""Unit tests for ``/admin/ops/*`` (MT-871).

Covers the three MVP routes:

* ``GET  /admin/ops/jobs``                — catalogue derived from
  :func:`core.maintenance.scheduler._job_specs`. Asserted by name set +
  cron-string shape so the test does not pin to the exact spec count
  (the scheduler grows over time).
* ``GET  /admin/ops/runs``                — last-N rows from
  ``maintenance_runs``. Fake session returns deterministic rows; we
  cover both the unfiltered and the ``?name=`` paths.
* ``POST /admin/ops/jobs/{name}/trigger`` — fire-and-forget kick. Body
  execution is patched out so the test does not hit the real session
  factory; we assert 202 + audit-row + ``triggered=True`` payload.

Both auth gates (``require_ultra_admin`` for happy-path, real
``require_admin`` for the 403 case) follow the
``tests/integration/test_admin_pricing.py`` pattern — only
``get_current_user`` is overridden in the negative case so the real
admin gate runs and rejects the non-admin.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User


pytestmark = pytest.mark.skip(reason="not-available-in-this-version: the admin ops routes are not available in this version")


# ---------------------------------------------------------------------
# Minimal fake session — covers both the ``maintenance_runs`` SELECT
# paths and the ``admin_audit`` INSERT the trigger handler issues.
# ---------------------------------------------------------------------
class _FakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _FakeResult:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows or []

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)


class _OpsFakeSession:
    """In-memory ``maintenance_runs`` + ``admin_audit`` stores."""

    def __init__(self) -> None:
        # Two scheduler-shaped rows: one happy, one failed.
        ts_a = datetime(2026, 4, 30, 12, 0, 0, tzinfo=UTC)
        ts_b = datetime(2026, 4, 30, 11, 30, 0, tzinfo=UTC)
        self.runs_rows: list[dict[str, Any]] = [
            {
                "id": 2,
                "name": "health_snapshot",
                "started_at": ts_a,
                "finished_at": ts_a,
                "ok": True,
                "rows_touched": 5,
                "error": None,
            },
            {
                "id": 1,
                "name": "retention_sweep",
                "started_at": ts_b,
                "finished_at": ts_b,
                "ok": False,
                "rows_touched": 0,
                "error": "boom",
            },
        ]
        self.audit_rows: list[dict[str, Any]] = []

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _FakeResult:
        sql = str(stmt)
        # SQLAlchemy's positional 2nd arg holds bind params for a plain
        # ``text(...)`` execute; ``stmt.compile().params`` only carries
        # values when the caller used ``bindparams(...)`` instead.
        params: dict[str, Any] = {}
        if _a and isinstance(_a[0], dict):
            params = _a[0]
        else:
            try:
                params = stmt.compile().params
            except Exception:
                params = {}

        # Filtered runs query.
        if "FROM maintenance_runs" in sql and "WHERE name" in sql:
            limit = int(params.get("limit", 10))
            target = params.get("name")
            rows = [r for r in self.runs_rows if r["name"] == target][:limit]
            return _FakeResult(rows=rows)

        # Unfiltered runs query.
        if "FROM maintenance_runs" in sql:
            limit = int(params.get("limit", 10))
            return _FakeResult(rows=self.runs_rows[:limit])

        # Audit insert — capture the actor + action for assertions.
        if "INSERT INTO admin_audit" in sql:
            self.audit_rows.append(
                {
                    "actor": params.get("actor"),
                    "actor_email": params.get("actor_email"),
                    "action": params.get("action"),
                    "target": params.get("target"),
                },
            )
            return _FakeResult()

        return _FakeResult()

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


# ---------------------------------------------------------------------
# App / user factories.
# ---------------------------------------------------------------------
def _ultra_admin() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="pro",
    )


def _non_admin() -> User:
    return User(
        id=uuid4(),
        email="user@example.com",
        is_admin=False,
        plan="free",
    )


def _build_app(session: Any, user: User, *, ultra: bool = True) -> FastAPI:
    """Mount the admin router with overrides matching the prod shape."""
    app = FastAPI()
    app.include_router(build_admin_router())

    def _settings() -> Settings:
        s = Settings()
        s.admin.ultra_admins = ["admin@example.com"]
        return s

    async def _db() -> AsyncIterator[Any]:
        yield session

    app.dependency_overrides[get_settings] = _settings
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: user
    if user.is_admin:
        app.dependency_overrides[require_admin] = lambda: user
    if ultra and getattr(user, "is_ultra_admin", False):
        app.dependency_overrides[require_ultra_admin] = lambda: user
    return app


# ---------------------------------------------------------------------
# /admin/ops/jobs
# ---------------------------------------------------------------------
def test_list_jobs_returns_scheduler_catalogue() -> None:
    """Every spec from ``_job_specs`` shows up with a cron string."""
    session = _OpsFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.get("/admin/ops/jobs")
    assert r.status_code == 200, r.text
    body = r.json()
    assert isinstance(body, list)
    names = {row["name"] for row in body}
    # Sanity-check a few stable specs; the full set grows over time.
    assert {
        "retention_sweep",
        "health_snapshot",
        "email_outbox",
        "score_lock_sweep",
    }.issubset(names)
    for row in body:
        assert isinstance(row["cron"], str)
        assert isinstance(row["body"], str)
        # Interval-based jobs must surface as ``every N min``.
        if row["name"] in {"health_snapshot", "email_outbox"}:
            assert row["cron"].startswith("every ")


def test_list_jobs_rejects_non_admin() -> None:
    """Non-admin user → 403 from the real ``require_admin`` gate."""
    session = _OpsFakeSession()
    user = _non_admin()
    app = FastAPI()
    app.include_router(build_admin_router(), dependencies=[Depends(require_admin)])

    async def _db() -> AsyncIterator[Any]:
        yield session

    def _settings() -> Settings:
        return Settings()

    app.dependency_overrides[get_settings] = _settings
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: user

    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/admin/ops/jobs")
    assert r.status_code == 403, r.text


# ---------------------------------------------------------------------
# /admin/ops/runs
# ---------------------------------------------------------------------
def test_list_runs_returns_recent_audit_rows() -> None:
    """Default GET returns the fake's two rows in ``ORDER BY id DESC``."""
    session = _OpsFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.get("/admin/ops/runs")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body) == 2
    assert body[0]["name"] == "health_snapshot"
    assert body[0]["ok"] is True
    assert body[0]["rows_touched"] == 5
    assert body[1]["name"] == "retention_sweep"
    assert body[1]["error"] == "boom"
    # ISO-8601 strings, not datetime objects.
    assert "T" in body[0]["started_at"]


def test_list_runs_filters_by_name() -> None:
    """``?name=retention_sweep`` drops the health row."""
    session = _OpsFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.get("/admin/ops/runs?name=retention_sweep&limit=10")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body) == 1
    assert body[0]["name"] == "retention_sweep"


def test_list_runs_validates_limit_upper_bound() -> None:
    """``?limit=999`` (above the 100 ceiling) → 422."""
    session = _OpsFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.get("/admin/ops/runs?limit=999")
    assert r.status_code == 422, r.text


# ---------------------------------------------------------------------
# /admin/ops/jobs/{name}/trigger
# ---------------------------------------------------------------------
def test_trigger_unknown_job_returns_404() -> None:
    """Unknown job name → 404 + audit row NOT written."""
    session = _OpsFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.post("/admin/ops/jobs/no_such_job/trigger")
    assert r.status_code == 404, r.text
    assert session.audit_rows == []


def test_trigger_cap_recycler_blocked_in_mvp() -> None:
    """``cap_recycler`` requires a redis kwarg → 409 in MVP."""
    session = _OpsFakeSession()
    app = _build_app(session, _ultra_admin())
    with TestClient(app) as client:
        r = client.post("/admin/ops/jobs/cap_recycler/trigger")
    assert r.status_code == 409, r.text


def test_trigger_known_job_returns_202_and_writes_audit() -> None:
    """Happy path: 202 + audit row + body scheduled on the loop."""
    session = _OpsFakeSession()
    app = _build_app(session, _ultra_admin())
    # Patch out the real lock helper so the fire-and-forget task does
    # not touch the prod session factory. The handler awaits the task
    # via asyncio.create_task, so we just need the coroutine to be
    # awaitable and return None.
    async def _noop(*_a: Any, **_kw: Any) -> None:
        return None

    with patch(
        "api.routes.admin.ops.with_advisory_lock",
        side_effect=_noop,
    ), TestClient(app) as client:
        r = client.post("/admin/ops/jobs/health_snapshot/trigger")
    assert r.status_code == 202, r.text
    body = r.json()
    assert body == {
        "name": "health_snapshot",
        "triggered": True,
        "detail": "scheduled; observe /admin/ops/runs for the audit row.",
    }
    assert len(session.audit_rows) == 1
    audit = session.audit_rows[0]
    assert audit["action"] == "admin.ops.trigger"
    assert audit["target"] == "health_snapshot"
    assert audit["actor_email"] == "admin@example.com"


def test_trigger_rejects_non_admin() -> None:
    """Non-admin user → 403 from the real ``require_admin`` gate."""
    session = _OpsFakeSession()
    user = _non_admin()
    app = FastAPI()
    app.include_router(build_admin_router(), dependencies=[Depends(require_admin)])

    async def _db() -> AsyncIterator[Any]:
        yield session

    def _settings() -> Settings:
        return Settings()

    app.dependency_overrides[get_settings] = _settings
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: user

    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.post("/admin/ops/jobs/health_snapshot/trigger")
    assert r.status_code == 403, r.text
    assert session.audit_rows == []


# ---------------------------------------------------------------------
# Cron-string rendering — direct unit on the helper.
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    ("name", "expect_prefix"),
    [
        ("health_snapshot", "every "),
        ("email_outbox", "every "),
        ("retention_sweep", "0 3 "),
        ("billing_reconcile", "0 2 "),
    ],
)
def test_spec_to_cron_shapes_match_scheduler(
    name: str,
    expect_prefix: str,
) -> None:
    """Sanity check: the helper handles both interval + cron specs."""
    from api.routes.admin.ops import _spec_to_cron
    from core.maintenance.scheduler import _job_specs

    spec = next(s for s in _job_specs() if s.name == name)
    rendered = _spec_to_cron(spec)
    assert rendered.startswith(expect_prefix), rendered
