"""Provider-agnostic dispatch of normalised billing webhook events.

Public surface:

* :func:`dispatch_normalised_event` — entry point the
  ``/billing/webhook/{processor_slug}`` route calls after the adapter
  has verified + parsed a delivery into a ``NormalisedEvent``. Branches
  on ``event.kind`` and applies the right wallet / subscription mutation
  through the existing primitives. No provider knowledge here.

Idempotency: keyed on ``(processor_slug, raw_event_id)`` via
``webhook_inbox`` (migration ``2026_05_01_0003``). Insert-then-check —
a duplicate insert returns ``False`` and we short-circuit. Wallet
primitives are themselves idempotent on ``(kind, ref_table, ref_id)``
as a second line of defence against operator-issued duplicates.

The event shape is duck-typed via a structural ``Protocol`` so unit
tests can exercise the branch table with any namespace-style stand-in
without importing Phase 1 dataclasses at collection time.
"""

from __future__ import annotations

from datetime import datetime
import json
import logging
from typing import Any, Protocol, runtime_checkable
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.billing import wallet as _wallet
from core.db.engine import lock_scope

logger = logging.getLogger(__name__)


@runtime_checkable
class NormalisedEventLike(Protocol):
    """Structural subset of Phase 1's ``NormalisedEvent``."""

    kind: str
    user_email: str | None
    external_customer_id: str
    external_order_id: str
    external_subscription_id: str | None
    hireex_slug: str
    amount_cents: int
    currency: str
    raw_event_id: str
    occurred_at: datetime
    metadata: dict[str, Any]


# ---------------------------------------------------------------------------
# Inbox idempotency helpers — keyed on (processor_slug, event_id).
# ---------------------------------------------------------------------------


async def _insert_inbox_event(
    session: AsyncSession,
    *,
    processor_slug: str,
    raw_event_id: str,
    kind: str,
    payload: dict[str, Any],
) -> bool:
    """Insert once. ``True`` on fresh insert, ``False`` on dedup hit.

    The legacy ``provider`` / ``event_id`` columns are populated alongside
    the new ``processor_slug`` so reconcile tooling that reads the legacy
    columns keeps working until Phase 4 retires the duplication.
    """
    stmt = text(
        """
        INSERT INTO webhook_inbox (
            provider, event_id, processor_slug, kind, payload
        ) VALUES (
            :slug, :event_id, :slug, :kind, CAST(:payload AS JSONB)
        )
        ON CONFLICT (processor_slug, event_id) DO NOTHING
        RETURNING id
        """,
    )
    result = await session.execute(
        stmt,
        {
            "slug": processor_slug,
            "event_id": raw_event_id,
            "kind": kind,
            "payload": json.dumps(payload),
        },
    )
    return result.fetchone() is not None


async def _is_inbox_processed(
    session: AsyncSession,
    *,
    processor_slug: str,
    raw_event_id: str,
) -> bool:
    """Return ``True`` iff the inbox row has ``processed_at`` stamped."""
    result = await session.execute(
        text(
            """
            SELECT processed_at IS NOT NULL AS done
              FROM webhook_inbox
             WHERE processor_slug = :slug
               AND event_id = :event_id
            """,
        ),
        {"slug": processor_slug, "event_id": raw_event_id},
    )
    row = result.fetchone()
    return bool(row and row[0])


async def _mark_inbox_processed(
    session: AsyncSession,
    *,
    processor_slug: str,
    raw_event_id: str,
) -> None:
    """Stamp ``processed_at = now()`` for a successful dispatch."""
    await session.execute(
        text(
            "UPDATE webhook_inbox "
            "   SET processed_at = now(), error = NULL "
            " WHERE processor_slug = :slug "
            "   AND event_id = :event_id",
        ),
        {"slug": processor_slug, "event_id": raw_event_id},
    )


