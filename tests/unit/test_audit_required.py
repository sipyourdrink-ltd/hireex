"""Unit tests for ``write_audit`` required-mode + actor_email (MT-137).

* Best-effort (default) swallows DB errors so list-view polls don't 500.
* Required mode RE-RAISES so a destructive route's transaction rolls
  back atomically — no audit row, no mutation.
* Both modes persist ``actor_email`` even when ``actor_user_id`` is
  later hard-deleted.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.admin.audit import merge_impersonation_payload, write_audit


@pytest.mark.asyncio
async def test_required_mode_reraises_on_failure() -> None:
    """MT-137: ``required=True`` lets the exception propagate."""
    session = AsyncMock()
    session.execute.side_effect = RuntimeError("db down")
    with pytest.raises(RuntimeError, match="db down"):
        await write_audit(
            session,
            actor_user_id="00000000-0000-0000-0000-000000000001",
            actor_email="admin@example.com",
            action="soft_delete_user",
            target="bob@example.com",
            payload={},
            required=True,
        )


@pytest.mark.asyncio
async def test_best_effort_swallows_failure() -> None:
    """Default ``required=False`` keeps the legacy never-block behaviour."""
    session = AsyncMock()
    session.execute.side_effect = RuntimeError("db down")
    # MUST NOT raise.
    await write_audit(
        session,
        actor_user_id="00000000-0000-0000-0000-000000000001",
        actor_email="admin@example.com",
        action="list_users",
        target=None,
        payload={"q": "alice"},
    )


@pytest.mark.asyncio
async def test_actor_email_persists_in_bind_params() -> None:
    """MT-137: ``actor_email`` is bound on every INSERT."""
    session = AsyncMock()
    await write_audit(
        session,
        actor_user_id="00000000-0000-0000-0000-000000000001",
        actor_email="admin@example.com",
        action="send_invite",
        target="alice@example.com",
        payload={"sent": True},
    )
    bound_text = session.execute.await_args.args[0]
    compiled: dict[str, Any] = bound_text.compile().params
    assert compiled["actor_email"] == "admin@example.com"
    assert compiled["actor"] == "00000000-0000-0000-0000-000000000001"
    assert compiled["action"] == "send_invite"


@pytest.mark.asyncio
async def test_missing_actor_email_falls_back_to_unknown() -> None:
    """MT-137: legacy callers who omit actor_email get a tombstone."""
    session = AsyncMock()
    await write_audit(
        session,
        actor_user_id=None,
        action="flip_mode",
        target="live",
    )
    compiled: dict[str, Any] = session.execute.await_args.args[0].compile().params
    assert compiled["actor_email"] == "<unknown>"


def test_merge_impersonation_payload_no_real_user() -> None:
    """When the actor isn't impersonating, payload is left untouched."""

    class _Actor:
        email = "admin@example.com"

    out = merge_impersonation_payload(_Actor(), {"key": 1})
    assert out == {"key": 1}


def test_merge_impersonation_payload_with_real_user() -> None:
    """MT-139: when ``_real_user`` is set, payload names BOTH actors."""

    class _Real:
        email = "ultra@example.com"

    class _Target:
        email = "bob@example.com"
        _real_user = _Real()

    out = merge_impersonation_payload(_Target(), {})
    assert out["impersonated_by"] == "ultra@example.com"
    assert out["impersonated_target_email"] == "bob@example.com"
