"""Priority scheduler for the discovery agent (A-12).

Implements the §3 min-heap over :class:`Task`. Priority function lives
in :mod:`core.agents.priority`; :class:`Task` + :class:`TaskKind` in
:mod:`core.agents.tasks`. This module owns the heap, the backpressure
integration with :class:`TickBudget`, and the two seeding entry points
(``seed_from_plan`` + ``recompute_priorities``).

Invariants:

* **Zero LLM.** No method on this module issues an HTTP call. The
  priority function is pure Python over task metadata; seeding reads
  ``BootPlan`` structures the coordinator already built. Blueprint
  §14.2 pins this — the test suite asserts ``respx`` sees no
  ``openrouter.ai`` traffic during ``push``/``pop``/``recompute``/
  ``seed_from_plan``.
* **Deterministic.** No thread pools. The heap is a plain list +
  :mod:`heapq`. Paused-kind skip is a lazy drain loop.
* **Tie-break.** Tasks with equal priority pop by earliest ``due_ts``;
  the :class:`Task` dataclass's ``_heap_key = (-priority, due_ts)``
  tuple delivers both orderings in one compare.

``Task`` and ``TaskKind`` are re-exported from this module so
downstream callers using the A-03 import path keep working.
"""

from __future__ import annotations

from datetime import UTC, datetime
import heapq
import logging
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from core.agents.priority import bm25_lite_query_overlap, compute_priority
from core.agents.tasks import Task, TaskKind

if TYPE_CHECKING:
    from core.agents.boot_schemas import BootPlan
    from core.agents.config import AgentConfig
    from core.agents.state import GraphState


log = logging.getLogger(__name__)


