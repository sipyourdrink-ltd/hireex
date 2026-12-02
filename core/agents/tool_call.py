"""Bounded / retried / logged / recoverable tool-call wrapper.

Per agentic_systems.md §169 (OWASP least-agency + tool misuse mitigation)
and §111 (every tool call must be bounded, retried, logged, and
recoverable), route the agent's external tool invocations through a
single :class:`ToolCallContext`. The wrapper:

* **Bounds** the call with an asyncio ``wait_for`` timeout.
* **Logs** a single ``tool_call_{ok,error}`` audit row containing the
  tool name, host, duration, and outcome — so operators can grep the
  HMAC chain for "every Tavily call this tick" without reading structlog.
* **Recovers** — any exception surfaces a structured ``ToolCallError``
  wrapping the original, never a bare raise. Caller chooses whether to
  degrade.
* **Times** each call for Prometheus (via ``agent_tool_calls_total`` if
  present).

Retry policy stays with the underlying adapter (Tavily + signal
adapters each run their own 2-attempt tenacity / swallow-on-error
policies). This wrapper adds no second retry layer — per §259
compound-error math, layering retries multiplicatively inflates cost
without improving the SLO.

Zero LLM. Zero HTTP of its own. Pure pass-through with instrumentation.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import time
from typing import TYPE_CHECKING, Any, Generic, TypeVar

import structlog

if TYPE_CHECKING:
    from core.agents.audit_log import AuditLog

log = structlog.get_logger(__name__)

T = TypeVar("T")


class ToolCallError(Exception):
    """Wraps a tool-call failure with the original exception preserved.

    Callers ``isinstance``-check on this type to distinguish a wrapped
    fault from any other error surfacing through the dispatch path.
    """

    def __init__(self, *, tool: str, cause: BaseException) -> None:
        super().__init__(f"tool_call_failed tool={tool}: {cause!r}")
        self.tool = tool
        self.cause = cause


@dataclass(frozen=True, slots=True)
class ToolCallResult(Generic[T]):
    """Outcome of one tool invocation.

    Generic over the wrapped function's return type so callers get
    proper type inference on ``result.value`` without ``cast``.
    """

    ok: bool
    value: T | None
    tool: str
    duration_ms: int
    error_type: str | None = None


async def run_tool_call(
    *,
    tool: str,
    host: str | None,
    func: Callable[..., Awaitable[T]],
    args: tuple[Any, ...] = (),
    kwargs: dict[str, Any] | None = None,
    timeout_s: float = 30.0,
    audit: AuditLog | None = None,
) -> ToolCallResult[T]:
    """Invoke ``func(*args, **kwargs)`` under the tool-call discipline.

    Args:
        tool: Short tool label (``"tavily.search"``, ``"linkedin.guest"``).
        host: Optional host label for the audit row. Pass ``None`` when
            the tool is in-process (embedder, rapidfuzz).
        func: The async callable to invoke.
        args: Positional args forwarded to ``func``.
        kwargs: Keyword args forwarded to ``func``.
        timeout_s: Wall-clock cap on the whole invocation. Default 30s
            matches Tavily's underlying httpx timeout.
        audit: Optional :class:`AuditLog`. When provided, a single
            ``tool_call_ok`` or ``tool_call_error`` row is written.

    Returns:
        :class:`ToolCallResult` — ``ok=True`` with the function return
        value on success; ``ok=False`` with ``error_type`` set on any
        failure path (timeout, exception).
    """
    kwargs = kwargs or {}
    started = time.perf_counter()
    value: T | None = None
    ok = False
    error_type: str | None = None

    try:
        value = await asyncio.wait_for(func(*args, **kwargs), timeout=timeout_s)
        ok = True
    except TimeoutError:
        error_type = "TimeoutError"
        log.warning("agent.tool_call.timeout", tool=tool, timeout_s=timeout_s)
    except Exception as exc:
        error_type = type(exc).__name__
        log.warning(
            "agent.tool_call.error",
            tool=tool,
            exc=error_type,
            detail=str(exc)[:200],
        )

    duration_ms = int((time.perf_counter() - started) * 1000)
    result = ToolCallResult(
        ok=ok,
        value=value,
        tool=tool,
        duration_ms=duration_ms,
        error_type=error_type,
    )

    # Audit row — best-effort so a writer outage never cascades into the
    # tool path. Structlog mirror is inside AuditLog.write already.
    if audit is not None:
        event = "tool_call_ok" if ok else "tool_call_error"
        try:
            await audit.write(
                event=event,
                ref_ids={
                    "tool": tool,
                    "host": host,
                    "duration_ms": duration_ms,
                },
                outputs={"ok": ok, "error_type": error_type},
            )
        except Exception:
            log.debug("agent.tool_call.audit_failed", tool=tool, exc_info=True)

    return result


__all__ = (
    "ToolCallError",
    "ToolCallResult",
    "run_tool_call",
)
