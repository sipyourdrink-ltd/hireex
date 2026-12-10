"""Task + TaskKind dataclasses for the discovery scheduler (A-12).

The heap in :mod:`core.agents.scheduler` orders :class:`Task` instances
so the highest ``priority`` (most urgent, §3.2 weighted score) pops
first. Python's :mod:`heapq` is a min-heap, so the class carries an
internal ``_heap_key`` tuple of ``(-priority, due_ts)`` driving the
comparison; ``priority`` and ``due_ts`` remain readable as raw values
(``priority`` higher = more urgent).

A-03 shipped these types inside ``scheduler.py``; A-12 promotes them to
their own module so :mod:`core.agents.priority` can import ``TaskKind``
without pulling the heap logic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID


class TaskKind(StrEnum):
    """The eight task kinds the scheduler dispatches (§3.1)."""

    POLL_ATS = "poll_ats"
    PROBE_CAREERS_PAGE = "probe_careers_page"
    CRAWL_SIGNAL_CHANNEL = "crawl_signal_channel"
    RESOLVE_SIGNAL_ENTITY = "resolve_signal_entity"
    VERIFY_JOBPOSTING = "verify_jobposting"
    EXPAND_VIA_BACKLINKS = "expand_via_backlinks"
    FIRE_QUERY = "fire_query"
    RECOVERY_PROBE = "recovery_probe"


@dataclass(slots=True, order=True)
class Task:
    """Min-heap element (§3). Pops by highest ``priority`` first.

    ``priority`` is the raw §3.2 weighted score (higher = more urgent);
    ``due_ts`` is the tie-break (earliest first). Python's :mod:`heapq`
    is a min-heap, so the class carries an internal ``_heap_key`` tuple
    ``(-priority, due_ts)`` marked ``compare=True`` while every other
    field (including ``priority`` itself) is ``compare=False``. This
    means ``Task.priority`` reads back as the human-legible raw score.

    Call :meth:`refresh_heap_key` after mutating ``priority`` /
    ``due_ts`` to keep the ordering consistent; :class:`PriorityScheduler`
    does this automatically on every push / recompute.
    """

    priority: float = field(compare=False)
    due_ts: datetime = field(compare=False)
    kind: TaskKind = field(compare=False)
    target_id: UUID = field(compare=False)
    metadata: dict[str, Any] = field(compare=False, default_factory=dict)
    _heap_key: tuple[float, datetime] | None = field(
        default=None,
        compare=True,
        repr=False,
    )

    def __post_init__(self) -> None:
        """Seed ``_heap_key`` from ``(priority, due_ts)``."""
        if self._heap_key is None:
            self._heap_key = (-float(self.priority), self.due_ts)

    def refresh_heap_key(self) -> None:
        """Recompute ``_heap_key`` after mutating ``priority`` / ``due_ts``."""
        self._heap_key = (-float(self.priority), self.due_ts)

    def ref_ids(self) -> dict[str, str]:
        """Return a flat reference mapping for audit-log binding."""
        return {"kind": self.kind.value, "target_id": str(self.target_id)}


__all__ = ("Task", "TaskKind")