class PriorityScheduler:
    """Pure-Python min-heap over :class:`Task`.

    Stores tasks by ``_heap_key = (-priority, due_ts)`` so
    :mod:`heapq` (min-heap) pops the task with the highest ``priority``
    first; same-priority ties break by earliest ``due_ts``. The raw
    ``Task.priority`` stays human-readable — higher is more urgent.

    :meth:`push` always re-scores the incoming task via
    :func:`compute_priority` **unless** ``task.metadata`` is empty — in
    that case the caller-supplied ``priority`` is trusted verbatim so
    unit tests can drive the heap with bespoke priority values.
    """

    def __init__(self, *, config: AgentConfig) -> None:
        """Construct an empty heap bound to ``config``.

        Args:
            config: live :class:`AgentConfig`. The scheduler reads
                ``config.scheduler`` (weights + floor) fresh on every
                push / recompute so TOML live-reload reflects instantly.
        """
        self._config = config
        self._heap: list[Task] = []
        self._budget: Any | None = None

    # ------------------------------------------------------------------ #
    # Heap mutation.
    # ------------------------------------------------------------------ #

    def push(self, task: Task) -> None:
        """Push a task onto the heap.

        When ``task.metadata`` carries §3.2 signal keys, the priority is
        recomputed from them. When the metadata is empty or carries
        only ``seed``-style hints, the caller-supplied ``task.priority``
        is trusted. Either way the heap key is refreshed before the
        push so ordering stays consistent.
        """
        if self._should_recompute(task):
            task.priority = compute_priority(task, self._config.scheduler)
        task.refresh_heap_key()
        heapq.heappush(self._heap, task)

    def pop(self) -> Task | None:
        """Pop the highest-priority non-paused task.

        Returns ``None`` when (a) the heap is empty, (b) every remaining
        task's kind is paused on the bound :class:`TickBudget`, or (c)
        the current head's priority is below
        ``config.scheduler.priority_floor``.

        Tasks whose kind is paused are popped off, collected, and pushed
        back at the end so ordering is preserved across ticks.
        """
        paused = self._paused_kinds()
        floor = float(self._config.scheduler.priority_floor)

        skipped: list[Task] = []
        try:
            while self._heap:
                head = self._heap[0]
                if head.priority < floor:
                    return None
                if head.kind in paused:
                    skipped.append(heapq.heappop(self._heap))
                    continue
                return heapq.heappop(self._heap)
            return None
        finally:
            # Paused tasks stay on the heap — push them back in the
            # same relative order via re-heapify, cheaper than N
            # ``heappush`` calls when ``skipped`` is large.
            if skipped:
                self._heap.extend(skipped)
                heapq.heapify(self._heap)

    def pop_ignoring_pauses(self) -> Task | None:
        """Pop the head regardless of paused kinds AND priority floor.

        Escape hatch for tests that need to drain the heap end-to-end
        (e.g., verifying seed kinds are present) and for ``tick_reset``
        style callers that want to inspect every queued task.
        """
        if not self._heap:
            return None
        return heapq.heappop(self._heap)

    def peek(self) -> Task | None:
        """Return the head task without popping, or ``None`` when empty."""
        if not self._heap:
            return None
        return self._heap[0]

    def __len__(self) -> int:
        """Return the number of queued tasks."""
        return len(self._heap)

    # ------------------------------------------------------------------ #
    # Tick lifecycle.
    # ------------------------------------------------------------------ #

    def recompute_priorities(
        self,
        state: GraphState | Any,
        plan: BootPlan | Any,
    ) -> None:
        """Re-score every queued task and re-heapify.

        Called at tick boundary by the coordinator. ``state`` and
        ``plan`` are accepted as opaque context; the coordinator
        refreshes each task's ``metadata`` dict in place (loading live
        ``hiring_probability`` / ``cost_decay`` / etc. from the graph)
        **before** this method lands — so we only need to re-run
        :func:`compute_priority` and re-heapify.

        No LLM. No DB I/O. Pure Python.
        """
        del state, plan  # Signature parity; metadata is refreshed
        # by the caller before this call lands.
        for task in self._heap:
            if self._should_recompute(task):
                task.priority = compute_priority(task, self._config.scheduler)
            task.refresh_heap_key()
        heapq.heapify(self._heap)

    def seed_from_plan(
        self,
        plan: BootPlan | Any,
        *,
        profile: dict[str, Any] | None = None,
    ) -> None:
        """Seed the heap from a :class:`BootPlan`.

        Emits one task per:

        * ``plan.seed_companies`` → :data:`TaskKind.POLL_ATS`
        * ``plan.seed_queries`` → :data:`TaskKind.FIRE_QUERY`
        * ``plan.signal_channels`` → :data:`TaskKind.CRAWL_SIGNAL_CHANNEL`

        Each task carries a random UUID in ``target_id`` plus
        identifying metadata (``domain`` / ``text`` / ``channel_kind``)
        so A-14 can materialise the real target on dispatch. All seed
        tasks are scored via :func:`compute_priority` on default
        metadata; their priority is high enough that the first tick
        always picks them up.

        When ``profile`` is supplied, :func:`bm25_lite_query_overlap`
        stamps a ``relevance_multiplier`` on each ``FIRE_QUERY`` seed
        task — blueprint §8 gate that halves the priority of queries
        whose surface text does not overlap
        ``profile.target_titles + core_stack``. Without the multiplier,
        "PHP Developer" seeds rank identically to "AI Engineer" seeds
        for a profile targeting the latter. Seeds always carry
        multiplier=1.0 when ``profile`` is ``None`` so the default
        test-harness path stays intact.

        Args:
            plan: any object exposing ``seed_companies``,
                ``seed_queries``, and ``signal_channels`` iterables. The
                scheduler avoids the :mod:`core.agents.boot_schemas`
                runtime import to keep its surface minimal.
            profile: optional candidate-profile dict. Only used to
                compute the BM25-lite relevance multiplier for
                FIRE_QUERY seeds.
        """
        now = datetime.now(tz=UTC)

        # Pre-compute the §8 gate knobs once per boot; avoids
        # recomputing tokens for every seeded FIRE_QUERY task.
        target_titles: list[str] = []
        core_stack: list[str] = []
        if profile is not None:
            cp = profile.get("candidateProfile") or profile
            target_titles = [
                str(x) for x in (cp.get("target_titles") or []) if isinstance(x, str)
            ]
            core_stack = [
                str(x) for x in (cp.get("core_stack") or []) if isinstance(x, str)
            ]

        for company in getattr(plan, "seed_companies", []) or []:
            self._seed_push(
                kind=TaskKind.POLL_ATS,
                due_ts=now,
                metadata={
                    "domain": getattr(company, "domain", None),
                    "reason": getattr(company, "reason", None),
                    "seed": True,
                    "hiring_probability": 0.5,
                    # Keeps seed tasks above priority_floor even when the
                    # scheduler is configured with w_base=0 (unit-test
                    # harness). See :func:`core.agents.priority._freshness_weight`.
                    "baseline_freshness": 1.0,
                },
            )

        for query in getattr(plan, "seed_queries", []) or []:
            q_text = getattr(query, "text", None) or ""
            # Only apply the §8 BM25-lite gate when the profile actually
            # carries signal; otherwise leave multiplier=1.0 so the
            # unit-test harness + minimal-profile users get raw seeds.
            if q_text and (target_titles or core_stack):
                multiplier = bm25_lite_query_overlap(
                    q_text,
                    target_titles,
                    core_stack,
                )
            else:
                multiplier = 1.0
            self._seed_push(
                kind=TaskKind.FIRE_QUERY,
                due_ts=now,
                metadata={
                    "text": q_text or None,
                    "channel": getattr(query, "channel", None),
                    "intent": getattr(query, "intent", "primary target"),
                    "seed": True,
                    "cost_decay": 1.0,
                    "signal_strength": 0.7,
                    "baseline_freshness": 1.0,
                    "relevance_multiplier": multiplier,
                },
            )

        for channel in getattr(plan, "signal_channels", []) or []:
            self._seed_push(
                kind=TaskKind.CRAWL_SIGNAL_CHANNEL,
                due_ts=now,
                metadata={
                    "channel_kind": getattr(channel, "kind", None),
                    "poll_freq": getattr(channel, "poll_freq", "weekly"),
                    "filter": getattr(channel, "filter", None),
                    "seed": True,
                    "signal_strength": 0.6,
                    "baseline_freshness": 1.0,
                },
            )

    def _seed_push(
        self,
        *,
        kind: TaskKind,
        due_ts: datetime,
        metadata: dict[str, Any],
    ) -> None:
        """Construct a seeded task and push it. Internal helper."""
        task = Task(
            priority=0.0,
            due_ts=due_ts,
            kind=kind,
            target_id=uuid4(),
            metadata=metadata,
        )
        self.push(task)

    def tick_reset(self) -> None:
        """Resume all paused kinds (via the bound budget) and re-heapify.

        The scheduler does not own the paused-kind set — the budget
        does. :meth:`tick_reset` clears it via ``budgets.resume_all()``
        when a budget is bound, then re-heapifies in case task metadata
        mutated during the tick.
        """
        if self._budget is not None:
            self._budget.resume_all()
        heapq.heapify(self._heap)

    # ------------------------------------------------------------------ #
    # Budget binding — lets :meth:`pop` consult paused-kinds without a
    # runtime dependency on the full TickBudget surface.
    # ------------------------------------------------------------------ #

    def bind_budget(self, budget: Any) -> None:
        """Bind a :class:`TickBudget` so :meth:`pop` honours pauses.

        Called by the coordinator once per tick. Not required for unit
        tests that drive pauses via an ad-hoc ``paused_kinds`` set on a
        stub budget object.
        """
        self._budget = budget

    # ------------------------------------------------------------------ #
    # Private helpers.
    # ------------------------------------------------------------------ #

    def _paused_kinds(self) -> set[TaskKind]:
        """Return the currently paused set from the bound budget (or empty)."""
        if self._budget is None:
            return set()
        paused = getattr(self._budget, "paused_kinds", None)
        if not paused:
            return set()
        return set(paused)

    @staticmethod
    def _should_recompute(task: Task) -> bool:
        """Return ``True`` when ``task.metadata`` signals a scored task.

        Empty metadata or a metadata bag carrying only ``seed`` / admin
        keys means the caller preset ``priority`` directly; recomputing
        would zero it out. Conversely any §3.2 key (``hiring_probability``,
        ``signal_strength``, etc.) means the caller wants a fresh score.
        """
        md = task.metadata or {}
        scored_keys = {
            "hiring_probability",
            "signal_strength",
            "cost_decay",
            "first_seen_ts",
            "last_probed_ts",
            "relevance_multiplier",
        }
        return bool(md.keys() & scored_keys)


# ---------------------------------------------------------------------- #
# Public helpers.
# ---------------------------------------------------------------------- #


def priority(task: Task, *, state: Any, config: AgentConfig) -> float:
    """Compute the §3.2 priority score for ``task``.

    Thin wrapper around :func:`core.agents.priority.compute_priority`
    kept for the A-03 scaffold import path
    (``from core.agents.scheduler import priority``).
    """
    del state  # Reserved for signature parity; task.metadata carries
    # everything :func:`compute_priority` needs.
    return compute_priority(task, config.scheduler)


# Re-export ``Task`` / ``TaskKind`` so the A-03 import path still works.
__all__ = (
    "PriorityScheduler",
    "Task",
    "TaskKind",
    "priority",
)
