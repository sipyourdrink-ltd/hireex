"""MT-598 — eager Redis connect at lifespan + race-free connect lock.

Pre-fix the FastAPI lifespan never called ``cache.connect()``; the
first request paid the round-trip and concurrent first-touches each
replaced ``self.client`` (leaking the prior client). The fix:

1. Serialize ``connect()`` behind an ``asyncio.Lock`` so a concurrent
   burst lands exactly one client.
2. Wire ``await cache.connect()`` into the ``api.main`` lifespan so
   the boot path warms the singleton; failure logs at WARN with
   ``redis.connect_failed`` and degrades silently (helpers still
   no-op when client is ``None``).

These tests assert both contracts against ``fakeredis.aioredis``.
"""

from __future__ import annotations

import asyncio
import inspect
from unittest.mock import patch

import fakeredis.aioredis as fakeredis
import pytest

from core.cache.redis_helper import RedisCache


@pytest.mark.asyncio
async def test_concurrent_connect_lands_single_client() -> None:
    """10 parallel ``connect()`` calls must produce exactly ONE client.

    Pre-MT-598 each call replaced ``self.client`` and ``self.connected``;
    the lock funnels the race into a single connect.
    """
    rc = RedisCache()

    call_count = 0
    real_from_url = fakeredis.FakeRedis

    def _wrapped_from_url(url: str, *_a, **_kw):
        nonlocal call_count
        call_count += 1
        return real_from_url()

    with patch("core.cache.redis_helper.redis.from_url", _wrapped_from_url):
        await asyncio.gather(*(rc.connect() for _ in range(10)))

    assert rc.connected is True
    assert rc.client is not None
    assert call_count == 1, f"MT-598: expected 1 connect call, got {call_count}"
    await rc.client.aclose()


@pytest.mark.asyncio
async def test_connect_failure_logs_structured_tag(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failing connect emits a ``redis.connect_failed`` WARN line.

    Operator-grep contract: the silent fail-open state must leave at
    least one structured artefact so it's discoverable in logs.
    """
    rc = RedisCache()
    rc.redis_url = "redis://invalid-host-mt598:6379"

    class _BoomClient:
        async def ping(self) -> None:
            raise ConnectionError("boom")

        async def aclose(self) -> None:
            pass

    with (
        patch(
            "core.cache.redis_helper.redis.from_url",
            return_value=_BoomClient(),
        ),
        caplog.at_level("WARNING", logger="core.cache.redis_helper"),
    ):
        await rc.connect()

    assert rc.connected is False
    assert rc.client is None
    assert any(
        "redis.connect_failed" in record.getMessage() for record in caplog.records
    ), "MT-598: connect failure must emit redis.connect_failed at WARN"


@pytest.mark.asyncio
async def test_connect_idempotent_when_already_connected() -> None:
    """A second ``connect()`` call after success is a no-op fast path."""
    rc = RedisCache()
    rc.client = fakeredis.FakeRedis()
    rc.connected = True

    call_count = 0

    def _wrapped(url: str, *_a, **_kw):
        nonlocal call_count
        call_count += 1
        return fakeredis.FakeRedis()

    with patch("core.cache.redis_helper.redis.from_url", _wrapped):
        await rc.connect()

    assert call_count == 0, (
        "MT-598: connect() while already connected must short-circuit"
    )
    await rc.client.aclose()


def test_lifespan_calls_cache_connect() -> None:
    """Static guard: the FastAPI lifespan body must invoke cache.connect().

    Without this, a future refactor could silently drop the eager
    connect and reintroduce the cold-start race / fail-open silence.
    """
    from api import main as api_main

    src = inspect.getsource(api_main.lifespan)
    assert "cache.connect" in src or "_redis_cache.connect" in src, (
        "MT-598: api.main.lifespan must await cache.connect()"
    )
    assert "cache.close" in src or "_redis_cache.close" in src, (
        "MT-598: api.main.lifespan must close the cache on shutdown"
    )
