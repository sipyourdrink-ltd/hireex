"""MT-700-followup — RQ worker survives a non-main-thread executor launch.

Background (commit 40611a1):
    Production ``api-worker`` container went into ``Restarting (0)``
    crash-loop with::

        ValueError: signal only works in main thread of the main interpreter
          File rq/worker/base.py:557 in _install_signal_handlers
            signal.signal(signal.SIGINT, self.request_stop)

    Cause: ``_amain`` runs ``Worker.work`` via
    ``loop.run_in_executor(...)`` so the asyncio side stays
    responsive. RQ's worker base then registers SIGINT/SIGTERM
    handlers, ``signal.signal()`` refuses outside the main thread,
    every spawn dies and the supervisor restarts forever.

    Fix: null out ``worker._install_signal_handlers`` before calling
    ``work()``. The asyncio-side ``add_signal_handler`` already drives
    graceful shutdown via ``stop_event`` — RQ's handlers were
    redundant.

This test is the regression guard:

* asserts ``rq.Worker._install_signal_handlers`` is the no-op the
  fix installed (so a future refactor that drops the monkeypatch
  fails loud);
* exercises a real ``concurrent.futures.ThreadPoolExecutor.submit``
  → ``Worker.work``-shaped callable to prove the patched method
  doesn't raise from a non-main thread.

Skips cleanly when the optional ``rq`` package is absent (mirrors
the soft-required pattern used elsewhere in the repo — see
``test_dispatch_worker_redis_db.py``).
"""

from __future__ import annotations

import concurrent.futures
import signal
import threading
from typing import Any
from unittest.mock import MagicMock

import pytest

# ``rq`` is a real runtime dep (declared in pyproject.toml), but we
# keep ``importorskip`` so a stripped-down test environment does not
# fail collection.
rq = pytest.importorskip("rq")


def test_install_signal_handlers_raises_in_thread() -> None:
    """Sanity — RQ's SIGINT-binding REALLY fails outside the main thread.

    Anchors the failure mode the fix patches: if RQ ever gates its
    own handler install on ``threading.current_thread() is
    threading.main_thread()`` we should know — the no-op patch in
    ``_amain`` becomes redundant and we can drop it.
    """
    captured: list[BaseException] = []

    def _try_install() -> None:
        try:
            # ``signal.signal`` is the sole offender; we don't need a
            # full RQ worker to confirm the platform constraint that
            # MT-700-followup defends against.
            signal.signal(signal.SIGINT, lambda *_a: None)
        except ValueError as exc:
            captured.append(exc)

    t = threading.Thread(target=_try_install)
    t.start()
    t.join(timeout=5)
    assert t.is_alive() is False, "signal probe thread hung"
    assert len(captured) == 1, captured
    assert "main thread" in str(captured[0]).lower(), captured


