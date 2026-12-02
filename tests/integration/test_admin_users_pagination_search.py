"""MT-627 — pagination + ILIKE search hardening on ``/admin/users``.

Three contract guarantees:

* The free-text ``q`` query param has a 128-char cap; longer values
  are rejected at the FastAPI boundary so the API process never
  buffers a multi-MB string for asyncpg.
* ``%`` and ``_`` inside ``q`` are escaped — ``q="%"`` matches the
  literal percent sign (zero rows in the harness fixture) instead
  of every email (full-table scan up to ``LIMIT``).
* The list response carries ``has_more`` so the operator UI can
  render next/prev controls without a second count query.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import get_current_user, require_admin
from api.routes.admin import build_admin_router
from core.config import Settings, get_settings
from core.db.models import User


class _UsersFakeResult:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> _UsersFakeMappings:
        return _UsersFakeMappings(self._rows)

    def scalar_one_or_none(self) -> Any:
        return None


class _UsersFakeMappings:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _UsersFakeSession:
    """Mimics the pieces of ``AsyncSession`` the users route touches.

    Captures every ``execute`` call's bound parameters so we can assert
    on the wildcard-escape contract directly. Returns enough fake rows
    to model "page is full" / "page is empty" depending on the
    ``q_pattern`` the route hands in.
    """

    def __init__(self, total_rows: int) -> None:
        self.total_rows = total_rows
        self.calls: list[dict[str, Any]] = []
        self.audit_rows: list[dict[str, Any]] = []

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _UsersFakeResult:
        sql = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}
        self.calls.append({"sql": sql, "params": dict(params)})
        # MT-810: list query is now ``WITH base AS … total AS … page AS …``;
        # ``WITH base AS`` is the stable identifier for the list path.
        if "WITH base AS" in sql:
            # Mirror the production semantics for the test harness:
            # if a ``q_pattern`` came in, only emit rows whose email
            # actually contains the literal substring (i.e. with the
            # surrounding ``%`` stripped + escape decoded). The escape
            # is ``\\`` per the route, so ``\\%`` reduces to ``%``.
            q_pattern: str | None = params.get("q_pattern")
            offset = int(params.get("off", 0))
            limit = int(params.get("lim", 50))
            literal: str | None = None
            if q_pattern is not None:
                stripped = q_pattern.strip("%")
                literal = (
                    stripped.replace("\\\\", "\x00")
                    .replace("\\%", "%")
                    .replace("\\_", "_")
                    .replace("\x00", "\\")
                )
            all_rows = [_row(f"user{i}@example.com") for i in range(self.total_rows)]
            if literal is not None:
                all_rows = [r for r in all_rows if literal in r["email"]]
            page = all_rows[offset : offset + limit]
            # Stamp ``total_count`` on every page row to match the new
            # CTE-driven shape (route copies it off the first row).
            for r in page:
                r["total_count"] = len(all_rows)
            return _UsersFakeResult(page)
        if "SELECT COUNT(*)::bigint FROM users u" in sql:
            # MT-810 fallback path when the page is empty + offset > 0.
            return _UsersFakeResult([{"count": 0}])
        if "INSERT INTO admin_audit" in sql:
            self.audit_rows.append(dict(params))
            return _UsersFakeResult([])
        return _UsersFakeResult([])

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


def _row(email: str) -> dict[str, Any]:
    return {
        "id": uuid4(),
        "email": email,
        "plan": "free",
        "has_nerd_pack": False,
        "is_admin": False,
        "is_ultra_admin": False,
        "created_at": None,
        "last_active_at": None,
        "deleted_at": None,
        "wallet_balance_cents": 0,
        "monthly_credit_cents": 0,
        "billing_customer_id": None,
        "plan_started_at": None,
        "total_spend_cents": 0,
        "agent_runs_7d": 0,
        "failed_jobs_24h": 0,
        "last_score_at": None,
        "last_ingest_at": None,
    }


def _admin() -> User:
    return User(
        id=uuid4(),
        email="admin@example.com",
        is_admin=True,
        is_ultra_admin=True,
        plan="free",
    )


def _build_app(session: Any, user: User) -> FastAPI:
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
    app.dependency_overrides[require_admin] = lambda: user
    app.dependency_overrides[require_ultra_admin] = lambda: user
    return app


def test_q_over_128_chars_returns_422() -> None:
    """MT-627 — payload-size DoS guard: reject the request at the boundary."""
    session = _UsersFakeSession(total_rows=10)
    app = _build_app(session, _admin())
    long_q = "a" * 129
    with TestClient(app) as client:
        r = client.get(f"/admin/users?q={long_q}")
    assert r.status_code == 422, r.text


def test_q_percent_wildcard_is_escaped_not_match_all() -> None:
    """MT-627 — ``q='%'`` matches the LITERAL percent, not every email.

    Pre-fix, ``%`` flowed straight into ``ILIKE :p`` and matched every
    row. The route now passes ``ESCAPE '\\'`` and the bind value is
    ``"%\\%%"``, so the harness (which mirrors the literal-substring
    semantics) yields zero rows.
    """
    session = _UsersFakeSession(total_rows=10)
    app = _build_app(session, _admin())
    with TestClient(app) as client:
        r = client.get("/admin/users?q=%25")  # URL-encoded '%'
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["users"] == []
    assert body["has_more"] is False
    # The bound q_pattern must be the escaped form.
    page_call = next(c for c in session.calls if "WITH base AS" in c["sql"])
    assert page_call["params"]["q_pattern"] == "%\\%%"


def test_q_underscore_wildcard_is_escaped() -> None:
    """MT-627 — ``q='_'`` is a literal underscore, not "any single char"."""
    session = _UsersFakeSession(total_rows=10)
    app = _build_app(session, _admin())
    with TestClient(app) as client:
        r = client.get("/admin/users?q=_")
    assert r.status_code == 200, r.text
    page_call = next(c for c in session.calls if "WITH base AS" in c["sql"])
    assert page_call["params"]["q_pattern"] == "%\\_%"


def test_response_carries_has_more_pagination_hint() -> None:
    """MT-627 — ``has_more`` is True when the page came back full."""
    session = _UsersFakeSession(total_rows=120)
    app = _build_app(session, _admin())
    with TestClient(app) as client:
        first = client.get("/admin/users?limit=50&offset=0")
        last = client.get("/admin/users?limit=50&offset=100")
    assert first.status_code == 200, first.text
    assert last.status_code == 200, last.text
    assert first.json()["has_more"] is True
    # Last page has 20 rows < 50, so ``has_more`` flips to False.
    assert last.json()["has_more"] is False
    assert len(last.json()["users"]) == 20


def test_sql_uses_escape_clause() -> None:
    """MT-627 — the ILIKE clause must carry ``ESCAPE '\\'`` so the bind
    value's escape character is honoured by Postgres."""
    session = _UsersFakeSession(total_rows=10)
    app = _build_app(session, _admin())
    with TestClient(app) as client:
        r = client.get("/admin/users?q=alice")
    assert r.status_code == 200, r.text
    page_call = next(c for c in session.calls if "WITH base AS" in c["sql"])
    assert "ESCAPE '\\'" in page_call["sql"]


@pytest.fixture(autouse=True)
def _suppress_audit_compile_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """``write_audit`` runs an INSERT we mock, but the real implementation
    pulls a few fields not relevant here. The fake session's INSERT
    branch already returns an empty result, so this fixture is a no-op
    placeholder for future hooks if the audit path changes."""
    return
