"""Unit tests for the tool-call discipline wrapper.

Agentic_systems.md §169 (OWASP least-agency, tool misuse) + §111
(bounded/retried/logged/recoverable). Verifies happy-path,
timeout, exception wrap, and audit-row emission.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest

from core.agents.tool_call import (
    ToolCallError,
    ToolCallResult,
    run_tool_call,
)


@dataclass
class _FakeAudit:
    """Minimal audit sink that records writes without hitting a DB."""

    events: list[dict[str, Any]] = field(default_factory=list)

    async def write(
        self,
        *,
        event: str,
        ref_ids: dict[str, Any] | None = None,
        outputs: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
        notes: str | None = None,
        session_id: Any = None,
    ) -> None:
        self.events.append(
            {"event": event, "ref_ids": ref_ids or {}, "outputs": outputs or {}},
        )


@pytest.mark.asyncio
async def test_happy_path_returns_value_and_emits_ok_audit() -> None:
    """Successful call → ok=True, value preserved, tool_call_ok row."""
    audit = _FakeAudit()

    async def _fetch() -> list[int]:
        return [1, 2, 3]

    result = await run_tool_call(
        tool="test.fetch",
        host="example.com",
        func=_fetch,
        audit=audit,
    )

    assert result.ok is True
    assert result.value == [1, 2, 3]
    assert result.tool == "test.fetch"
    assert result.error_type is None
    assert len(audit.events) == 1
    assert audit.events[0]["event"] == "tool_call_ok"
    assert audit.events[0]["ref_ids"]["tool"] == "test.fetch"
    assert audit.events[0]["ref_ids"]["host"] == "example.com"


@pytest.mark.asyncio
async def test_timeout_yields_error_result() -> None:
    """Slow callable past ``timeout_s`` → ok=False with TimeoutError."""
    audit = _FakeAudit()

    async def _slow() -> int:
        await asyncio.sleep(10)
        return 1

    result = await run_tool_call(
        tool="test.slow",
        host=None,
        func=_slow,
        timeout_s=0.05,
        audit=audit,
    )

    assert result.ok is False
    assert result.error_type == "TimeoutError"
    assert result.value is None
    assert len(audit.events) == 1
    assert audit.events[0]["event"] == "tool_call_error"


@pytest.mark.asyncio
async def test_exception_wrapped_in_error_result() -> None:
    """Raising callable → ok=False with the exception class name."""
    audit = _FakeAudit()

    async def _boom() -> None:
        raise ValueError("nope")

    result = await run_tool_call(
        tool="test.boom",
        host=None,
        func=_boom,
        audit=audit,
    )

    assert result.ok is False
    assert result.error_type == "ValueError"
    assert len(audit.events) == 1
    assert audit.events[0]["event"] == "tool_call_error"


@pytest.mark.asyncio
async def test_works_without_audit() -> None:
    """``audit=None`` → still returns a clean result, no crash."""

    async def _fetch() -> str:
        return "hello"

    result = await run_tool_call(tool="test", host=None, func=_fetch)
    assert result.ok is True
    assert result.value == "hello"


@pytest.mark.asyncio
async def test_kwargs_forwarded() -> None:
    """kwargs are forwarded verbatim to the wrapped callable."""
    audit = _FakeAudit()

    async def _echo(*, query: str, limit: int) -> dict[str, Any]:
        return {"query": query, "limit": limit}

    result = await run_tool_call(
        tool="test.echo",
        host=None,
        func=_echo,
        kwargs={"query": "jobs", "limit": 10},
        audit=audit,
    )

    assert result.ok is True
    assert result.value == {"query": "jobs", "limit": 10}


def test_tool_call_error_preserves_cause() -> None:
    """The error class exposes the original cause for callers."""
    original = RuntimeError("inner")
    err = ToolCallError(tool="test", cause=original)
    assert err.tool == "test"
    assert err.cause is original
    assert "test" in str(err)


def test_result_dataclass_is_frozen() -> None:
    """Result is immutable — tool, duration, ok, value cannot be mutated."""
    result: ToolCallResult[int] = ToolCallResult(
        ok=True,
        value=42,
        tool="t",
        duration_ms=5,
    )
    with pytest.raises((AttributeError, TypeError)):
        result.ok = False  # type: ignore[misc]
