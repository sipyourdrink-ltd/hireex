"""MT-45 — Admin monitoring endpoint: shape + auth matrix.

Tests:
  1. Admin gets 200 with all 5 surfaces (each with status/value/detail/last_checked).
  2. Non-admin gets 403 (mount-level require_admin gate).
  3. (MT-800) ``/admin/monitoring/supervisor-activity`` returns the
     time-since-last ingest/score start/exit fields.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.dependencies import get_db
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User


class _NullSession:
    class _R:
        def scalar_one_or_none(self) -> None:
            return None

        def mappings(self) -> _NullMappings:
            return _NullSession._NullMappings()

        def scalars(self) -> _NullScalars:
            return _NullSession._NullScalars()

    class _NullMappings:
        def all(self) -> list[Any]:
            return []

        def one_or_none(self) -> None:
            return None

    class _NullScalars:
        def all(self) -> list[Any]:
            return []

    async def execute(self, *_a: Any, **_kw: Any) -> _R:
        return self._R()

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


def _admin_user() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )


def _regular_user() -> User:
    return User(
        id=uuid4(),
        email="regular@example.com",
        is_admin=False,
        is_ultra_admin=False,
        plan="free",
    )


def _build_app(user: User) -> FastAPI:
    from fastapi import Depends

    app = FastAPI()
    app.include_router(build_admin_router(), dependencies=[Depends(require_admin)])

    def _settings() -> Settings:
        s = Settings()
        s.admin.ultra_admins = ["admin@example.com"]
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test"
        s.resend.api_key = ""
        return s

    async def _db() -> AsyncIterator[Any]:
        yield _NullSession()

    app.dependency_overrides[get_settings] = _settings
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: user
    return app


def test_admin_gets_overview_with_all_5_surfaces() -> None:
    """Admin GET /admin/monitoring/overview returns 200 with all 5 keys."""
    app = _build_app(_admin_user())
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/admin/monitoring/overview")
    assert r.status_code == 200, f"expected 200, got {r.status_code}: {r.text}"
    body = r.json()
    for key in ("db", "redis", "rq", "openrouter", "flows"):
        assert key in body, f"missing surface '{key}' in response: {list(body.keys())}"
    for surface, data in body.items():
        assert "status" in data, f"{surface} missing 'status'"
        assert data["status"] in ("ok", "warn", "crit"), (
            f"{surface}.status invalid: {data['status']!r}"
        )
        assert "last_checked" in data, f"{surface} missing 'last_checked'"


def test_non_admin_gets_403() -> None:
    """Non-admin must receive 403 on GET /admin/monitoring/overview."""
    app = _build_app(_regular_user())
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/admin/monitoring/overview")
    assert r.status_code == 403, f"expected 403, got {r.status_code}"


# ---------------------------------------------------------------------------
# MT-800 — supervisor-activity tile.
# ---------------------------------------------------------------------------
class _SupervisorActivitySession:
    """Stub session whose ``execute`` returns a row per managed proc.

    Shape mirrors the real ``maintenance_runs`` query: ``name``,
    ``last_start``, ``last_finished``. We control the returned datetimes
    to assert the age computation.
    """

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    class _R:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def mappings(self) -> _SupervisorActivitySession._M:
            return _SupervisorActivitySession._M(self._rows)

    class _M:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def all(self) -> list[dict[str, Any]]:
            return list(self._rows)

    async def execute(self, *_a: Any, **_kw: Any) -> _SupervisorActivitySession._R:
        return self._R(self._rows)

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


def _build_app_with_session(user: User, session: Any) -> FastAPI:
    from fastapi import Depends

    app = FastAPI()
    app.include_router(build_admin_router(), dependencies=[Depends(require_admin)])

    def _settings() -> Settings:
        s = Settings()
        s.admin.ultra_admins = ["admin@example.com"]
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test"
        s.resend.api_key = ""
        return s

    async def _db() -> AsyncIterator[Any]:
        yield session

    app.dependency_overrides[get_settings] = _settings
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = lambda: user
    return app


def test_supervisor_activity_reports_per_proc_ages() -> None:
    """``/supervisor-activity`` returns ingest + score with computed ages."""
    now = datetime.now(UTC)
    rows = [
        {
            "name": "auto_pipeline_ingest",
            "last_start": now - timedelta(seconds=30),
            "last_finished": now - timedelta(seconds=20),
        },
        {
            "name": "auto_pipeline_score",
            "last_start": now - timedelta(minutes=5),
            "last_finished": now - timedelta(minutes=4),
        },
    ]
    app = _build_app_with_session(
        _admin_user(),
        _SupervisorActivitySession(rows),
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/admin/monitoring/supervisor-activity")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "procs" in body
    assert len(body["procs"]) == 2
    by_proc = {row["proc"]: row for row in body["procs"]}
    assert set(by_proc) == {"ingest", "score"}
    ingest = by_proc["ingest"]
    assert ingest["last_start_at"] is not None
    assert ingest["last_exit_at"] is not None
    # Age is non-negative and at least the simulated lag (some test-
    # runner overhead is fine, so lower-bound it generously).
    assert ingest["time_since_last_start_s"] >= 25
    assert ingest["time_since_last_exit_s"] >= 15


def test_supervisor_activity_handles_db_blip() -> None:
    """When ``maintenance_runs`` is missing or DB raises, return empty rows.

    The panel must NEVER crash the page on a degraded DB; the operator
    instead sees ``—`` for the age values and reads that as "either
    pipeline never ran or DB is down". Both cases warrant attention,
    neither warrants a 500.
    """

    class _RaisingSession:
        async def execute(self, *_a: Any, **_kw: Any) -> Any:
            raise RuntimeError("simulated maintenance_runs missing")

        async def commit(self) -> None:
            pass

        async def close(self) -> None:
            pass

    app = _build_app_with_session(_admin_user(), _RaisingSession())
    with TestClient(app, raise_server_exceptions=False) as client:
        r = client.get("/admin/monitoring/supervisor-activity")
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["procs"]) == 2
    for proc in body["procs"]:
        assert proc["last_start_at"] is None
        assert proc["last_exit_at"] is None
        assert proc["time_since_last_start_s"] is None
        assert proc["time_since_last_exit_s"] is None