# ---------------------------------------------------------------------------
# User resolver — metadata.user_id first, email fallback second.
# ---------------------------------------------------------------------------


async def _resolve_user_id(
    session: AsyncSession,
    event: NormalisedEventLike,
) -> UUID | None:
    """Return the HireEx user UUID for an event, or ``None`` if unknown."""
    raw = (event.metadata or {}).get("user_id")
    if raw:
        try:
            return UUID(str(raw))
        except (TypeError, ValueError):
            logger.warning("billing.dispatch.bad_user_id_metadata raw=%r", raw)

    if event.user_email:
        result = await session.execute(
            text("SELECT id FROM users WHERE email = :em LIMIT 1"),
            {"em": str(event.user_email)},
        )
        row = result.first()
        if row is not None:
            try:
                return UUID(str(row[0]))
            except (TypeError, ValueError):
                logger.warning("billing.dispatch.user_id_cast_failed row=%r", row)
    return None


# ---------------------------------------------------------------------------
# Per-kind handlers — single-purpose, all idempotent on ledger keys.
# ---------------------------------------------------------------------------


async def _handle_payment_succeeded(
    session: AsyncSession,
    event: NormalisedEventLike,
    user_id: UUID,
    processor_slug: str,
) -> dict[str, Any]:
    """Topup-slug → ``wallet.topup``; plan-slug → no-op (sub event owns it)."""
    if event.hireex_slug.startswith("topup"):
        new_balance = await _wallet.topup(
            session=session,
            user_id=user_id,
            amount_cents=int(event.amount_cents),
            external_order_id=event.external_order_id,
            note=f"topup:{processor_slug}:{event.raw_event_id}",
        )
        return {
            "kind": "payment_succeeded",
            "wallet_topup": int(event.amount_cents),
            "balance_after": new_balance,
        }
    return {"kind": "payment_succeeded", "noop": True}


async def _revoke_or_subkey(session: AsyncSession, user_id: UUID) -> bool:
    """MT-883: revoke OR sub-key + NULL cached columns; best-effort on OR."""
    row = (
        await session.execute(
            text("SELECT openrouter_key_hash FROM users WHERE id = :uid"),
            {"uid": str(user_id)},
        )
    ).first()
    if row is None or not row[0]:
        return False
    try:
        from core.billing.openrouter import OpenRouterManagementError, revoke_key

        await revoke_key(str(row[0]))
    except OpenRouterManagementError:
        logger.warning(
            "billing.dispatch.refund.or_revoke_failed user_id=%s "
            "— daily reconcile sweep will retry", user_id,
        )
    except Exception:
        # Best-effort — DB reset below wins; reconcile sweep retries the OR side.
        logger.exception(
            "billing.dispatch.refund.or_revoke_unexpected user_id=%s", user_id,
        )
    # NULL the cached columns regardless of the OR call result so the UI
    # banner + compute_user_or_limit() agree ("no key, $0 cap").
    await session.execute(
        text(
            "UPDATE users SET openrouter_key_hash = NULL,"
            " openrouter_key_id = NULL, openrouter_limit_cents = 0"
            " WHERE id = :uid",
        ),
        {"uid": str(user_id)},
    )
    return True


