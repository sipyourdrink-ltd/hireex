"""MT-935 follow-up: ``require_admin`` honours the real actor under impersonation.

The whole ``/admin/*`` router is mounted with
``dependencies=[Depends(require_admin)]`` (api/main.py). During an
ultra-admin → non-admin impersonation, ``get_current_user`` returns
the impersonated TARGET row whose ``is_admin`` is False, and the
router-level dep rejects the request with HTTP 403 "Admin only." —
including the operator's own ``POST /admin/users/impersonate/clear``
(the in-app exit). Pre-fix the operator could enter impersonation but
not leave: every Stop click 403'd, the only way back was deleting the
cookie via DevTools.

Same story for :func:`require_engine_room_writes` (MT-335). Both deps
now read ``user._real_user`` (set inside ``get_current_user``, never
user-supplied) and pass when the real actor is an admin.

Security note: the impersonation cookie is consumed only when the
JWT-resolved real actor passes the env-allowlist ultra-admin gate at
session resolution time (api/deps/auth.py:_ensure_openrouter_key →
get_current_user MT-503 follow-up). So ``_real_user`` is only
populated after the cookie was already validated against env. A
spoofed ``_real_user`` with a non-admin row still 403s here — the
``getattr(real_actor, "is_admin", False)`` check is the gate.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
import pytest

from api.deps.auth import require_admin, require_engine_room_writes


def _user(
    *,
    is_admin: bool,
    is_ultra_admin: bool = False,
    real_actor_admin: bool | None = None,
    real_actor_ultra: bool | None = None,
) -> SimpleNamespace:
    """User-shape with optional ``_real_user`` attribute."""
    user = SimpleNamespace(
        id=uuid4(),
        email=f"u-{uuid4().hex[:8]}@example.com",
        is_admin=is_admin,
        is_ultra_admin=is_ultra_admin,
    )
    if real_actor_admin is not None or real_actor_ultra is not None:
        user._real_user = SimpleNamespace(  # type: ignore[attr-defined]
            id=uuid4(),
            email="admin@example.com",
            is_admin=bool(real_actor_admin),
            is_ultra_admin=bool(real_actor_ultra),
        )
    return user


# ---------------------------------------------------------------------------
# require_admin
# ---------------------------------------------------------------------------


def test_require_admin_passes_when_real_actor_is_admin() -> None:
    """Operator impersonating a non-admin Free user can hit /admin/* routes.

    This is the operator-blocking shape: Stop button POSTs through the
    router-level ``require_admin`` and used to 403 because the target
    is non-admin. With ``_real_user`` honoured, the dep passes.
    """
    user = _user(is_admin=False, real_actor_admin=True)
    out = asyncio.run(require_admin(user))  # type: ignore[arg-type]
    assert out is user


def test_require_admin_rejects_target_alone() -> None:
    """No ``_real_user`` → fall back to the target row → 403 if non-admin."""
    user = _user(is_admin=False)
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(require_admin(user))  # type: ignore[arg-type]
    assert excinfo.value.status_code == 403


def test_require_admin_rejects_real_actor_with_non_admin_row() -> None:
    """Spoofed ``_real_user.is_admin=False`` still 403s.

    Defence-in-depth: a future bug that leaks ``_real_user`` to a
    non-admin row must NOT grant admin power. The attribute alone is
    not a credential; the row's ``is_admin=True`` is.
    """
    user = _user(is_admin=False, real_actor_admin=False)
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(require_admin(user))  # type: ignore[arg-type]
    assert excinfo.value.status_code == 403


def test_require_admin_passes_when_no_impersonation() -> None:
    """Plain admin (no impersonation) unaffected — pre-fix behaviour intact."""
    user = _user(is_admin=True)
    out = asyncio.run(require_admin(user))  # type: ignore[arg-type]
    assert out is user


# ---------------------------------------------------------------------------
# require_engine_room_writes
# ---------------------------------------------------------------------------


def test_engine_room_writes_passes_when_real_actor_is_admin() -> None:
    """Same impersonation-aware bypass for the engine-room write gate."""
    user = _user(is_admin=False, real_actor_admin=True)
    out = asyncio.run(require_engine_room_writes(user))  # type: ignore[arg-type]
    assert out is user


def test_engine_room_writes_passes_when_real_actor_is_ultra() -> None:
    """Ultra-admin (env allowlist) actor also passes — symmetric with require_admin."""
    user = _user(is_admin=False, real_actor_ultra=True)
    out = asyncio.run(require_engine_room_writes(user))  # type: ignore[arg-type]
    assert out is user


def test_engine_room_writes_rejects_non_admin_real_actor() -> None:
    """Spoofed non-admin ``_real_user`` still 403s on engine-room writes."""
    user = _user(is_admin=False, real_actor_admin=False)
    with pytest.raises(HTTPException) as excinfo:
        asyncio.run(require_engine_room_writes(user))  # type: ignore[arg-type]
    assert excinfo.value.status_code == 403
