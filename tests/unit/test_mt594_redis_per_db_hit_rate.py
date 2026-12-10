"""MT-594 — per-DB sliding-window hit-rate labels.

Pre-MT-594 the admin redis surface pinned its connection to DB-3 and
reported a single global ``keyspace_hits / misses`` rate. The cache
helper writes to DB-0 while RQ writes to DB-3; the global rate was
dominated by RQ heartbeats and the genuine cache hit-rate was buried.
The fix splits the snapshot bookkeeping per-DB and emits two labels
(``db0_hit_rate_*`` and ``db3_hit_rate_*``) so operators can read the
cache surface independent of the queue.
"""

from __future__ import annotations

import time

import pytest

from core.admin import monitoring


@pytest.fixture(autouse=True)
def _reset_snapshots() -> None:
    """Wipe the in-process snapshot dict between tests."""
    monitoring._REDIS_LAST_SNAPSHOTS.clear()
    monitoring._REDIS_LAST_SNAPSHOTS.update(
        {
            0: {"ts": 0.0, "hits": 0, "misses": 0},
            3: {"ts": 0.0, "hits": 0, "misses": 0},
        },
    )


def test_first_call_emits_lifetime_label() -> None:
    """Cold snapshot has no prior sample so the helper falls back to lifetime."""
    label = monitoring._hit_rate_label(0, hits=300, misses=100)
    assert label.startswith("db0_hit_rate_lifetime=")
    assert "75.0%" in label


def test_second_call_emits_window_label() -> None:
    """Two consecutive samples build a window the operator can read."""
    monitoring._hit_rate_label(0, hits=100, misses=100)  # warm-up
    time.sleep(0.01)
    label = monitoring._hit_rate_label(0, hits=200, misses=150)
    assert label.startswith("db0_hit_rate_window=")
    # Window delta: hits +100, misses +50 -> 100/150 = 66.7%.
    assert "66.7%" in label


def test_per_db_snapshots_are_independent() -> None:
    """A bursty queue must NOT skew the cache window and vice versa."""
    monitoring._hit_rate_label(0, hits=10, misses=0)
    monitoring._hit_rate_label(3, hits=1000, misses=0)
    time.sleep(0.01)
    cache_label = monitoring._hit_rate_label(0, hits=20, misses=10)
    queue_label = monitoring._hit_rate_label(3, hits=2000, misses=2000)
    # Cache delta: 10 hits, 10 misses -> 50%.
    assert "50.0%" in cache_label
    # Queue delta: 1000 hits, 2000 misses -> 33.3%.
    assert "33.3%" in queue_label


def test_redis_db_helpers_read_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_redis_db_cache`` reads trailing /N from ``REDIS_URL``."""
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    assert monitoring._redis_db_cache() == 0
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/2")
    assert monitoring._redis_db_cache() == 2
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379")
    # No suffix -> default to 0.
    assert monitoring._redis_db_cache() == 0


def test_redis_db_queue_reads_rq_db(monkeypatch: pytest.MonkeyPatch) -> None:
    """``_redis_db_queue`` reads ``HIREEX_REDIS__RQ_DB`` (default 3)."""
    monkeypatch.setenv("HIREEX_REDIS__RQ_DB", "5")
    assert monitoring._redis_db_queue() == 5
    monkeypatch.delenv("HIREEX_REDIS__RQ_DB", raising=False)
    assert monitoring._redis_db_queue() == 3
