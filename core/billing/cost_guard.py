"""MT-23: per-user OpenRouter limit computation + sync (L4 guarantee).

The structural defence: every user gets an OpenRouter sub-key with a
hard credit cap. Free users get $0 — paid models cost > $0/call from
OpenRouter, so OR's API rejects them at the wire with 402 before any
billable charge can land. Plus and Pro get a cap derived from their
wallet + monthly credit balance.

Two helpers:

* :func:`compute_user_or_limit` — pure synchronous mapping
  ``user → cents``. No side effects. Used by tests + the CLI smoke
  command and by :func:`sync_user_or_limit` to derive the value.
* :func:`sync_user_or_limit` — calls
  :func:`core.billing.openrouter.set_user_limit` (PATCH on OR's API)
  and mirrors the value into ``users.openrouter_limit_cents`` for fast
  read. Caller commits the session.

The plan caps are MT-23-table verbatim:

    +--------+-----------------------------+--------------+
    | plan   | computed cap                 | hard ceiling |
    +--------+-----------------------------+--------------+
    | free   | $0                           | $0           |
    | plus   | (monthly + wallet) / 100     | $50          |
    | pro    | (monthly + wallet) / 100     | $200         |
    +--------+-----------------------------+--------------+
"""

from __future__ import annotations

import logging
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.billing.openrouter import (
    OpenRouterManagementError,
    set_user_limit,
)

logger = logging.getLogger(__name__)


# Hard plan ceilings on the per-user OR sub-key limit. Even a Plus user
# with a $9999 wallet stays capped at $50 worth of paid OR spend per
# their key — the wallet bookkeeping continues to track the real
# balance, the OR cap is the structural fail-safe.
PLAN_LIMIT_CEILING_CENTS: dict[str, int] = {
    # 2026-04-25 amendment: Free was $0 but OR rejects EVERY call
    # (including ``:free`` slugs which cost $0) on a $0-limit sub-key
    # with 403 "Key limit exceeded". Verified live. Floor is now $1
    # (symbolic): free models cost $0/call → never deplete it; the
    # paid-block stays enforced at L3 (wallet quote) before the call
    # ever leaves the box. L4 still backstops Plus/Pro misuse.
    "free": 100,
    "plus": 5000,  # $50.00
    "pro": 20000,  # $200.00
}


class _UserLike(Protocol):
    """Minimal user shape :func:`compute_user_or_limit` consumes.

    Defined as a :class:`typing.Protocol` so SQLModel rows, dicts coerced
    to attribute access, and bespoke test stubs all qualify without an
    inheritance dance.
    """

    plan: str | None
    wallet_balance_cents: int | None
    monthly_credit_cents: int | None
    openrouter_key_hash: str | None


def compute_user_or_limit(user: _UserLike | Any) -> int:
    """Return the OR sub-key cap (USD cents) ``user`` should carry.

    Args:
        user: Anything attribute-readable with ``plan`` /
            ``wallet_balance_cents`` / ``monthly_credit_cents``
            (typically a ``core.db.models.User`` row, or a
            :class:`types.SimpleNamespace` wrapping a dict).

    Returns:
        Cap in USD-cents. Free → ``0``. Plus / Pro →
        ``min(ceiling, monthly_credit + wallet_balance)``.
    """
    plan = str(getattr(user, "plan", "free") or "free").lower()
    ceiling = PLAN_LIMIT_CEILING_CENTS.get(plan, 0)
    # MT-88: ultra-admins (operator-pinned accounts) bypass wallet math
    # and ride at the plan ceiling for QA. The previous check used
    # ``is_admin`` which is also granted to non-ultra ops staff via
    # ``/admin/users/{uid}/pin-admin`` — every pinned admin then
    # received the $200 OR cap regardless of plan/wallet, opening a
    # silent free-Pro channel for any admin who was downgraded back to
    # Free for testing. ``is_ultra_admin`` is the env-pinned operator
    # allowlist, the only flag the operator authoritatively controls.
    if bool(getattr(user, "is_ultra_admin", False)):
        return PLAN_LIMIT_CEILING_CENTS["pro"]
    # Free: collapse to the symbolic $1 floor (see PLAN_LIMIT_CEILING_CENTS
    # comment). Wallet/monthly are 0 for Free anyway, so we'd hit the
    # min() branch and lock at $0 — which OR rejects.
    if plan == "free":
        return ceiling
    if ceiling == 0:
        return 0
    wallet = int(getattr(user, "wallet_balance_cents", 0) or 0)
    monthly = int(getattr(user, "monthly_credit_cents", 0) or 0)
    raw = max(0, wallet + monthly)
    return min(ceiling, raw)


