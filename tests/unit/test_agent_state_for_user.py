"""Coverage for the admin-only ``GET /agent/state/{user_id}`` endpoint.

The route lands in :mod:`api.routes.agent` (right after the existing
``POST /agent/channels/{kind}/unquarantine``) so the operator can
diagnose a per-user agent surface without SSHing into the prod DB. We
mirror the ``_FakeSession`` pattern from ``test_routes_jobs.py``: a
single fake whose ``execute`` is routed by SQL substring and seeds the
three result sets the endpoint needs (channels / runs / audit).

Three behaviours are pinned:

1. Healthy state — channels exist, none quarantined → ``healthy=True``,
   ``quarantined_kinds=[]`` and the row payload echoes back unchanged.
2. Quarantined state — at least one channel is quarantined → the
   diagnostic flips ``healthy=False`` and lists the kind in
   ``quarantined_kinds`` (the operator's primary triage signal).
3. No-enrol state — zero channel rows → ``enrolled=False`` and the
   route still returns 200 with empty arrays so the admin UI can
   render an actionable empty state instead of a 404.

The endpoint is read-only; we additionally assert no ``UPDATE`` /
``INSERT`` SQL ever leaves the route, matching the hard constraint
"Read everything; only flip ``status`` if disabled" enforced by the
companion ops script.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock
import uuid

import httpx
import pytest

from api.dependencies import get_db
from api.deps.auth import get_current_user, require_admin
from api.main import app

# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


def _admin_user() -> MagicMock:
    """Return an admin User mock so ``require_admin`` lets the route through."""
    u = MagicMock()
    u.id = uuid.UUID("8b23d90e-3e15-48fa-997c-fa23f5778934")
    u.is_admin = True
    u.is_ultra_admin = True
    u.email = "ops@example.com"
    return u


def _mapping_result(rows: list[dict[str, Any]]) -> MagicMock:
    """Wrap ``rows`` in the SQLAlchemy ``Result.mappings().all()`` shape."""
    mappings = MagicMock()
    mappings.all.return_value = rows
    mappings.first.return_value = rows[0] if rows else None
    mappings.__iter__ = lambda self: iter(rows)
    result = MagicMock()
    result.mappings.return_value = mappings
    return result


class _FakeSession:
    """Minimal ``AsyncSession`` whose ``execute`` is routed by SQL substring.

    The endpoint runs three discrete reads (``agent_signal_channels``,
    ``agent_runs``, ``agent_audit_entries``); the fake matches each by
    a unique substring of the literal SQL the route emits. Every call
    is captured in :attr:`seen_sqls` so the read-only assertion can
    spot any stray write attempt.
    """

    def __init__(
        self,
        *,
        channels: list[dict[str, Any]] | None = None,
        runs: list[dict[str, Any]] | None = None,
        audit: list[dict[str, Any]] | None = None,
    ) -> None:
        self._channels = channels or []
        self._runs = runs or []
        self._audit = audit or []
        self.seen_sqls: list[str] = []

    async def execute(self, statement: Any, params: Any = None) -> Any:
        sql = str(getattr(statement, "text", statement)).lower()
        self.seen_sqls.append(sql)
        if "from agent_signal_channels" in sql:
            return _mapping_result(self._channels)
        if "from agent_runs" in sql:
            return _mapping_result(self._runs)
        if "from agent_audit_entries" in sql:
            return _mapping_result(self._audit)
        return _mapping_result([])

    async def commit(self) -> None:  # pragma: no cover — never called
        return None


def _override_admin() -> None:
    """Bind admin + DB overrides to the global ``app``."""
    app.dependency_overrides[get_current_user] = _admin_user
    app.dependency_overrides[require_admin] = _admin_user


def _clear_overrides() -> None:
    """Drop all dependency overrides between tests."""
    app.dependency_overrides.clear()


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #


_USER_ID = "11111111-2222-3333-4444-555555555555"
_NOW = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)


@pytest.mark.asyncio
async def test_state_returns_healthy_when_no_channel_quarantined() -> None:
    """All channels active → ``healthy=True`` + empty quarantined list."""
    session = _FakeSession(
        channels=[
            {
                "id": 1,
                "kind": "funding_rss",
                "status": "active",
                "last_status": "ok",
                "last_error": None,
                "last_fired_ts": _NOW,
                "next_fire_at": _NOW,
                "quarantined_until": None,
                "consecutive_failures": 0,
                "poll_freq_seconds": 900,
                "updated_at": _NOW,
            },
        ],
        runs=[
            {
                "id": uuid.uuid4(),
                "registry_name": "agent.run_user_tick",
                "status": "succeeded",
                "created_at": _NOW,
                "started_at": _NOW,
                "finished_at": _NOW,
                "exit_code": 0,
                "cancel_signaled": False,
            },
        ],
        audit=[],
    )
    _override_admin()

    async def _gen():  # type: ignore[no-untyped-def]
        yield session

    app.dependency_overrides[get_db] = _gen
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/agent/state/{_USER_ID}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["enrolled"] is True
        assert body["healthy"] is True
        assert body["quarantined_kinds"] == []
        assert len(body["channels"]) == 1
        assert len(body["recent_runs"]) == 1
        # Read-only contract: no write SQL leaked from the route.
        assert not any(
            verb in sql
            for sql in session.seen_sqls
            for verb in ("update ", "insert ", "delete ")
        ), session.seen_sqls
    finally:
        _clear_overrides()


@pytest.mark.asyncio
async def test_state_flags_quarantined_channels() -> None:
    """A quarantined row → ``healthy=False`` and kind in ``quarantined_kinds``."""
    session = _FakeSession(
        channels=[
            {
                "id": 1,
                "kind": "funding_rss",
                "status": "active",
                "last_status": "ok",
                "last_error": None,
                "last_fired_ts": _NOW,
                "next_fire_at": _NOW,
                "quarantined_until": None,
                "consecutive_failures": 0,
                "poll_freq_seconds": 900,
                "updated_at": _NOW,
            },
            {
                "id": 2,
                "kind": "greenhouse",
                "status": "quarantined",
                "last_status": "error",
                "last_error": "rate limit",
                "last_fired_ts": _NOW,
                "next_fire_at": _NOW,
                "quarantined_until": _NOW,
                "consecutive_failures": 3,
                "poll_freq_seconds": 1800,
                "updated_at": _NOW,
            },
        ],
        runs=[],
        audit=[],
    )
    _override_admin()

    async def _gen():  # type: ignore[no-untyped-def]
        yield session

    app.dependency_overrides[get_db] = _gen
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/agent/state/{_USER_ID}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["enrolled"] is True
        assert body["healthy"] is False
        assert body["quarantined_kinds"] == ["greenhouse"]
    finally:
        _clear_overrides()


@pytest.mark.asyncio
async def test_state_returns_empty_when_user_never_enrolled() -> None:
    """Zero channels → ``enrolled=False`` and 200 (admin UI renders empty)."""
    session = _FakeSession(channels=[], runs=[], audit=[])
    _override_admin()

    async def _gen():  # type: ignore[no-untyped-def]
        yield session

    app.dependency_overrides[get_db] = _gen
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get(f"/agent/state/{_USER_ID}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["enrolled"] is False
        assert body["healthy"] is False
        assert body["channels"] == []
        assert body["recent_runs"] == []
    finally:
        _clear_overrides()
