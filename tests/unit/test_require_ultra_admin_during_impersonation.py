"""MT-935: ``require_ultra_admin`` honours the real actor when impersonation is on.

Pre-MT-935 the gate read ``user.email`` against the env allowlist.
While impersonation is active ``get_current_user`` returns the TARGET
user (with the real ultra-admin pinned to ``_real_user``) — so any
ultra-admin route called during impersonation 403'd, including
``POST /admin/users/impersonate/clear``. The operator could enter
impersonation but had no in-app way out short of editing cookies via
DevTools.

The fix re-routes the env-allowlist check through ``_real_user.email``
when ``_real_user`` is set. ``_real_user`` is a process-controlled
attribute (set inside :func:`api.deps.auth.get_current_user`) — never
user-supplied — so trusting it is safe.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import pytest

from api.deps.admin import require_ultra_admin


def _settings(allowlist: tuple[str, ...] = ("admin@example.com",)) -> SimpleNamespace:
    """Minimal Settings stub exposing ``settings.admin.ultra_admins``."""
    return SimpleNamespace(admin=SimpleNamespace(ultra_admins=list(allowlist)))


def _user(email: str, *, real_actor_email: str | None = None) -> SimpleNamespace:
    """Build a User-shape with optional ``_real_user`` attribute."""
    user = SimpleNamespace(id=uuid4(), email=email, is_admin=True, is_ultra_admin=False)
    if real_actor_email is not None:
        user._real_user = SimpleNamespace(  # type: ignore[attr-defined]
            id=uuid4(), email=real_actor_email, is_admin=True, is_ultra_admin=True,
        )
    return user


def test_real_actor_ultra_admin_passes_during_impersonation() -> None:
    """Ultra-admin impersonating a non-ultra target can still hit ultra routes.

    Operator-blocking shape: ``POST /admin/users/impersonate/clear``
    is the ONLY way out of impersonation in-app. Pre-fix the route
    saw ``user.email = "target@example.com"`` and rejected, leaving
    the operator stuck.
    """
    user = _user("target@example.com", real_actor_email="admin@example.com")
    out = asyncio.run(require_ultra_admin(user, _settings()))  # type: ignore[arg-type]
    assert out is user


def test_target_user_alone_still_rejected() -> None:
    """Without ``_real_user``, the gate still checks the target — 403 stays.

    Defence-in-depth: a non-ultra-admin who somehow lands on an ultra
    route without an active impersonation chain MUST still 403.
    ``_real_user`` is the SOLE channel that grants the bypass.
    """
    user = _user("target@example.com")  # no _real_user attached
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(require_ultra_admin(user, _settings()))  # type: ignore[arg-type]
    assert excinfo.value.status_code == 403


def test_real_actor_not_in_allowlist_still_rejected() -> None:
    """A spoofed ``_real_user`` with a non-allowlisted email still 403s.

    Hypothetical attack shape: a future bug lets a non-ultra-admin
    attach a ``_real_user`` to themselves. The env-allowlist check
    on ``actor_email`` still gates — the attribute alone never
    grants power.
    """
    user = _user(
        "target@example.com",
        real_actor_email="random-user@example.com",  # NOT in allowlist
    )
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(require_ultra_admin(user, _settings()))  # type: ignore[arg-type]
    assert excinfo.value.status_code == 403


def test_ultra_admin_no_impersonation_unchanged() -> None:
    """Happy path: ultra-admin signed in plainly still passes the gate.

    Pre-MT-935 behaviour preserved when ``_real_user`` is absent.
    """
    user = _user("admin@example.com")  # no impersonation
    out = asyncio.run(require_ultra_admin(user, _settings()))  # type: ignore[arg-type]
    assert out is user
