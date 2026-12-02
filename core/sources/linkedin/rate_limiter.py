"""Async token-bucket rate limiter for LinkedIn calls.

Ported from ``cloned/linkedin-mcp-pro-max/src/api/helpers/rate_limiter.py:11-38``.
Stdlib only; no project imports. See ticket T-301 / ADR-010.
"""

from __future__ import annotations

import asyncio
import time


class AsyncTokenBucket:
    """Token-bucket rate limiter for async code.

    Refills ``per_minute`` tokens every 60 seconds. ``acquire()`` blocks until
    a token is available and then consumes one.
    """

    def __init__(self, per_minute: int = 30) -> None:
        if per_minute <= 0:
            raise ValueError("per_minute must be positive")
        self._rate = float(per_minute)
        self._tokens = float(per_minute)
        self._max_tokens = float(per_minute)
        self._last_refill = time.monotonic()
        self._lock = asyncio.Lock()

    @property
    def tokens(self) -> float:
        """Current token count (snapshot — not refilled by this read)."""
        return self._tokens

    async def acquire(self) -> None:
        """Block until a rate-limit token is available, then consume one."""
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_refill
            # Refill proportionally to elapsed time.
            self._tokens = min(
                self._max_tokens,
                self._tokens + elapsed * (self._rate / 60.0),
            )
            self._last_refill = now

            if self._tokens < 1.0:
                wait_time = (1.0 - self._tokens) / (self._rate / 60.0)
                await asyncio.sleep(wait_time)
                self._tokens = 0.0
            else:
                self._tokens -= 1.0
