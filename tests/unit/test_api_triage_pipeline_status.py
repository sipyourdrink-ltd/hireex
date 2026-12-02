"""MT-803 — unit tests for the triage pipeline-status surface.

The route depends on:

* ``maintenance_runs.started_at`` — newest row name='ingest'.
* ``job_listings.created_at`` — newest insert.
* ``job_scores.created_at`` — caller-scoped per-day count.
* ``job_listings.source`` — rolling 24 h grouped count.

Tests substitute a fake :class:`AsyncSession` whose ``execute`` branches
on the SQL fragment so we can exercise health classification + counter
shape end-to-end without standing up Postgres.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.main import app
from api.routes.triage import (
    _classify_health,
    _consume_refresh_quota,
    _resolve_tz,
    _seconds_until_utc_midnight,
    _today_midnight_utc,
)
from core.db.models import User

# --------------------------------------------------------------------------- #
# Pure-function classifier tests — no I/O.
# --------------------------------------------------------------------------- #


def test_classify_health_red_when_no_cycle() -> None:
    """No cycle ever → red (outage from cold)."""
    now = datetime(2026, 4, 30, 12, tzinfo=UTC)
    assert _classify_health(now=now, last_cycle_at=None, last_insert_at=None) == "red"


def test_classify_health_red_when_cycle_stale_over_two_hours() -> None:
    """Cycle > 2 h ago → red (matches ticket §Acceptance §1)."""
    now = datetime(2026, 4, 30, 12, tzinfo=UTC)
    last_cycle = now - timedelta(hours=3)
    assert (
        _classify_health(now=now, last_cycle_at=last_cycle, last_insert_at=now) == "red"
    )


def test_classify_health_green_when_fresh_cycle_and_inserts() -> None:
    """Cycle ≤ 30 min AND insert ≤ 2 h → green."""
    now = datetime(2026, 4, 30, 12, tzinfo=UTC)
    last_cycle = now - timedelta(minutes=10)
    last_insert = now - timedelta(minutes=15)
    assert (
        _classify_health(
            now=now,
            last_cycle_at=last_cycle,
            last_insert_at=last_insert,
        )
        == "green"
    )


def test_classify_health_amber_when_cycle_recent_no_inserts() -> None:
    """Cycle ≤ 90 min but inserts went silent → amber."""
    now = datetime(2026, 4, 30, 12, tzinfo=UTC)
    last_cycle = now - timedelta(minutes=20)
    last_insert = now - timedelta(hours=4)  # > 2h
    assert (
        _classify_health(
            now=now,
            last_cycle_at=last_cycle,
            last_insert_at=last_insert,
        )
        == "amber"
    )


def test_classify_health_amber_when_no_inserts_at_all() -> None:
    """Cycle ran but no rows ever landed → amber, not red."""
    now = datetime(2026, 4, 30, 12, tzinfo=UTC)
    last_cycle = now - timedelta(minutes=20)
    assert (
        _classify_health(
            now=now,
            last_cycle_at=last_cycle,
            last_insert_at=None,
        )
        == "amber"
    )


def test_classify_health_amber_when_cycle_aged_past_30_min() -> None:
    """30 min < cycle ≤ 90 min → amber (between green and red)."""
    now = datetime(2026, 4, 30, 12, tzinfo=UTC)
    last_cycle = now - timedelta(minutes=60)
    last_insert = now - timedelta(minutes=10)
    assert (
        _classify_health(
            now=now,
            last_cycle_at=last_cycle,
            last_insert_at=last_insert,
        )
        == "amber"
    )


# --------------------------------------------------------------------------- #
# TZ + midnight helpers.
# --------------------------------------------------------------------------- #


def test_resolve_tz_unknown_falls_back_to_utc() -> None:
    """Bogus TZ string → UTC, no exception."""
    tz = _resolve_tz("Mars/Olympus_Mons")
    assert tz.key == "UTC"


def test_resolve_tz_empty_falls_back_to_utc() -> None:
    """Empty / None → UTC."""
    assert _resolve_tz(None).key == "UTC"
    assert _resolve_tz("").key == "UTC"


def test_today_midnight_utc_aligns_with_user_tz() -> None:
    """A Tokyo user's midnight should be 15:00 UTC the prior day."""
    tz = _resolve_tz("Asia/Tokyo")
    midnight = _today_midnight_utc(tz)
    # The boundary is ``today_local 00:00 in JST``; since JST = UTC+9
    # the UTC instant is the prior day at 15:00 UTC.
    assert midnight.tzinfo == UTC
    assert midnight.hour == 15
    assert midnight.minute == 0