async def _handle_refund_issued(
    session: AsyncSession,
    event: NormalisedEventLike,
    user_id: UUID,
) -> dict[str, Any]:
    """Topup refund → ``wallet.debit``; subscription refund → revoke + zero.

    MT-883 + MT-884: a subscription refund is at-least-as-destructive as
    cancel: zero wallet via ``wallet.debit`` (idempotent on
    ``(kind='refund_topup', ref_id)``), revoke the OR sub-key, then drop
    plan to free + clear monthly_credit + reset Pro tasters.
    ``event.amount_cents`` is negative per contract; ``abs()`` so the
    primitive (which rejects non-positive) doesn't trip.
    """
    amount_abs = abs(int(event.amount_cents))
    if amount_abs <= 0:
        logger.warning("billing.dispatch.refund.zero_amount event=%s", event.raw_event_id)
        return {"kind": "refund_issued", "noop": True}

    if event.hireex_slug.startswith("topup"):
        new_balance = await _wallet.debit(
            session=session,
            user_id=user_id,
            amount_cents=amount_abs,
            ref_table="invoice_snapshots",
            ref_id=event.external_order_id,
            reason=f"refund:{event.raw_event_id}",
        )
        return {
            "kind": "refund_issued",
            "wallet_debited": amount_abs,
            "balance_after": new_balance,
        }

    # MT-884: zero the wallet so lifetime metric + live balance reflect refund.
    bal_row = (
        await session.execute(
            text("SELECT wallet_balance_cents FROM users WHERE id = :uid"),
            {"uid": str(user_id)},
        )
    ).first()
    current_balance = int(bal_row[0]) if bal_row is not None and bal_row[0] else 0
    wallet_zeroed = 0
    if current_balance > 0:
        await _wallet.debit(
            session=session, user_id=user_id, amount_cents=current_balance,
            ref_table="invoice_snapshots", ref_id=event.external_order_id,
            reason=f"refund:subscription:{event.raw_event_id}",
        )
        wallet_zeroed = current_balance

    # MT-883: revoke OR sub-key BEFORE the plan flip so the brief Plus→Free
    # transition window cannot serve paid calls on the old bearer.
    revoked = await _revoke_or_subkey(session, user_id)

    await session.execute(
        text(
            """
            UPDATE users
               SET plan = 'free',
                   billing_subscription_id = NULL,
                   plan_renews_at = NULL,
                   monthly_credit_cents = 0,
                   monthly_credit_resets_at = NULL,
                   pro_taster_quota_used_in_cycle = 0
             WHERE id = :uid
            """,
        ),
        {"uid": str(user_id)},
    )
    return {
        "kind": "refund_issued",
        "plan": "free",
        "wallet_debited": wallet_zeroed,
        "or_subkey_revoked": revoked,
    }


async def _handle_subscription_state(
    session: AsyncSession,
    event: NormalisedEventLike,
    user_id: UUID,
) -> dict[str, Any]:
    """Map kind → target plan and UPDATE users.plan accordingly.

    Snapshot insert + monthly-credit reseed lives behind Phase 1's
    adapter-specific handler; this dispatcher keeps the user-facing
    plan column in sync so gating reads stay correct even mid-transition.
    """
    if event.kind in {
        "subscription_started",
        "subscription_updated",
        "subscription_resumed",
    }:
        slug = event.hireex_slug or ""
        if slug.endswith("pro") or slug == "pro":
            target_plan = "pro"
        elif slug.endswith("plus") or slug == "plus":
            target_plan = "plus"
        else:
            logger.warning(
                "billing.dispatch.unknown_plan_slug slug=%s event=%s",
                slug, event.raw_event_id,
            )
            return {"kind": event.kind, "noop": True}
    else:
        target_plan = "free"

    await session.execute(
        text(
            """
            UPDATE users
               SET plan = :plan,
                   billing_subscription_id = COALESCE(
                       :sub_id, billing_subscription_id
                   )
             WHERE id = :uid
            """,
        ),
        {
            "plan": target_plan,
            "sub_id": event.external_subscription_id,
            "uid": str(user_id),
        },
    )
    return {"kind": event.kind, "plan": target_plan}


# ---------------------------------------------------------------------------
# Public entry point.
# ---------------------------------------------------------------------------


