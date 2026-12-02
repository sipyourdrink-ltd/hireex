"""Discrete 3/12/45-minute retry ladder with persisted step.

Ported from ``cloned/linkedin-cli/.../write/executor.py:39-41``. Survives
process restarts by writing the current step to ``.hireex/retry_state.json``.
See ticket T-301 / ADR-010.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Final

# Discrete wait schedule in seconds: 3 min, 12 min, 45 min.
SCHEDULE: Final[tuple[int, ...]] = (180, 720, 2700)

# Repo root: core/sources/linkedin/retry_ladder.py -> parents[3] is repo root.
_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]
_DEFAULT_STATE_FILE: Final[Path] = _REPO_ROOT / ".hireex" / "retry_state.json"


class MaxRetriesExceeded(RuntimeError):  # noqa: N818 — name fixed by ticket T-301
    """Raised once the schedule is exhausted."""


class RetryLadder:
    """Persisted 3/12/45-minute retry ladder.

    ``wait_for_next`` sleeps for the current step's duration and advances the
    pointer. Call ``ok()`` after a successful request to reset.
    """

    def __init__(self, state_file: Path | None = None) -> None:
        self._state_file = state_file or _DEFAULT_STATE_FILE
        self._step = self._load_step()

    @property
    def step(self) -> int:
        """Zero-based index of the next wait in :data:`SCHEDULE`."""
        return self._step

    def _load_step(self) -> int:
        try:
            step = int(json.loads(self._state_file.read_text("utf-8")).get("step", 0))
        except (OSError, ValueError, json.JSONDecodeError):
            return 0
        return max(0, min(step, len(SCHEDULE)))

    def _persist(self) -> None:
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        self._state_file.write_text(json.dumps({"step": self._step}), "utf-8")

    async def wait_for_next(self, reason: str) -> int:
        """Sleep for the next scheduled delay and advance the pointer.

        ``reason`` is a free-text tag (e.g. ``"http_429"``) kept for the
        caller's logging; it is not persisted. Raises :class:`MaxRetriesExceeded`
        once the schedule is exhausted. Returns the delay awaited.
        """
        del reason
        if self._step >= len(SCHEDULE):
            raise MaxRetriesExceeded(
                f"Retry ladder exhausted after {len(SCHEDULE)} attempts",
            )
        delay = SCHEDULE[self._step]
        self._step += 1
        self._persist()
        await asyncio.sleep(delay)
        return delay

    def ok(self) -> None:
        """Reset the ladder after a successful request."""
        if self._step == 0:
            return
        self._step = 0
        self._persist()
