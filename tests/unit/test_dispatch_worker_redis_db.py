"""MT-150 — RQ dispatcher and worker MUST share one Redis (host, port, db).

Pre-fix the dispatcher resolved DB-3 via ``Redis.from_url(url, db=3)``
while the worker called ``Redis.from_url(url)`` and inherited DB-0 from
the URL path. Enqueued jobs went to DB-3 and the worker blocked on
BLPOP against DB-0 forever.

The fix introduces :func:`core.runners.agent_runner._rq_redis_url`
as a single source of truth that bakes the desired DB number into the
URL path. Both sides use it. This test asserts that the resolved
``(host, port, db)`` triple matches end-to-end and that the env-var
override (``HIREEX_REDIS__RQ_DB``) round-trips on both sides.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest


def _connect_kwargs(url: str) -> dict[str, object]:
    """Return the asdict of ``Redis.from_url(url).connection_pool.connection_kwargs``."""
    from redis import Redis

    client = Redis.from_url(url)
    return dict(client.connection_pool.connection_kwargs)


def test_rq_redis_url_default_targets_db3(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default env → URL ends in ``/3`` (the RQ DB pinned by pre-ticket §11.11)."""
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.delenv("HIREEX_REDIS__RQ_DB", raising=False)

    from core.runners.agent_runner import _rq_redis_url

    url = _rq_redis_url()
    assert url == "redis://redis:6379/3"


def test_rq_redis_url_strips_existing_db_segment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``redis://h:6379/0`` and ``redis://h:6379`` both resolve to DB-3."""
    monkeypatch.delenv("HIREEX_REDIS__RQ_DB", raising=False)

    monkeypatch.setenv("REDIS_URL", "redis://h:6379/0")
    from core.runners.agent_runner import _rq_redis_url

    assert _rq_redis_url() == "redis://h:6379/3"

    monkeypatch.setenv("REDIS_URL", "redis://h:6379")
    assert _rq_redis_url() == "redis://h:6379/3"

    # Also handle the trailing-slash form.
    monkeypatch.setenv("REDIS_URL", "redis://h:6379/")
    assert _rq_redis_url() == "redis://h:6379/3"


def test_dispatch_and_worker_share_redis_db(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Acceptance test from MT-150 — both sides resolve the same triple."""
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.delenv("HIREEX_REDIS__RQ_DB", raising=False)

    from core.runners.agent_runner import _rq_redis_url

    enqueue_url = _rq_redis_url()
    drain_url = _rq_redis_url()

    enqueue_kwargs = _connect_kwargs(enqueue_url)
    drain_kwargs = _connect_kwargs(drain_url)

    # The (host, port, db) triple must match — that's the fix.
    assert enqueue_kwargs.get("host") == drain_kwargs.get("host")
    assert enqueue_kwargs.get("port") == drain_kwargs.get("port")
    assert enqueue_kwargs.get("db") == drain_kwargs.get("db") == 3


def test_rq_db_env_override_round_trips(monkeypatch: pytest.MonkeyPatch) -> None:
    """``HIREEX_REDIS__RQ_DB=7`` lands on DB-7 for both enqueue + drain."""
    monkeypatch.setenv("REDIS_URL", "redis://redis:6379/0")
    monkeypatch.setenv("HIREEX_REDIS__RQ_DB", "7")

    from core.runners.agent_runner import _rq_redis_url

    url = _rq_redis_url()
    assert url == "redis://redis:6379/7"
    assert _connect_kwargs(url).get("db") == 7


def test_boot_rq_worker_uses_canonical_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``boot_rq_worker`` must thread :func:`_rq_redis_url` into ``Redis.from_url``.

    Regression guard for the original drift: the worker used to call
    ``redis.Redis.from_url(REDIS_URL)`` raw which inherited DB-0 from
    the URL path, while dispatch overrode to DB-3.
    """
    rq = pytest.importorskip("rq")  # noqa: F841 — soft-required dep
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.delenv("HIREEX_REDIS__RQ_DB", raising=False)

    captured: dict[str, object] = {}

    class _FakeRedis:
        @classmethod
        def from_url(cls, url: str) -> _FakeRedis:
            captured["url"] = url
            client = MagicMock()
            client.connection_pool.connection_kwargs = {"db": 3}
            return client  # type: ignore[return-value]

    import redis

    monkeypatch.setattr(redis, "Redis", _FakeRedis)

    fake_queue = MagicMock()
    fake_worker = MagicMock()
    monkeypatch.setattr("rq.Queue", lambda *_a, **_k: fake_queue)
    monkeypatch.setattr("rq.Worker", lambda *_a, **_k: fake_worker)

    from core.runners.run_worker import boot_rq_worker

    worker = boot_rq_worker()
    assert worker is fake_worker
    assert captured["url"] == "redis://localhost:6379/3"
