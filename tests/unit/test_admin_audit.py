"""Unit tests for ``core.admin.audit`` (MT-19).

The audit writer is a thin row-insert wrapper. We verify it builds the
right SQL bind params and swallows DB errors instead of bubbling them
into the route layer (audit must never block).
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.admin.audit import write_audit


@pytest.mark.asyncio
async def test_write_audit_inserts_row_with_actor_action_target() -> None:
    """Happy path — bind params include actor, action, target, payload."""
    session = AsyncMock()
    await write_audit(
        session,
        actor_user_id="00000000-0000-0000-0000-000000000001",
        action="send_invite",
        target="alice@example.com",
        payload={"sent": True, "bulk": False},
    )
    # The session was called once with a text() statement bound to the
    # named params.
    assert session.execute.await_count == 1
    bound_text = session.execute.await_args.args[0]
    # Compile to inspect the bind params dict.
    compiled: dict[str, Any] = bound_text.compile().params
    assert compiled["actor"] == "00000000-0000-0000-0000-000000000001"
    assert compiled["action"] == "send_invite"
    assert compiled["target"] == "alice@example.com"
    assert json.loads(compiled["payload"]) == {"sent": True, "bulk": False}


@pytest.mark.asyncio
async def test_write_audit_swallows_db_errors() -> None:
    """Audit writes must never raise into the caller."""
    session = AsyncMock()
    session.execute.side_effect = RuntimeError("db down")
    # Should NOT raise — the route layer relies on this contract.
    await write_audit(
        session,
        actor_user_id=None,
        action="flip_mode",
        target="live",
    )


@pytest.mark.asyncio
async def test_write_audit_defaults_payload_to_empty_jsonb() -> None:
    """When payload is None, the bind value is the empty-dict JSON."""
    session = AsyncMock()
    await write_audit(
        session,
        actor_user_id="abc",
        action="self_magic_link",
    )
    compiled: dict[str, Any] = session.execute.await_args.args[0].compile().params
    assert json.loads(compiled["payload"]) == {}
