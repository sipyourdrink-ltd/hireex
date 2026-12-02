"""Process manager for ``/procs`` — owns ``ingest`` and ``score`` subprocesses.

A singleton that spawns ``python __main__.py <name> <args...>`` (never via a
shell) and exposes start/stop/pause/resume/status + a line-level log fan-out.
Each slot has a 500-line ring buffer plus a set of asyncio queues that receive
every new line for live SSE streaming. A single daemon reader thread per
process drains ``popen.stdout`` line-by-line and pushes to the ring + to each
subscriber via ``loop.call_soon_threadsafe``. Pause/resume use SIGSTOP/SIGCONT
(macOS/Linux only — fine for the dev box).

Transience note: ``uvicorn --reload`` recreates the app on every edit, which
discards the manager singleton and its children. That is acceptable for v1;
restart the stream from the UI after a reload.
"""

from __future__ import annotations

import asyncio
from collections import deque
import contextlib
from dataclasses import dataclass, field
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from typing import Literal

ProcName = Literal["ingest", "score", "verify"]
ProcState = Literal["idle", "running", "paused", "exited"]

ALLOWED_NAMES: tuple[ProcName, ...] = ("ingest", "score", "verify")
MAX_LINES = 500
STOP_GRACE_SECS = 5.0
DEFAULT_ARGS: dict[ProcName, list[str]] = {
    # No ``--source`` → ``ingest_command`` iterates every provider
    # enabled in /settings and runs them concurrently via
    # ``asyncio.gather``, so the settings toggles decide which
    # adapters run.
    "ingest": ["--limit", "30"],
    # MT-803: ``--one-pass`` drains exactly one batch then exits, so
    # the supervisor's 5-min cadence (api/supervisor._DEFAULT_INTERVALS)
    # actually bites — pre-fix the proc looped forever inside one tick
    # and the inner-poll-cap fired as a band-aid for a daemon that
    # never returned. Each tick now spawns ``score --one-pass``, runs
    # one drain, exits cleanly, and the next tick re-launches.
    "score": ["--batch-size", "10", "--max-concurrent", "5", "--one-pass"],
    # ``verify`` re-checks live URLs and flips closed / 404 rows out of
    # the open queue. Conservative defaults — this is a maintenance
    # pass, not a scrape. See ``flows/verify_jobs.py`` for semantics.
    "verify": ["--batch-size", "50", "--max-concurrent", "8"],
}
_REPO_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class LogLine:
    ts: float
    text: str

    def as_dict(self) -> dict[str, float | str]:
        return {"ts": self.ts, "text": self.text}


@dataclass
class ProcStatus:
    name: ProcName
    state: ProcState
    pid: int | None
    started_at: float | None
    exit_code: int | None
    args: list[str]

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "state": self.state,
            "pid": self.pid,
            "started_at": self.started_at,
            "exit_code": self.exit_code,
            "args": list(self.args),
        }


@dataclass
class _Slot:
    name: ProcName
    popen: subprocess.Popen[bytes] | None = None
    started_at: float | None = None
    exit_code: int | None = None
    paused: bool = False
    args: list[str] = field(default_factory=list)
    lines: deque[LogLine] = field(default_factory=lambda: deque(maxlen=MAX_LINES))
    subscribers: set[asyncio.Queue[LogLine]] = field(default_factory=set)
    reader: threading.Thread | None = None
    lock: threading.RLock = field(default_factory=threading.RLock)