def test_seconds_until_utc_midnight_lower_bound() -> None:
    """At exactly midnight UTC, return one full day's seconds."""
    now = datetime(2026, 4, 30, 0, 0, 0, tzinfo=UTC)
    assert _seconds_until_utc_midnight(now) == 24 * 3600


def test_seconds_until_utc_midnight_just_before_midnight() -> None:
    """One second before midnight returns 1, not 0."""
    now = datetime(2026, 4, 30, 23, 59, 59, tzinfo=UTC)
    # The function rounds down to int; 1 second is the floor.
    assert _seconds_until_utc_midnight(now) == 1


# --------------------------------------------------------------------------- #
# Refresh-quota path — Redis-backed, tested via a fake client.
# --------------------------------------------------------------------------- #


class _FakePipeline:
    """Minimal stand-in for ``redis.asyncio.client.Pipeline``.

    The real route uses the async-context-manager pipeline pattern;
    this fake records the calls and returns the post-INCR value the
    caller staged via :class:`_FakeRedis`.
    """

    def __init__(self, parent: _FakeRedis) -> None:
        self._parent = parent

    async def __aenter__(self) -> _FakePipeline:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    def incr(self, key: str) -> None:
        self._parent.counters[key] = self._parent.counters.get(key, 0) + 1
        self._parent.last_incr_key = key

    def expire(self, key: str, ttl: int) -> None:
        self._parent.last_expire = (key, ttl)

    async def execute(self) -> list[Any]:
        return [self._parent.counters[self._parent.last_incr_key], True]


class _FakeRedis:
    """Stand-in for the shared redis client with INCR/EXPIRE pipeline."""

    def __init__(self) -> None:
        self.counters: dict[str, int] = {}
        self.last_incr_key: str = ""
        self.last_expire: tuple[str, int] | None = None

    def pipeline(self, *, transaction: bool = False) -> _FakePipeline:
        del transaction
        return _FakePipeline(self)


@pytest.mark.asyncio
async def test_consume_refresh_quota_unlimited_plan_short_circuits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``cap=None`` returns (0, 0) immediately — no Redis hit."""
    used, retry = await _consume_refresh_quota(
        str(uuid4()),
        cap=None,
        now=datetime.now(UTC),
    )
    assert (used, retry) == (0, 0)


@pytest.mark.asyncio
async def test_consume_refresh_quota_increments_under_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under-cap call returns the new ``used`` and zero retry."""
    fake = _FakeRedis()

    async def _stub_client():  # type: ignore[no-untyped-def]
        return fake

    monkeypatch.setattr(
        "api.routes.triage._ensure_redis_client",
        _stub_client,
    )

    user_id = str(uuid4())
    now = datetime(2026, 4, 30, 12, tzinfo=UTC)
    used, retry = await _consume_refresh_quota(user_id, cap=5, now=now)
    assert used == 1
    assert retry == 0
    # Second call counts up.
    used, retry = await _consume_refresh_quota(user_id, cap=5, now=now)
    assert used == 2
    assert retry == 0


@pytest.mark.asyncio
async def test_consume_refresh_quota_over_cap_returns_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sixth call against cap=5 returns a non-zero retry_after."""
    fake = _FakeRedis()

    async def _stub_client():  # type: ignore[no-untyped-def]
        return fake

    monkeypatch.setattr(
        "api.routes.triage._ensure_redis_client",
        _stub_client,
    )
    user_id = str(uuid4())
    now = datetime(2026, 4, 30, 12, tzinfo=UTC)
    for _ in range(5):
        await _consume_refresh_quota(user_id, cap=5, now=now)
    used, retry = await _consume_refresh_quota(user_id, cap=5, now=now)
    assert used == 6
    assert retry > 0
    assert retry <= 24 * 3600


@pytest.mark.asyncio
async def test_consume_refresh_quota_redis_unavailable_fails_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No Redis client → fail-open with (0, 0); one leak beats a 500."""

    async def _stub_client() -> None:  # type: ignore[no-untyped-def]
        return None

    monkeypatch.setattr(
        "api.routes.triage._ensure_redis_client",
        _stub_client,
    )
    used, retry = await _consume_refresh_quota(
        str(uuid4()),
        cap=1,
        now=datetime.now(UTC),
    )
    assert (used, retry) == (0, 0)