async def _persist_cached_limit(
    session: AsyncSession,
    *,
    user_id: UUID | str,
    limit_cents: int,
) -> None:
    """UPDATE ``users.openrouter_limit_cents`` for the given user."""
    await session.execute(
        text(
            """
            UPDATE users
               SET openrouter_limit_cents = :limit_cents
             WHERE id = :uid
            """,
        ),
        {"limit_cents": int(limit_cents), "uid": str(user_id)},
    )


async def sync_user_or_limit(
    session: AsyncSession,
    user: _UserLike | Any,
    *,
    on_failure: str = "warn",
) -> int:
    """Push ``user``'s computed cap to OpenRouter + mirror in DB.

    Three-step:

    1. :func:`compute_user_or_limit` derives the cents cap.
    2. ``PATCH /api/v1/keys/{hash}`` via
       :func:`core.billing.openrouter.set_user_limit`.
    3. UPDATE the cached ``users.openrouter_limit_cents``.

    If the user has no ``openrouter_key_hash`` yet (first-login provision
    not yet run), step 2 is skipped — the cache row is still updated so
    a future provision pass can short-circuit on a non-zero cache value.

    Args:
        session: live :class:`AsyncSession`. Caller commits.
        user: Object with ``plan`` / ``id`` / ``wallet_balance_cents`` /
            ``monthly_credit_cents`` / ``openrouter_key_hash`` attrs.
        on_failure: ``"warn"`` (default) logs the OR PATCH failure but
            still mirrors the cache; ``"raise"`` re-raises so callers
            (the wallet top-up route) can surface a 503 to the client.

    Returns:
        The cents value that was synced (may differ from the cache
        before the call if the wallet just changed).

    Raises:
        OpenRouterManagementError: When ``on_failure='raise'`` and OR
            rejects the PATCH.
    """
    limit_cents = compute_user_or_limit(user)
    user_id = getattr(user, "id", None)
    key_hash = getattr(user, "openrouter_key_hash", None)
    plan = str(getattr(user, "plan", "free") or "free")

    if key_hash:
        limit_usd = float(limit_cents) / 100.0
        try:
            await set_user_limit(str(key_hash), limit_usd)
        except OpenRouterManagementError:
            if on_failure == "raise":
                raise
            logger.warning(
                "cost_guard.set_limit_failed user_id=%s plan=%s "
                "key_hash=%s limit_cents=%s",
                user_id,
                plan,
                str(key_hash)[:12],
                limit_cents,
            )
    else:
        logger.info(
            "cost_guard.skip_or_patch user_id=%s plan=%s "
            "reason=no_key_hash limit_cents=%s",
            user_id,
            plan,
            limit_cents,
        )

    if user_id is not None:
        await _persist_cached_limit(
            session,
            user_id=user_id,
            limit_cents=limit_cents,
        )

    logger.info(
        "cost_guard.synced user_id=%s plan=%s limit_cents=%s",
        user_id,
        plan,
        limit_cents,
    )
    return limit_cents


__all__ = [
    "PLAN_LIMIT_CEILING_CENTS",
    "compute_user_or_limit",
    "sync_user_or_limit",
]
