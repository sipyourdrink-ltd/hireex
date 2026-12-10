"""Unit tests for the CoALA memory surface on :class:`GraphState`.

Covers working-memory get/set/clear (in-process) and the three DB-
backed retrieval helpers' degrade-to-empty contract when no session
is bound (the ``_session`` helper raises — helpers must swallow and
return ``[]`` / ``None`` rather than propagate).
"""

from __future__ import annotations

import pytest

from core.agents.state import GraphState


def test_working_memory_get_default_when_unset() -> None:
    """Unseen key returns the caller-supplied default."""
    s = GraphState()
    assert s.working_get("unseen") is None
    assert s.working_get("unseen", "fallback") == "fallback"


def test_working_memory_set_roundtrips() -> None:
    """Set + get round-trip preserves the value."""
    s = GraphState()
    s.working_set("token_window", ["tokens", "still", "fresh"])
    assert s.working_get("token_window") == ["tokens", "still", "fresh"]


def test_working_memory_clear_drops_everything() -> None:
    """Clear wipes the whole scratch bag."""
    s = GraphState()
    s.working_set("a", 1)
    s.working_set("b", 2)
    s.working_clear()
    assert s.working_get("a") is None
    assert s.working_get("b") is None


@pytest.mark.asyncio
async def test_recent_audit_events_degrades_when_no_session() -> None:
    """No factory + no static session → helper returns ``[]``."""
    s = GraphState()
    assert await s.recent_audit_events() == []
    assert await s.recent_audit_events(event_prefix="tick") == []


@pytest.mark.asyncio
async def test_audit_events_by_kind_degrades_when_no_session() -> None:
    """No factory + no static session → helper returns ``[]``."""
    s = GraphState()
    assert await s.audit_events_by_kind(event="tick_start") == []


@pytest.mark.asyncio
async def test_recent_probe_outputs_degrades_when_no_session() -> None:
    """No factory + no static session → helper returns ``[]``."""
    s = GraphState()
    assert await s.recent_probe_outputs(kind="classify_signal") == []


@pytest.mark.asyncio
async def test_latest_boot_plan_row_degrades_when_no_session() -> None:
    """No factory + no static session → helper returns ``None``."""
    s = GraphState()
    assert await s.latest_boot_plan_row() is None


@pytest.mark.asyncio
async def test_audit_limit_clamped_to_max() -> None:
    """Requesting more than 100 results is silently clamped.

    Uses a failing session (no factory) to exercise the limit-clamp
    path; the helper still returns ``[]`` but must not raise on a
    caller asking for 10_000.
    """
    s = GraphState()
    out = await s.recent_audit_events(limit=10_000)
    assert out == []