# --------------------------------------------------------------------------- #
# End-to-end ASGI test — verifies wiring of GET /triage/pipeline-status.
# --------------------------------------------------------------------------- #


def _mapping_result(rows: list[dict[str, Any]]) -> MagicMock:
    """Mimic SQLAlchemy ``Result`` with ``.mappings()`` and ``.scalar()``."""
    mappings = MagicMock()
    mappings.all.return_value = rows
    mappings.first.return_value = rows[0] if rows else None
    result = MagicMock()
    result.mappings.return_value = mappings
    return result


class _FakeSession:
    """Branches on SQL fragments to return canned aggregate rows."""

    def __init__(
        self,
        *,
        last_cycle_at: datetime | None,
        last_insert_at: datetime | None,
        new_today_count: int,
        per_source_24h: dict[str, int],
    ) -> None:
        self.last_cycle_at = last_cycle_at
        self.last_insert_at = last_insert_at
        self.new_today_count = new_today_count
        self.per_source_24h = per_source_24h
        self.execute = AsyncMock(side_effect=self._execute)

    async def _execute(
        self,
        stmt: Any,
        params: dict[str, Any] | None = None,
    ) -> MagicMock:
        sql = str(stmt).lower()
        result = MagicMock()
        if "from maintenance_runs" in sql:
            result.scalar.return_value = self.last_cycle_at
            return result
        if "max(created_at)" in sql and "from job_listings" in sql:
            result.scalar.return_value = self.last_insert_at
            return result
        if "from job_scores" in sql:
            result.scalar.return_value = self.new_today_count
            return result
        if "select source" in sql and "group by source" in sql:
            return _mapping_result(
                [{"source": s, "n": n} for s, n in self.per_source_24h.items()],
            )
        result.scalar.return_value = None
        return result


@pytest.fixture
def _fake_user_uuid() -> UUID:
    return UUID("11112222-3333-4444-5555-666677778888")


@pytest.fixture
def _override_user(_fake_user_uuid: UUID):
    def _stub() -> User:
        return User(
            id=_fake_user_uuid,
            email="triage-test@example.com",
            is_admin=False,
            plan="plus",
        )

    app.dependency_overrides[get_current_user] = _stub
    yield
    app.dependency_overrides.pop(get_current_user, None)


def _override_session(session: _FakeSession) -> None:
    async def _gen():  # type: ignore[no-untyped-def]
        yield session

    app.dependency_overrides[get_db] = _gen