async def dispatch_normalised_event(
    session: AsyncSession,
    event: NormalisedEventLike,
    processor_slug: str,
) -> dict[str, Any]:
    """Apply a verified, parsed webhook event to the runtime tables.

    Provider-agnostic — every branch reads only normalised fields, never
    raw provider JSON. Idempotency via ``webhook_inbox`` keyed on
    ``(processor_slug, raw_event_id)``; a re-delivery short-circuits
    with ``{"deduped": True, "kind": kind}``.

    Args:
        session: Active ``AsyncSession``. Caller (route) owns commit;
            this helper opens a ``lock_scope`` frame so the inbox
            insert + wallet/subscription mutation share one transaction
            under an AUTOCOMMIT engine config.
        event: Normalised event from an adapter's ``parse_event``.
        processor_slug: The active processor's slug — written to the
            inbox row so reconciliation can group by provider.

    Returns:
        Small dict for the route log: ``{"deduped": True, ...}`` on
        replay, ``{"ignored": True, "reason": ...}`` on unknown kind /
        unresolved user, otherwise the per-handler result.
    """
    kind = str(event.kind)
    raw_event_id = str(event.raw_event_id)
    payload = dict(event.metadata or {})
    payload.setdefault("kind", kind)

    async with lock_scope(session):
        # 1. Inbox dedup gate — INSERT, then check on conflict.
        try:
            inserted = await _insert_inbox_event(
                session,
                processor_slug=processor_slug,
                raw_event_id=raw_event_id,
                kind=kind,
                payload=payload,
            )
        except Exception:
            # Pre-migration build: missing ``processor_slug`` column.
            # Treat as fresh; wallet ledger's own dedup gate prevents
            # double-credit in this rolling-deploy window.
            logger.exception(
                "billing.dispatch.inbox_insert_failed slug=%s event=%s",
                processor_slug, raw_event_id,
            )
            inserted = True

        if not inserted:
            already_done = await _is_inbox_processed(
                session,
                processor_slug=processor_slug,
                raw_event_id=raw_event_id,
            )
            if already_done:
                logger.info(
                    "billing.dispatch.duplicate slug=%s event=%s kind=%s",
                    processor_slug, raw_event_id, kind,
                )
                return {"deduped": True, "kind": kind}
            # Crashed prior attempt → re-run side effects. Wallet
            # ledger's ledger-keyed dedup is the safety net.

        # 2. Resolve the affected user — every branch needs it.
        user_id = await _resolve_user_id(session, event)
        if user_id is None:
            logger.warning(
                "billing.dispatch.user_unresolved slug=%s event=%s kind=%s",
                processor_slug, raw_event_id, kind,
            )
            return {"ignored": True, "reason": "user_unresolved", "kind": kind}

        # 3. Branch on ``kind`` — single dispatch table.
        if kind == "checkout_completed":
            # Hosted checkout finished; payment_succeeded does the work.
            result: dict[str, Any] = {"kind": kind, "noop": True}
        elif kind == "payment_succeeded":
            result = await _handle_payment_succeeded(
                session, event, user_id, processor_slug,
            )
        elif kind == "payment_failed":
            # Recoverable; LS-style dunning grace lives in the sub handler.
            result = {"kind": kind, "noop": True}
        elif kind == "refund_issued":
            result = await _handle_refund_issued(session, event, user_id)
        elif kind in {
            "subscription_started",
            "subscription_updated",
            "subscription_paused",
            "subscription_resumed",
            "subscription_cancelled",
        }:
            result = await _handle_subscription_state(session, event, user_id)
        else:
            logger.warning(
                "billing.dispatch.unknown_kind slug=%s kind=%s event=%s",
                processor_slug, kind, raw_event_id,
            )
            return {"ignored": True, "reason": "unknown_kind", "kind": kind}

        # 4. Stamp inbox-processed so a redelivery short-circuits.
        await _mark_inbox_processed(
            session,
            processor_slug=processor_slug,
            raw_event_id=raw_event_id,
        )
        logger.info(
            "billing.dispatch.processed slug=%s kind=%s event=%s result=%s",
            processor_slug, kind, raw_event_id, result,
        )
        return result


__all__ = ["NormalisedEventLike", "dispatch_normalised_event"]
