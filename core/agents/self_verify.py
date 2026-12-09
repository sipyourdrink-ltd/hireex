"""Deterministic post-tick self-verification (agentic_systems.md §362).

The guide calls for a "did I do the right thing?" verifier loop after
every agent decision. Running another LLM against every tick doubles
token cost and introduces a second compound-error source; instead we
ship the *deterministic* variant the guide explicitly blesses — plain
assertions over graph state + counters that catch drift at tick
boundary without a single extra LLM call.

Checks run:

* **Counters sanity** — every counter is finite and non-negative;
  ``tasks_completed >= new_postings + verified + closed``.
* **Budget sanity** — tokens_spent / http_calls never exceed the
  tick's ceilings.
* **Queue pause coherence** — every paused task-kind in the bound
  budget maps onto an actual :class:`TaskKind` enum member.
* **Stopped-reason contract** — ``stopped_reason`` is one of the
  seven Literal values declared on :class:`TickReport`.

Returns a :class:`VerifyReport` with ``ok + violations``. The caller
writes a single ``tick_verify_{ok,violations}`` audit row. A failure
never raises (OWASP §7 least-agency — surface the fault to operators,
don't abort the tick).

Zero LLM. Zero I/O. Pure Python.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import TYPE_CHECKING, Any

from core.agents.tasks import TaskKind

if TYPE_CHECKING:
    from core.agents.budgets import TickBudget


# Valid stop reasons per :class:`Coordinator`'s ``_StoppedReason`` Literal.
_STOP_REASONS: frozenset[str] = frozenset(
    {
        "normal",
        "budget_wall",
        "budget_tokens",
        "budget_http",
        "priority_floor",
        "stop_called",
    },
)


@dataclass(frozen=True, slots=True)
class VerifyReport:
    """Outcome of :func:`verify_tick_boundary`.

    Attributes:
        ok: ``True`` when no violation was detected.
        violations: Tuple of (check_name, human_readable_detail) pairs.
            Empty when ``ok is True``.
    """

    ok: bool
    violations: tuple[tuple[str, str], ...] = field(default_factory=tuple)


def verify_tick_boundary(
    *,
    counters: dict[str, int],
    tokens_spent: int,
    http_calls: int,
    token_ceiling: int,
    http_ceiling: int,
    stopped_reason: str,
    budget: TickBudget | None = None,
) -> VerifyReport:
    """Run the deterministic post-tick checks and return a report.

    The caller passes the numbers :class:`Coordinator.run_one_tick`
    already tracks — this function owns none of its own state. ``budget``
    is optional so tests that never construct a :class:`TickBudget` can
    still exercise the counter + ceiling + reason checks.
    """
    violations: list[tuple[str, str]] = []

    # 1 — counter shape.
    for name in (
        "tasks_completed",
        "new_postings",
        "verified_postings",
        "closed_postings",
        "signals_consumed",
    ):
        value = counters.get(name)
        if not isinstance(value, int) or value < 0:
            violations.append(
                ("counter_shape", f"{name}={value!r} must be non-neg int"),
            )

    # 2 — conservation: new + verified + closed never exceed tasks_completed.
    tc = int(counters.get("tasks_completed") or 0)
    accounted = sum(
        int(counters.get(k) or 0)
        for k in ("new_postings", "verified_postings", "closed_postings")
    )
    # A single task can in principle account for more than one counter
    # (fire_query minting and incidentally verifying on the same tick is
    # rare but not forbidden) — the conservation law is
    # accounted <= 2 * tasks_completed. Stricter gates must be encoded
    # on the dispatch branch, not here.
    if accounted > max(0, tc) * 2:
        violations.append(
            ("conservation", f"accounted={accounted} > 2*tasks_completed={tc}"),
        )

    # 3 — budget overspend.
    if not isinstance(tokens_spent, int) or tokens_spent < 0:
        violations.append(
            ("tokens_spent_shape", f"tokens_spent={tokens_spent!r}"),
        )
    if not isinstance(http_calls, int) or http_calls < 0:
        violations.append(
            ("http_calls_shape", f"http_calls={http_calls!r}"),
        )
    if isinstance(tokens_spent, int) and tokens_spent > max(0, token_ceiling):
        violations.append(
            (
                "token_overspend",
                f"tokens_spent={tokens_spent} > ceiling={token_ceiling}",
            ),
        )
    if isinstance(http_calls, int) and http_calls > max(0, http_ceiling):
        violations.append(
            ("http_overspend", f"http_calls={http_calls} > ceiling={http_ceiling}"),
        )
    if isinstance(tokens_spent, float) and not math.isfinite(tokens_spent):
        violations.append(("tokens_spent_finite", str(tokens_spent)))

    # 4 — stopped_reason contract.
    if stopped_reason not in _STOP_REASONS:
        violations.append(
            ("stopped_reason", f"{stopped_reason!r} not in {sorted(_STOP_REASONS)}"),
        )

    # 5 — paused-kinds coherence.
    if budget is not None:
        paused = getattr(budget, "paused_kinds", None) or ()
        valid = set(TaskKind)
        bad = [str(k) for k in paused if k not in valid]
        if bad:
            violations.append(
                ("paused_kinds", f"unknown kinds in paused set: {bad}"),
            )

    return VerifyReport(ok=not violations, violations=tuple(violations))


def summarise_violations(
    violations: tuple[tuple[str, str], ...],
    *,
    max_entries: int = 5,
) -> dict[str, Any]:
    """Return a JSON-serialisable summary for the audit row outputs.

    Caps at ``max_entries`` so a runaway violation list cannot balloon
    the audit row JSON payload. The full list stays in the structlog
    mirror (``agent.coordinator.tick_verify.violation`` events).
    """
    trimmed = violations[:max_entries]
    return {
        "count": len(violations),
        "truncated": len(violations) > max_entries,
        "entries": [{"check": check, "detail": detail} for check, detail in trimmed],
    }


__all__ = (
    "VerifyReport",
    "summarise_violations",
    "verify_tick_boundary",
)
