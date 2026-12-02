"""Unit tests for ``core.proc_manager.ProcManager``.

We replace the ``python __main__.py <name> <args>`` spawn with a plain
``python -c "..."`` call so tests are self-contained — the HireEx CLI is
not invoked and tests do not depend on the repo's full import tree.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
import time

import pytest

from core import proc_manager
from core.proc_manager import ProcManager


@pytest.fixture(autouse=True)
def _restore_singleton() -> None:
    proc_manager.set_manager(None)


async def _spawn_inline(mgr: ProcManager, name: str, script: str) -> None:
    """Run an inline python script through the manager's reader machinery.

    Bypasses ``ProcManager.start`` so tests do not invoke the real HireEx CLI.
    """
    slot = mgr._get(name)  # type: ignore[attr-defined]
    argv = [sys.executable, "-c", script]
    popen = subprocess.Popen(  # noqa: ASYNC220, S603 — test-only, trusted argv
        argv,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        shell=False,
    )
    slot.popen = popen
    slot.started_at = time.time()
    slot.exit_code = None
    slot.paused = False
    slot.args = ["-c", script]
    slot.lines.clear()

    loop = asyncio.get_running_loop()
    t = threading.Thread(
        target=mgr._reader_loop,  # type: ignore[attr-defined]
        args=(slot, loop),
        daemon=True,
    )
    slot.reader = t
    t.start()


async def test_captures_lines_and_transitions() -> None:
    mgr = ProcManager()
    script = (
        "print('hi', flush=True); import time;"
        " time.sleep(0.05); print('bye', flush=True)"
    )
    await _spawn_inline(mgr, "ingest", script)

    # Drain up to a few seconds for the reader thread + process to finish.
    for _ in range(60):
        await asyncio.sleep(0.05)
        status = mgr.status("ingest")
        if status.state == "exited":
            break

    status = mgr.status("ingest")
    assert status.state == "exited"
    assert status.exit_code == 0
    tail = mgr.tail("ingest", 200)
    text_lines = [ln.text for ln in tail]
    assert "hi" in text_lines
    assert "bye" in text_lines


async def test_double_start_rejected() -> None:
    mgr = ProcManager()
    # Keep the child alive long enough for the second start to observe running.
    script = "import time; time.sleep(1.0)"
    await _spawn_inline(mgr, "ingest", script)
    try:
        with pytest.raises(RuntimeError, match="already running"):
            mgr.start("ingest", ["--dry-run"])
    finally:
        mgr.stop("ingest")


async def test_idle_initial_state() -> None:
    mgr = ProcManager()
    status = mgr.status("score")
    assert status.state == "idle"
    assert status.pid is None
    assert status.exit_code is None
    assert status.args == []


async def test_subscribe_receives_lines() -> None:
    mgr = ProcManager()
    q = mgr.subscribe("ingest")
    script = "print('streamed', flush=True)"
    await _spawn_inline(mgr, "ingest", script)
    got: list[str] = []
    for _ in range(40):
        try:
            ln = await asyncio.wait_for(q.get(), timeout=0.1)
            got.append(ln.text)
            if "streamed" in got:
                break
        except TimeoutError:
            continue
    mgr.unsubscribe("ingest", q)
    assert "streamed" in got


async def test_default_args_match_cli_flags() -> None:
    mgr = ProcManager()
    # The hardcoded ``--source linkedin`` was retired so the ingest
    # proc iterates every provider enabled in /settings (see
    # ``DEFAULT_ARGS`` in ``core/proc_manager.py``).
    assert mgr.default_args("ingest") == ["--limit", "30"]
    # MT-803: ``--one-pass`` wires the supervisor's 5-min cadence to
    # one drain cycle per tick instead of a long-running daemon.
    assert mgr.default_args("score") == [
        "--batch-size",
        "10",
        "--max-concurrent",
        "5",
        "--one-pass",
    ]


async def test_stop_when_not_running_is_noop() -> None:
    mgr = ProcManager()
    status = mgr.stop("ingest")
    assert status.state == "idle"
