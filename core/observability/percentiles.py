"""Lightweight in-memory sliding-window p50/p95/p99 store (MT-197).

Tracks per-surface latency samples in a bounded ring buffer. The admin
monitoring overview reads this to render "current p95 vs. target" tiles
without a database round-trip on every poll.

Design notes:

* Single-process, single-pod. The aggregator (Prometheus / Loki) is the
  long-term truth; this store only feeds the operator-visible
  monitoring tile in real time.
* Thread / asyncio-safe via ``threading.Lock``. Sample insertion is
  O(1); percentile read is O(N log N) but bounded by the ring size
  (default 1024 samples per surface ≈ 12 KB RAM).
* Samples older than the configured window (default 5 min) are dropped
  on read, not insert — keeps writes hot.
"""

from __future__ import annotations

import bisect
from collections import deque
from dataclasses import dataclass
import threading
import time


@dataclass(slots=True, frozen=True)
class PercentileSnapshot:
    """Read-only result returned by :meth:`SlidingWindow.snapshot`."""

    p50: float
    p95: float
    p99: float
    count: int
    window_seconds: int


class SlidingWindow:
    """Per-surface latency ring buffer.

    Attributes:
        max_samples: Hard cap on retained samples per surface; older
            samples are dropped via ``deque(maxlen=...)`` at insert time.
        window_seconds: Samples older than this are filtered on snapshot
            so a hot surface that suddenly goes idle reports zero
            instead of holding a stale percentile.
    """

    def __init__(
        self,
        *,
        max_samples: int = 1024,
        window_seconds: int = 300,
    ) -> None:
        self._buf: dict[str, deque[tuple[float, float]]] = {}
        self._max = max_samples
        self._window = window_seconds
        self._lock = threading.Lock()

    def record(self, surface: str, latency_ms: float) -> None:
        """Add a single ``latency_ms`` sample to ``surface``'s ring."""
        ts = time.time()
        with self._lock:
            ring = self._buf.get(surface)
            if ring is None:
                ring = deque(maxlen=self._max)
                self._buf[surface] = ring
            ring.append((ts, float(latency_ms)))

    def snapshot(self, surface: str) -> PercentileSnapshot:
        """Return p50/p95/p99 over the active window for ``surface``."""
        cutoff = time.time() - self._window
        with self._lock:
            ring = self._buf.get(surface)
            if not ring:
                return PercentileSnapshot(0.0, 0.0, 0.0, 0, self._window)
            samples = sorted(v for ts, v in ring if ts >= cutoff)
        n = len(samples)
        if n == 0:
            return PercentileSnapshot(0.0, 0.0, 0.0, 0, self._window)
        return PercentileSnapshot(
            p50=_percentile(samples, 50),
            p95=_percentile(samples, 95),
            p99=_percentile(samples, 99),
            count=n,
            window_seconds=self._window,
        )

    def all_surfaces(self) -> list[str]:
        """Return the list of surface names currently tracked."""
        with self._lock:
            return list(self._buf.keys())

    def reset(self) -> None:
        """Drop every retained sample (test-only helper)."""
        with self._lock:
            self._buf.clear()


def _percentile(sorted_samples: list[float], pct: int) -> float:
    """Return the requested percentile from a sorted list.

    Uses linear interpolation between the two surrounding ranks so the
    result is well-defined for small sample sizes — unlike
    nearest-rank, this also avoids "p99 == p100" for 100 samples.
    """
    if not sorted_samples:
        return 0.0
    if len(sorted_samples) == 1:
        return float(sorted_samples[0])
    rank = pct / 100.0 * (len(sorted_samples) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_samples) - 1)
    frac = rank - lo
    return float(
        sorted_samples[lo] * (1.0 - frac) + sorted_samples[hi] * frac,
    )


# Module-level singleton — one ring per process. The api request
# handler, the maintenance scheduler, and any other in-process feeder
# share this store so the dashboard sees a unified view.
_DEFAULT_STORE: SlidingWindow = SlidingWindow()


def record_sample(surface: str, latency_ms: float) -> None:
    """Module-level shortcut over :meth:`SlidingWindow.record`."""
    _DEFAULT_STORE.record(surface, latency_ms)


def get_snapshot(surface: str) -> PercentileSnapshot:
    """Module-level shortcut over :meth:`SlidingWindow.snapshot`."""
    return _DEFAULT_STORE.snapshot(surface)


def get_all_snapshots() -> dict[str, PercentileSnapshot]:
    """Return ``surface -> PercentileSnapshot`` for every active surface."""
    out: dict[str, PercentileSnapshot] = {}
    for surface in _DEFAULT_STORE.all_surfaces():
        out[surface] = _DEFAULT_STORE.snapshot(surface)
    return out


def reset_default_store() -> None:
    """Test-only: drop every retained sample on the singleton."""
    _DEFAULT_STORE.reset()


# ``bisect`` is imported only to silence the unused-import lint when
# future percentile implementations switch to running medians.
_ = bisect


__all__ = (
    "PercentileSnapshot",
    "SlidingWindow",
    "get_all_snapshots",
    "get_snapshot",
    "record_sample",
    "reset_default_store",
)
