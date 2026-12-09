"""Per-tick Tavily gate + skip-reason audit emitter (T-507 step C).

Every Tavily call site in the agent funnels through one of:

* :func:`emit_skipped` — writes ``audit.write("tavily.skipped", {reason: ...})``
* :func:`emit_called`  — writes ``audit.write("tavily.called",  {site: ...})``
* :class:`TickTavilyBudget` — opaque per-tick counter enforcing the
  :attr:`AgentTools.tavily_tick_call_cap`.

The gate owns exactly three questions:

1. Is the feature flag on for this site?
2. Has the per-tick call cap been reached?
3. Is a Tavily key available at all?

Call sites that answer any of those "no" must emit a skip event via
:func:`emit_skipped` with the matching :class:`TavilySkipReason`. The
helpers swallow audit-writer failures so a flaky audit never masks a
successful tool call.

Zero LLM. Zero HTTP. The only side effect is an audit row (best-effort)
and a per-tick counter on the caller's :class:`Coordinator`-local
gate.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog

from core.agents.config import TavilySkipReason

if TYPE_CHECKING:
    from core.agents.audit_log import AuditLog

log = structlog.get_logger(__name__)


class TickTavilyBudget:
    """Per-tick Tavily call counter enforcing ``tavily_tick_call_cap``.

    The :class:`~core.agents.coordinator.Coordinator` constructs one
    fresh instance on each tick boundary and passes it through to every
    Tavily-aware dispatch path. The scheduler's :class:`TickBudget`
    already gates wall / tokens / http — this is the Tavily-specific
    layer because the free tier has its own independent cost envelope.
    """

    __slots__ = ("_cap", "_used")

    def __init__(self, *, cap: int) -> None:
        """Bind a per-tick ``cap`` (hard ceiling; ``0`` disables Tavily)."""
        self._cap = max(0, int(cap))
        self._used = 0

    @property
    def used(self) -> int:
        """Return the number of calls consumed so far in this tick."""
        return self._used

    @property
    def remaining(self) -> int:
        """Return the remaining call budget for this tick."""
        return max(0, self._cap - self._used)

    def try_consume(self) -> bool:
        """Attempt to reserve one call; return ``True`` when granted.

        Increments the counter on success. A call site that fails this
        gate must emit :attr:`TavilySkipReason.BUDGET_EXHAUSTED` via
        :func:`emit_skipped` — keeps operator-visible telemetry honest.
        """
        if self._used >= self._cap:
            return False
        self._used += 1
        return True


async def emit_skipped(
    audit: AuditLog | None,
    *,
    reason: TavilySkipReason | str,
    site: str,
    extra: dict[str, object] | None = None,
) -> None:
    """Write ``audit.write("tavily.skipped", {...})`` for one skip event.

    Swallows any exception from the audit writer: the caller already
    fell back to a non-Tavily branch and must not be re-raised through
    to the tick loop on a flaky writer.

    Args:
        audit: Optional HMAC audit writer. No-op when ``None``.
        reason: One of :class:`TavilySkipReason` (or its ``.value``).
        site: Short label ("path_c", "path_d", "boot_decomp",
            "fire_query_augment").
        extra: Optional extra key/value pairs folded into ``ref_ids``.
    """
    if audit is None:
        return
    reason_value = reason.value if isinstance(reason, TavilySkipReason) else str(reason)
    ref_ids: dict[str, object] = {
        "reason": reason_value,
        "site": site,
    }
    if extra:
        ref_ids.update(extra)
    try:
        await audit.write(event="tavily.skipped", ref_ids=ref_ids)
    except Exception as exc:
        log.debug(
            "agent.tavily.emit_skipped_failed",
            reason=reason_value,
            site=site,
            error=str(exc),
        )


async def emit_called(
    audit: AuditLog | None,
    *,
    site: str,
    extra: dict[str, object] | None = None,
) -> None:
    """Write ``audit.write("tavily.called", {...})`` for one tool call.

    Used by call sites (boot_decomp, fire_query_augment) that decided to
    attempt a Tavily call; Path C / Path D keep their existing "called"
    shape in the extraction cascade but may also emit this event when
    the branch is entered.
    """
    if audit is None:
        return
    ref_ids: dict[str, object] = {"site": site}
    if extra:
        ref_ids.update(extra)
    try:
        await audit.write(event="tavily.called", ref_ids=ref_ids)
    except Exception as exc:
        log.debug(
            "agent.tavily.emit_called_failed",
            site=site,
            error=str(exc),
        )


__all__ = (
    "TickTavilyBudget",
    "emit_called",
    "emit_skipped",
)
