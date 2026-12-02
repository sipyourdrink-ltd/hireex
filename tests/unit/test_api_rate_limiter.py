"""Unit tests for the ``RateLimiterMiddleware``.

We stand up a minimal ``FastAPI`` app with one counted route and one
exempt route, then slam them through ``httpx.ASGITransport``. Time is
not mocked — the window is 60 s so test duration is well under the
limit even on a slow CI box.

MT-215: tests are parametrised across both backends — ``memory`` (the
single-replica fallback) and ``redis`` (the default; multi-replica
safe). The ``redis`` runs use ``fakeredis.aioredis`` swapped into the
``core.cache.redis_helper.cache`` singleton so the middleware exercises
the production pipeline path without a real Redis on the box.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from fastapi import FastAPI
import httpx
import pytest

from api.middleware.rate_limiter import RateLimiterMiddleware


@pytest.fixture
def fake_cache() -> Iterator[Any]:
    """Swap a fakeredis client into ``core.cache.redis_helper.cache``.

    MT-215: the Redis backend reaches into the lifespan-managed cache
    singleton; tests need a working client without spinning up real
    Redis. ``fakeredis.aioredis.FakeRedis`` matches the redis-py async
    pipeline API closely enough for ZSET ops.
    """
    fakeredis = pytest.importorskip("fakeredis")
    from core.cache.redis_helper import cache as _cache

    saved_client = _cache.client
    saved_connected = _cache.connected
    _cache.client = fakeredis.aioredis.FakeRedis()
    _cache.connected = True
    try:
        yield _cache.client
    finally:
        _cache.client = saved_client
        _cache.connected = saved_connected


def _make_app(per_minute: int = 3, *, backend: str = "memory") -> FastAPI:
    """Build a tiny FastAPI app under the rate limiter for one backend."""
    app = FastAPI()
    app.add_middleware(
        RateLimiterMiddleware,
        per_minute=per_minute,
        backend=backend,
    )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/procs/ingest/logs/stream")
    async def stream() -> dict[str, str]:
        return {"stream": "ok"}

    return app


_BACKENDS = ("memory", "redis")


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", _BACKENDS)
async def test_under_limit_requests_pass(
    backend: str,
    fake_cache: Any,
) -> None:
    """Both backends pass requests under the configured cap."""
    app = _make_app(per_minute=60, backend=backend)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        statuses = [(await client.get("/health")).status_code for _ in range(60)]
    assert statuses == [200] * 60


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", _BACKENDS)
async def test_exceeding_limit_returns_429(
    backend: str,
    fake_cache: Any,
) -> None:
    """The cap fires identically in memory + Redis backends."""
    app = _make_app(per_minute=3, backend=backend)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        responses = [await client.get("/health") for _ in range(4)]
    assert [r.status_code for r in responses] == [200, 200, 200, 429]
    blocked = responses[-1]
    assert blocked.headers["X-RateLimit-Remaining"] == "0"
    assert blocked.headers["X-RateLimit-Limit"] == "3"
    assert int(blocked.headers["Retry-After"]) >= 1
    body = blocked.json()
    assert body["detail"] == "rate limit exceeded"
    assert body["retry_after"] >= 1


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", _BACKENDS)
async def test_rate_limit_headers_on_success(
    backend: str,
    fake_cache: Any,
) -> None:
    """Header shape is identical across backends."""
    app = _make_app(per_minute=10, backend=backend)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.headers["X-RateLimit-Limit"] == "10"
    # First hit consumes one slot, so 9 remain in the window.
    assert resp.headers["X-RateLimit-Remaining"] == "9"
    assert "X-RateLimit-Reset" in resp.headers


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", _BACKENDS)
async def test_sse_procs_path_is_exempt(
    backend: str,
    fake_cache: Any,
) -> None:
    # Saturate the window at 2 requests, then prove the SSE path still
    # gets through as many times as we ask.
    app = _make_app(per_minute=2, backend=backend)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Burn the window on the counted route.
        await client.get("/health")
        await client.get("/health")
        blocked = await client.get("/health")
        assert blocked.status_code == 429

        # Exempt endpoint is still reachable and carries no rate headers.
        for _ in range(5):
            r = await client.get("/procs/ingest/logs/stream")
            assert r.status_code == 200
            assert "X-RateLimit-Limit" not in r.headers


@pytest.mark.asyncio
async def test_redis_backend_shares_state_across_replicas(
    fake_cache: Any,
) -> None:
    """MT-215 acceptance: two API replicas behind a load balancer must
    NOT each carry an independent ``per_minute`` budget. We simulate two
    replicas by building two separate FastAPI apps that share the same
    Redis cache singleton; the cap must be enforced *globally* across
    both, not per-app.

    Pre-fix, the ``memory`` backend's process-local ``dict`` made
    ``effective_cap = per_minute × replica_count`` — exactly the
    multi-replica trap MT-215 closes.
    """
    cap = 4
    app_a = _make_app(per_minute=cap, backend="redis")
    app_b = _make_app(per_minute=cap, backend="redis")
    transport_a = httpx.ASGITransport(app=app_a)
    transport_b = httpx.ASGITransport(app=app_b)
    async with (
        httpx.AsyncClient(
            transport=transport_a,
            base_url="http://test",
        ) as client_a,
        httpx.AsyncClient(
            transport=transport_b,
            base_url="http://test",
        ) as client_b,
    ):
        # Alternate between "replicas" so the Redis ZSET sees both.
        statuses: list[int] = []
        for i in range(cap * 2):
            client = client_a if i % 2 == 0 else client_b
            statuses.append((await client.get("/health")).status_code)
    # Exactly ``cap`` 200s and the rest 429s — replicas share the budget.
    ok_count = sum(1 for s in statuses if s == 200)
    blocked_count = sum(1 for s in statuses if s == 429)
    assert ok_count == cap, statuses
    assert blocked_count == cap, statuses


@pytest.mark.asyncio
async def test_redis_backend_falls_back_to_memory_when_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When Redis is offline the middleware degrades to memory + serves.

    Acceptance from MT-215: a Redis outage produces a degraded log line
    but never 503s the surface. We pin the Redis backend explicitly,
    null out the cache client, and the cap still fires (just per-
    replica, which is the documented trade-off on degraded mode).
    """
    from core.cache.redis_helper import cache as _cache

    saved_client = _cache.client
    saved_connected = _cache.connected
    _cache.client = None
    _cache.connected = False

    async def _fail_connect() -> None:
        raise RuntimeError("redis.unavailable")

    monkeypatch.setattr(_cache, "connect", _fail_connect)
    try:
        app = _make_app(per_minute=2, backend="redis")
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            responses = [await client.get("/health") for _ in range(3)]
        statuses = [r.status_code for r in responses]
        # Two pass, third 429s — memory window enforced per replica.
        assert statuses == [200, 200, 429], statuses
    finally:
        _cache.client = saved_client
        _cache.connected = saved_connected