class ProcManager:
    """Singleton owning the two managed subprocesses."""

    def __init__(self, repo_root: Path | None = None) -> None:
        self._root = Path(repo_root) if repo_root else _REPO_ROOT
        self._slots: dict[ProcName, _Slot] = {n: _Slot(name=n) for n in ALLOWED_NAMES}

    def default_args(self, name: ProcName) -> list[str]:
        return list(DEFAULT_ARGS[name])

    def status(self, name: ProcName) -> ProcStatus:
        slot = self._get(name)
        with slot.lock:
            return ProcStatus(
                name=name,
                state=self._derive_state(slot),
                pid=slot.popen.pid if slot.popen else None,
                started_at=slot.started_at,
                exit_code=slot.exit_code,
                args=list(slot.args),
            )

    def status_all(self) -> list[ProcStatus]:
        return [self.status(n) for n in ALLOWED_NAMES]

    def start(
        self,
        name: ProcName,
        args: list[str] | None = None,
        *,
        env: dict[str, str] | None = None,
    ) -> ProcStatus:
        """Spawn ``python __main__.py <name> <args>``; refuse if already running.

        ``env`` adds variables to the child's environment, e.g. the
        admin-tool marker (:data:`core.llm.impersonation.ADMIN_TOOL_ENV`)
        that limits the child's model work to the acting admin's account.
        """
        slot = self._get(name)
        with slot.lock:
            if slot.popen is not None and slot.popen.poll() is None:
                raise RuntimeError(f"{name} already running (pid={slot.popen.pid})")
            argv = [
                sys.executable,
                str(self._root / "__main__.py"),
                name,
                *(args or DEFAULT_ARGS[name]),
            ]
            # ``start_new_session=True`` isolates the child into its own
            # process group so:
            #   1. The child survives uvicorn --reload worker recycling
            #      (the new worker spawns a fresh manager; the old child
            #      keeps running as an orphan until the OS or user reaps
            #      it) — NOT intentional; prior behavior silently dropped
            #      the Popen handle. Reload users should stop procs via UI
            #      before editing, but this at least stops signal bleed-
            #      through killing the children on every reload.
            #   2. ``stop()`` can SIGTERM the whole group (ingest spawns
            #      requests / asyncio children) via os.killpg, so
            #      grand-children no longer outlive the parent.
            popen = subprocess.Popen(  # noqa: S603 — argv is explicit, shell=False
                argv,
                cwd=str(self._root),
                env={**os.environ, **env} if env else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                shell=False,
                start_new_session=True,
            )
            slot.popen = popen
            slot.started_at = time.time()
            slot.exit_code = None
            slot.paused = False
            slot.args = list(args or DEFAULT_ARGS[name])
            slot.lines.clear()
            # T-505: wipe the session-scope metrics hash + latency list so
            # the first /procs/<name>/metrics poll after start reports
            # zeros, not the prior run's final values. Keep this in the
            # critical section so concurrent status() reads don't observe
            # a stale "Last session" snapshot while the worker is about
            # to scribble new counters. Best-effort — Redis being down
            # must not block the spawn.
            try:
                from core.cache import proc_metrics

                proc_metrics.reset_sync(name, started_at=slot.started_at)
            except Exception:
                pass
            loop = asyncio.get_running_loop()
            t = threading.Thread(
                target=self._reader_loop,
                args=(slot, loop),
                daemon=True,
                name=f"proc-{name}",
            )
            slot.reader = t
            t.start()
            return self.status(name)

    def stop(self, name: ProcName) -> ProcStatus:
        """SIGTERM the whole process group, then SIGKILL after grace.

        ``start_new_session=True`` at spawn time put the child in its own
        pgid; kill the group so grand-children (sub-processes, shelled
        CLI helpers) die with the parent rather than outliving it as
        orphans.
        """
        slot = self._get(name)
        popen = slot.popen
        if popen is None or popen.poll() is not None:
            return self.status(name)
        # Only target the pgid when the child actually heads its own group
        # — i.e. was spawned with ``start_new_session=True`` so pgid == pid.
        # Otherwise the pgid belongs to our own process tree and killpg'ing
        # it would take down the API server (and test runners).
        pgid: int | None = None
        with contextlib.suppress(ProcessLookupError, OSError):
            candidate = os.getpgid(popen.pid)
            if candidate == popen.pid:
                pgid = candidate
        try:
            if pgid is not None:
                os.killpg(pgid, signal.SIGTERM)
            else:
                popen.terminate()
        except ProcessLookupError:
            return self.status(name)
        try:
            popen.wait(timeout=STOP_GRACE_SECS)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError, OSError):
                if pgid is not None:
                    os.killpg(pgid, signal.SIGKILL)
                else:
                    popen.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                popen.wait(timeout=STOP_GRACE_SECS)
        return self.status(name)

    def pause(self, name: ProcName) -> ProcStatus:
        return self._signal(name, signal.SIGSTOP, paused=True)

    def resume(self, name: ProcName) -> ProcStatus:
        return self._signal(name, signal.SIGCONT, paused=False)

    def _signal(
        self,
        name: ProcName,
        sig: signal.Signals,
        *,
        paused: bool,
    ) -> ProcStatus:
        slot = self._get(name)
        with slot.lock:
            popen = slot.popen
            if popen is None or popen.poll() is not None:
                raise RuntimeError(f"{name} is not running")
            # Signal the whole process group so grand-children (asyncio
            # workers, helper sub-processes) freeze/resume in lockstep with the
            # parent. Only target the group when the child leads its own
            # session (pgid == pid); otherwise signalling the group would
            # hit the API server itself.
            pgid: int | None = None
            with contextlib.suppress(ProcessLookupError, OSError):
                candidate = os.getpgid(popen.pid)
                if candidate == popen.pid:
                    pgid = candidate
            try:
                if pgid is not None:
                    os.killpg(pgid, sig)
                else:
                    os.kill(popen.pid, sig)
            except (ProcessLookupError, OSError):
                pass
            slot.paused = paused
        return self.status(name)

    def tail(self, name: ProcName, count: int = 200) -> list[LogLine]:
        slot = self._get(name)
        with slot.lock:
            buf = list(slot.lines)
        return [] if count <= 0 else buf[-count:]

    def subscribe(self, name: ProcName) -> asyncio.Queue[LogLine]:
        slot = self._get(name)
        q: asyncio.Queue[LogLine] = asyncio.Queue(maxsize=2000)
        with slot.lock:
            slot.subscribers.add(q)
        return q

    def unsubscribe(self, name: ProcName, q: asyncio.Queue[LogLine]) -> None:
        slot = self._get(name)
        with slot.lock:
            slot.subscribers.discard(q)

    def _get(self, name: ProcName) -> _Slot:
        if name not in self._slots:
            raise KeyError(f"unknown proc: {name}")
        return self._slots[name]

    @staticmethod
    def _derive_state(slot: _Slot) -> ProcState:
        popen = slot.popen
        if popen is None:
            return "idle"
        rc = popen.poll()
        if rc is not None:
            slot.exit_code = rc
            return "exited"
        return "paused" if slot.paused else "running"

    def _reader_loop(self, slot: _Slot, loop: asyncio.AbstractEventLoop) -> None:
        popen = slot.popen
        assert popen is not None
        assert popen.stdout is not None
        for raw in iter(popen.stdout.readline, b""):
            text = raw.decode("utf-8", errors="replace").rstrip("\n")
            line = LogLine(ts=time.time(), text=text)
            with slot.lock:
                slot.lines.append(line)
                subs = tuple(slot.subscribers)
            for q in subs:
                loop.call_soon_threadsafe(self._offer, q, line)
        popen.wait()
        slot.exit_code = popen.returncode
        with slot.lock:
            subs = tuple(slot.subscribers)
        sentinel = LogLine(ts=time.time(), text=f"[proc exited rc={popen.returncode}]")
        for q in subs:
            loop.call_soon_threadsafe(self._offer, q, sentinel)

    @staticmethod
    def _offer(q: asyncio.Queue[LogLine], line: LogLine) -> None:
        try:
            q.put_nowait(line)
        except asyncio.QueueFull:
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                return
            try:
                q.put_nowait(line)
            except asyncio.QueueFull:
                return


_manager: ProcManager | None = None


def get_manager() -> ProcManager:
    """Return the process-global ``ProcManager`` singleton."""
    global _manager  # noqa: PLW0603 — single-owner module-level singleton
    if _manager is None:
        _manager = ProcManager()
    return _manager


def set_manager(mgr: ProcManager | None) -> None:
    """Install (or clear) the singleton — used by tests with a fake manager."""
    global _manager  # noqa: PLW0603 — see ``get_manager``.
    _manager = mgr