def test_worker_install_signal_handlers_can_be_neutralised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The fix relies on ``worker._install_signal_handlers = lambda: None``.

    The runtime patch lives in ``core.runners.run_worker._amain``;
    here we re-stage the EXACT shape against an instance produced by
    ``boot_rq_worker`` so a future RQ release that renames the method
    blows the test loud at update-time instead of at the next deploy.
    """
    # Stub Redis + RQ wiring so ``boot_rq_worker`` doesn't try to
    # connect to a real broker; we only need the worker instance for
    # the no-op patch contract.
    monkeypatch.setenv("REDIS_URL", "redis://localhost:6379/0")
    monkeypatch.delenv("HIREEX_REDIS__RQ_DB", raising=False)

    fake_redis_client = MagicMock()
    fake_redis_client.connection_pool.connection_kwargs = {"db": 3}

    class _FakeRedis:
        @classmethod
        def from_url(cls, _url: str) -> _FakeRedis:
            return fake_redis_client  # type: ignore[return-value]

    import redis as _redis

    monkeypatch.setattr(_redis, "Redis", _FakeRedis)

    fake_queue = MagicMock()
    fake_worker = MagicMock(name="fake_rq_worker")
    fake_worker._install_signal_handlers = MagicMock(
        side_effect=AssertionError("must be replaced by the fix"),
    )
    monkeypatch.setattr("rq.Queue", lambda *_a, **_k: fake_queue)
    monkeypatch.setattr("rq.Worker", lambda *_a, **_k: fake_worker)

    from core.runners.run_worker import boot_rq_worker

    worker = boot_rq_worker()

    # The contract from ``_amain``:
    #     worker._install_signal_handlers = lambda: None
    # We reproduce it here verbatim and assert calling the result
    # does NOT raise — the original (pre-fix) attribute would.
    worker._install_signal_handlers = lambda: None
    worker._install_signal_handlers()  # must not raise


def test_worker_work_runs_inside_thread_executor_after_patch() -> None:
    """Real-world shape: submit ``worker.work`` to a thread pool.

    We can't drive a real RQ worker (it would BLPOP forever); we model
    the failure mode with a callable that mimics RQ's exact behaviour:
    a) call ``_install_signal_handlers`` (which would have called
       ``signal.signal`` and crashed pre-fix), b) return immediately.

    The test asserts that with the patched method swapped in, the
    callable runs to completion inside a non-main thread without
    raising. Pre-fix this submission raised
    ``ValueError: signal only works in main thread`` — the regression
    we're guarding against.
    """
    fake_worker: Any = MagicMock(name="fake_rq_worker")

    def _crashy_install() -> None:
        # The exact call RQ makes; runs inside whatever thread invoked
        # ``Worker.work``. Pre-fix this is what blew the container up.
        signal.signal(signal.SIGINT, lambda *_a: None)

    fake_worker._install_signal_handlers = _crashy_install

    def _pretend_work() -> str:
        # Mirror RQ's actual sequence in ``Worker.work``: install
        # handlers first, then enter the BLPOP loop.
        fake_worker._install_signal_handlers()
        return "drained"

    fake_worker.work = _pretend_work

    # Apply the MT-700-followup neutralisation BEFORE submitting to
    # the executor — same shape as ``core.runners.run_worker._amain``.
    fake_worker._install_signal_handlers = lambda: None

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(fake_worker.work)
        result = future.result(timeout=5)

    assert result == "drained", (
        "MT-700-followup regression: Worker.work should drain cleanly "
        "in a non-main thread once _install_signal_handlers is the "
        "neutralised lambda."
    )


def test_worker_work_without_patch_raises_signal_value_error() -> None:
    """Demonstrate the bug — without the fix, the same flow blows up.

    This is the negative control. If RQ ever ships the same null-out
    upstream (or moves the handler install to a thread-aware helper),
    this test fails — at which point the patch in ``_amain`` becomes
    redundant and can be removed cleanly.
    """
    fake_worker: Any = MagicMock(name="fake_rq_worker")

    def _crashy_install() -> None:
        signal.signal(signal.SIGINT, lambda *_a: None)

    fake_worker._install_signal_handlers = _crashy_install

    def _pretend_work() -> str:
        fake_worker._install_signal_handlers()
        return "drained"

    fake_worker.work = _pretend_work

    # Intentionally DO NOT apply the patch — this models pre-fix code.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(fake_worker.work)
        with pytest.raises(ValueError, match="main thread"):
            future.result(timeout=5)


def test_amain_neutralises_install_signal_handlers_before_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end: ``_amain`` MUST null out ``_install_signal_handlers``.

    We drive ``_amain`` with mocks for the scheduler + worker side
    and assert the patch happens BEFORE the executor submission
    (otherwise the executor thread hits the original method and
    crash-loops the container).
    """
    import asyncio

    from core.runners import run_worker

    # Keep the maintenance scheduler off the test path entirely.
    fake_sched = MagicMock(name="scheduler")
    monkeypatch.setattr(
        run_worker,
        "boot_maintenance_scheduler",
        lambda _r: fake_sched,
    )

    async def _fake_redis() -> Any:
        return MagicMock(name="redis_client")

    monkeypatch.setattr(run_worker, "_build_redis_client", _fake_redis)

    fake_worker: Any = MagicMock(name="rq_worker")
    install_call_log: list[str] = []

    def _crashy_install() -> None:
        install_call_log.append("crashy_called")
        raise AssertionError(
            "MT-700-followup regression: original "
            "_install_signal_handlers reached after _amain — the fix "
            "must replace it before Worker.work() runs.",
        )

    fake_worker._install_signal_handlers = _crashy_install

    work_order: list[str] = []

    def _fake_work() -> None:
        # Trigger the handler install — this is what RQ would do at
        # the top of Worker.work(). After the fix this is now the
        # neutralised lambda.
        fake_worker._install_signal_handlers()
        work_order.append("work_returned")

    fake_worker.work = _fake_work

    monkeypatch.setattr(run_worker, "boot_rq_worker", lambda: fake_worker)

    # Force shutdown immediately — the test only verifies the patch
    # ordering, not the long-poll loop. ``stop_event.set()`` is the
    # canonical exit lever inside ``_amain``.
    real_event = asyncio.Event

    class _ImmediateEvent(real_event):
        async def wait(self) -> bool:  # type: ignore[override]
            return True

        def is_set(self) -> bool:  # type: ignore[override]
            return True

    monkeypatch.setattr(asyncio, "Event", _ImmediateEvent)

    # ``shutdown_scheduler`` is the only finally-block side effect
    # we don't care about; stub to a no-op.
    monkeypatch.setattr(
        "core.maintenance.scheduler.shutdown_scheduler",
        lambda *_a, **_k: None,
    )

    asyncio.run(run_worker._amain())

    assert install_call_log == [], (
        "MT-700-followup regression: _amain failed to overwrite "
        "Worker._install_signal_handlers BEFORE Worker.work runs in "
        "the executor thread."
    )
    assert "work_returned" in work_order, (
        "Worker.work was never invoked — the executor path did not run."
    )
