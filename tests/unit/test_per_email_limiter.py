"""MT-65 regression — replica-safe magic-link limiter + canonical mailbox keys.

The previous limiter was process-local: ``api: deploy: replicas: 2``
silently doubled the per-email cap, and ``defaultdict(deque)`` leaked
RAM unbounded when an attacker fired random ``<x>@<y>.tld`` strings.
This test suite locks in:

* canonicalisation (Gmail plus-tag + dots collapse to one bucket),
* fallback in-memory window is LRU-bounded so RAM cannot leak,
* the Redis path uses a sorted-set sliding window (multi-replica safe).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from api.middleware import rate_limiter as rl


# ---------------------------------------------------------------------
# Canonicalisation
# ---------------------------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("firstlast@gmail.com", "firstlast@gmail.com"),
        ("FirstLast@gmail.com", "firstlast@gmail.com"),
        ("FIRSTLAST@GMAIL.COM", "firstlast@gmail.com"),
        ("first.last+1@gmail.com", "firstlast@gmail.com"),
        ("first.last+tag@gmail.com", "firstlast@gmail.com"),
        ("f.i.r.s.t.last@gmail.com", "firstlast@gmail.com"),
        ("FirstLast.@gmail.com", "firstlast@gmail.com"),
        ("first.last@googlemail.com", "firstlast@gmail.com"),
        # Non-Gmail: dots are preserved (provider-significant) but
        # plus-tag is still stripped (the most common abuse pattern).
        ("user1+spam@example.com", "user1@example.com"),
        ("first.last@example.com", "first.last@example.com"),
        ("USER1@EXAMPLE.COM", "user1@example.com"),
        # Empty / malformed input falls through cleanly.
        ("", ""),
        ("notanemail", "notanemail"),
    ],
)
def test_normalize_email_for_quota(raw: str, expected: str) -> None:
    assert rl._normalize_email_for_quota(raw) == expected


# ---------------------------------------------------------------------
# In-memory fallback bounding
# ---------------------------------------------------------------------
def test_memory_limit_check_evicts_oldest_when_over_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bounded LRU prevents the random-email DoS that grew RAM unbounded."""
    monkeypatch.setattr(rl, "_EMAIL_FALLBACK_MAX_KEYS", 3)
    rl._reset_email_limiter()
    now = 1_000_000.0
    rl._memory_limit_check("a@example.com", now)
    rl._memory_limit_check("b@example.com", now)
    rl._memory_limit_check("c@example.com", now)
    rl._memory_limit_check("d@example.com", now)  # forces eviction of "a"
    assert "a@example.com" not in rl._email_windows
    assert "d@example.com" in rl._email_windows
    assert len(rl._email_windows) == 3


def test_memory_limit_check_lru_touch_keeps_active_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rl, "_EMAIL_FALLBACK_MAX_KEYS", 2)
    rl._reset_email_limiter()
    now = 1_000_000.0
    rl._memory_limit_check("a@example.com", now)
    rl._memory_limit_check("b@example.com", now)
    rl._memory_limit_check("a@example.com", now)  # bumps "a" to most-recent
    rl._memory_limit_check("c@example.com", now)  # evicts oldest = "b"
    assert "a@example.com" in rl._email_windows
    assert "b@example.com" not in rl._email_windows
    assert "c@example.com" in rl._email_windows


def test_memory_limit_check_count_grows_then_caps() -> None:
    rl._reset_email_limiter()
    now = 1_000_000.0
    results = [rl._memory_limit_check("x@example.com", now + i) for i in range(7)]
    assert [count for count, _ in results] == [1, 2, 3, 4, 5, 6, 7]
    # The oldest timestamp in the window (for retry-after) stays the first hit.
    assert {oldest for _, oldest in results} == {now}


# ---------------------------------------------------------------------
# Redis path
# ---------------------------------------------------------------------
@pytest.mark.asyncio
async def test_redis_path_uses_sorted_set_pipeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Confirm the Redis branch fires the five-step pipeline once.

    A multi-replica deploy needs a single shared store: the test makes
    sure the limiter actually talks to Redis (not just the in-memory
    fallback) when a connected client is available.
    """
    pipe = MagicMock()
    pipe.zremrangebyscore = MagicMock()
    pipe.zadd = MagicMock()
    pipe.zcard = MagicMock()
    pipe.expire = MagicMock()
    pipe.zrange = MagicMock()
    # zcard's value lands at index 2, the oldest (member, score) at index 4.
    pipe.execute = AsyncMock(
        return_value=[3, 1, 3, 1, [(b"999990.000000", 999_990.0)]],
    )

    fake_client = MagicMock()
    fake_client.pipeline = MagicMock(return_value=pipe)

    fake_cache = MagicMock()
    fake_cache.client = fake_client
    fake_cache.connected = True

    monkeypatch.setattr(
        "core.cache.redis_helper.cache",
        fake_cache,
        raising=True,
    )

    result = await rl._redis_limit_check("auth:link:user1@example.com", 1_000_000.0)
    assert result == (3, 999_990.0)
    pipe.zremrangebyscore.assert_called_once()
    pipe.zadd.assert_called_once()
    pipe.zcard.assert_called_once()
    pipe.expire.assert_called_once()
    pipe.zrange.assert_called_once()


@pytest.mark.asyncio
async def test_redis_path_returns_minus_one_on_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Redis outage falls back to the in-memory limiter, never raises."""
    fake_cache = MagicMock()
    fake_cache.client = None
    fake_cache.connected = False
    fake_cache.connect = AsyncMock(side_effect=RuntimeError("redis down"))
    monkeypatch.setattr(
        "core.cache.redis_helper.cache",
        fake_cache,
        raising=True,
    )
    assert await rl._redis_limit_check("k", 0) == (-1, None)


@pytest.mark.asyncio
async def test_per_email_limiter_buckets_gmail_variants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``first.last+1`` and ``f.i.r.s.t.last`` share a quota bucket with ``firstlast``."""
    # Force the in-memory path for this test — Redis would also
    # canonicalise via the same _normalize_email_for_quota helper.
    fake_cache = MagicMock()
    fake_cache.client = None
    fake_cache.connected = False
    fake_cache.connect = AsyncMock(side_effect=RuntimeError("no redis"))
    monkeypatch.setattr(
        "core.cache.redis_helper.cache",
        fake_cache,
        raising=True,
    )
    rl._reset_email_limiter()

    class _P:
        email: str

        def __init__(self, e: str) -> None:
            self.email = e

    variants = [
        "firstlast@gmail.com",
        "FirstLast@gmail.com",
        "first.last+1@gmail.com",
        "f.i.r.s.t.last@gmail.com",
        "first.last@googlemail.com",
    ]
    for v in variants:
        await rl.per_email_limiter(_P(v))
    # 6th call into the same bucket must 429 — the cap is 5 and the
    # post-add count of the 6th becomes 6.
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as excinfo:
        await rl.per_email_limiter(_P("first.last+tag@gmail.com"))
    assert excinfo.value.status_code == 429