def _clear_session_override() -> None:
    app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_pipeline_status_route_returns_green(
    _override_user: None,
) -> None:
    """Happy path: fresh cycle + fresh inserts → green."""
    now = datetime.now(UTC)
    session = _FakeSession(
        last_cycle_at=now - timedelta(minutes=5),
        last_insert_at=now - timedelta(minutes=10),
        new_today_count=3,
        per_source_24h={"greenhouse": 142, "lever": 38, "wwr": 0},
    )
    _override_session(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/triage/pipeline-status")
    finally:
        _clear_session_override()
    assert resp.status_code == 200
    body = resp.json()
    assert body["health"] == "green"
    assert body["new_today_count"] == 3
    assert body["per_source_24h"] == {
        "greenhouse": 142,
        "lever": 38,
        "wwr": 0,
    }
    assert body["last_cycle_at"] is not None


@pytest.mark.asyncio
async def test_pipeline_status_route_returns_red_on_stale_cycle(
    _override_user: None,
) -> None:
    """No cycle in 3 h → red (the outage signal the ticket targets)."""
    now = datetime.now(UTC)
    session = _FakeSession(
        last_cycle_at=now - timedelta(hours=3),
        last_insert_at=now - timedelta(hours=3),
        new_today_count=0,
        per_source_24h={},
    )
    _override_session(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/triage/pipeline-status")
    finally:
        _clear_session_override()
    assert resp.status_code == 200
    assert resp.json()["health"] == "red"


@pytest.mark.asyncio
async def test_pipeline_status_route_accepts_tz_query_string(
    _override_user: None,
) -> None:
    """Bogus TZ value falls back to UTC; the route still 200s."""
    now = datetime.now(UTC)
    session = _FakeSession(
        last_cycle_at=now,
        last_insert_at=now,
        new_today_count=0,
        per_source_24h={},
    )
    _override_session(session)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get(
                "/triage/pipeline-status",
                params={"tz": "Mars/Olympus_Mons"},
            )
    finally:
        _clear_session_override()
    assert resp.status_code == 200


# --------------------------------------------------------------------------- #
# POST /triage/refresh — rate-limit + dispatch wiring.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_refresh_route_returns_429_when_over_cap(
    _override_user: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Free-tier second click in the same UTC day returns 429 + Retry-After."""
    fake = _FakeRedis()

    async def _stub_client():  # type: ignore[no-untyped-def]
        return fake

    monkeypatch.setattr(
        "api.routes.triage._ensure_redis_client",
        _stub_client,
    )
    # Force the user to ``free`` so cap=1.
    app.dependency_overrides[get_current_user] = lambda: User(
        id=UUID("11112222-3333-4444-5555-666677778888"),
        email="t@t",
        is_admin=False,
        plan="free",
    )

    def _fake_dispatch(name: str, uid: Any, args: Any) -> str:
        return "run-id-1"

    monkeypatch.setattr("api.routes.triage.dispatch", _fake_dispatch)
    monkeypatch.setattr("api.routes.triage._DISPATCH_AVAILABLE", True)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        first = await client.post("/triage/refresh")
        second = await client.post("/triage/refresh")

    assert first.status_code == 202
    assert second.status_code == 429
    assert "Retry-After" in second.headers
    detail = second.json()["detail"]
    assert detail["error"] == "refresh_rate_limited"
    assert detail["plan"] == "free"
    assert detail["cap"] == 1


@pytest.mark.asyncio
async def test_refresh_route_pro_unlimited(
    _override_user: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pro plan = no cap → ``cap`` field is null on the 202 envelope."""
    fake = _FakeRedis()

    async def _stub_client():  # type: ignore[no-untyped-def]
        return fake

    monkeypatch.setattr(
        "api.routes.triage._ensure_redis_client",
        _stub_client,
    )
    app.dependency_overrides[get_current_user] = lambda: User(
        id=UUID("11112222-3333-4444-5555-666677778888"),
        email="t@t",
        is_admin=False,
        plan="pro",
    )

    captured: list[Any] = []

    def _fake_dispatch(name: str, uid: Any, args: Any) -> str:
        captured.append((name, str(uid)))
        return "run-id-pro"

    monkeypatch.setattr("api.routes.triage.dispatch", _fake_dispatch)
    monkeypatch.setattr("api.routes.triage._DISPATCH_AVAILABLE", True)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        for _ in range(7):
            resp = await client.post("/triage/refresh")
            assert resp.status_code == 202
    body = resp.json()
    assert body["cap"] is None
    # Dispatch was called every time — Pro is unlimited.
    assert len(captured) == 7
    assert all(name == "agent.run_user_tick" for name, _ in captured)


@pytest.mark.asyncio
async def test_refresh_route_503_does_not_consume_quota(
    _override_user: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no dispatcher the route answers 503 before touching the quota."""
    fake = _FakeRedis()

    async def _stub_client():  # type: ignore[no-untyped-def]
        return fake

    monkeypatch.setattr(
        "api.routes.triage._ensure_redis_client",
        _stub_client,
    )
    # Free plan: cap=1, so a consumed refresh would block the next one.
    app.dependency_overrides[get_current_user] = lambda: User(
        id=UUID("11112222-3333-4444-5555-666677778888"),
        email="t@t",
        is_admin=False,
        plan="free",
    )

    dispatched: list[str] = []

    def _fake_dispatch(name: str, uid: Any, args: Any) -> str:
        dispatched.append(name)
        return "run-id-after-503"

    monkeypatch.setattr("api.routes.triage.dispatch", _fake_dispatch)
    # The discovery dispatcher is on by default; switch it off here.
    monkeypatch.setattr("api.routes.triage._DISPATCH_AVAILABLE", False)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        first = await client.post("/triage/refresh")
        second = await client.post("/triage/refresh")
        assert first.status_code == 503
        assert second.status_code == 503
        assert fake.counters == {}
        assert dispatched == []

        # Once a dispatcher exists, the free user's single daily refresh
        # is still available: the 503s above spent nothing.
        monkeypatch.setattr("api.routes.triage._DISPATCH_AVAILABLE", True)
        third = await client.post("/triage/refresh")

    assert third.status_code == 202
    assert third.json()["used"] == 1
    assert list(fake.counters.values()) == [1]
    assert dispatched == ["agent.run_user_tick"]
