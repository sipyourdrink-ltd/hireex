"""Append-only ``admin_audit`` row writer (MT-19, MT-137, MT-139).

Every mutating admin route MUST call :func:`write_audit` so the
operator console has a paper trail of who did what. The table is
write-only at the route layer — the dashboard reads it but never
deletes.

MT-137 — semantics:

* ``required=True`` (default for destructive routes): a failing INSERT
  re-raises so the surrounding transaction rolls back. The contract is
  "no audit row, no mutation".
* ``required=False`` (the polling list-view audit): swallows DB errors
  so a flaky audit table cannot 500 a read endpoint that is best-effort
  anyway.

MT-137 — actor identity: every row carries an immutable
``actor_email`` column. The previous shape used a ``users.id`` FK with
``ON DELETE SET NULL`` — when an ultra-admin row was hard-deleted the
historical rows lost their actor. Email-as-text outlives the actor.

MT-139 — :func:`merge_impersonation_payload` annotates payloads with
``impersonated_by`` / ``impersonated_target_email`` whenever the
resolved actor carries a ``_real_user`` attribute, so every audit row
written during an impersonation session names BOTH actors.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


# Sentinel for legacy callers that still pass ``actor_user_id`` only —
# the ``actor_email`` column is NOT NULL after the MT-137 migration so
# the writer must provide *something*. ``<unknown>`` is unmistakable
# in the audit UI; a one-time WARNING log surfaces the legacy path.
_UNKNOWN_ACTOR: str = "<unknown>"


async def write_audit(
    session: AsyncSession,
    *,
    actor_user_id: str | None,
    action: str,
    target: str | None = None,
    payload: dict[str, Any] | None = None,
    actor_email: str | None = None,
    required: bool = False,
) -> None:
    """Insert one row into ``admin_audit``.

    Args:
        session: Per-request ``AsyncSession``; the caller is responsible
            for the surrounding ``commit`` call.
        actor_user_id: UUID of the user performing the action; ``None``
            for system writes (mode flip via env).
        action: Short slug — e.g. ``send_invite``, ``reset_wallet``,
            ``flip_mode``.
        target: Free-form target identifier (email or row id).
        payload: Optional JSON body with action-specific context. When
            the resolved actor is impersonating a target user
            (``_real_user`` set on the User row), the caller should pass
            ``payload['impersonated_by']`` so the audit row names BOTH
            actors (MT-139). Use :func:`merge_impersonation_payload`.
        actor_email: Immutable email-as-text for the audit row. Falls
            back to ``<unknown>`` if absent — emit a WARNING so the
            legacy call site can be tracked down.
        required: When ``True``, re-raise on DB error so the route's
            transaction rolls back. Default ``False`` keeps the legacy
            "audit must never block" semantics for read-side polls.

    Raises:
        Exception: Re-raised when ``required=True`` and the INSERT
            fails. The route's transaction MUST roll back.
    """
    if not actor_email:
        actor_email = _UNKNOWN_ACTOR
        logger.warning(
            "admin_audit.legacy_call action=%s target=%s — no actor_email",
            action,
            target,
        )
    body = json.dumps(payload or {})
    try:
        await session.execute(
            text(
                "INSERT INTO admin_audit "
                "(actor_user_id, actor_email, action, target, payload) "
                "VALUES "
                "(CAST(:actor AS uuid), :actor_email, :action, :target, "
                " CAST(:payload AS JSONB))",
            ).bindparams(
                actor=actor_user_id,
                actor_email=actor_email,
                action=action,
                target=target,
                payload=body,
            ),
        )
    except Exception:
        logger.exception(
            "admin_audit.write_failed action=%s target=%s required=%s",
            action,
            target,
            required,
        )
        if required:
            # MT-137: destructive routes propagate the failure so the
            # surrounding transaction rolls back atomically — no audit
            # row, no mutation.
            raise


def merge_impersonation_payload(
    actor: Any,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Annotate ``payload`` with impersonation context (MT-139).

    When ``actor._real_user`` is set (an ultra-admin is acting as the
    target), append ``impersonated_by`` / ``impersonated_target_email``
    so every audit row written during the session names BOTH actors.
    """
    out = dict(payload or {})
    real = getattr(actor, "_real_user", None)
    if real is not None:
        out.setdefault("impersonated_by", getattr(real, "email", None))
        out.setdefault("impersonated_target_email", getattr(actor, "email", None))
    return out


# MT-902: every admin-side email send path (GoTrue magic-link, polite-
# decline via Resend, preflight ack) needs to land an audit row that
# records WHY a send did or did not happen — ``sent=True`` alone hides
# suppression and rate-limit divergence. ``audit_email_send`` folds the
# outcome→payload shaping into one helper so every caller writes the
# same JSON keys (``sent``, ``reason``, ``retry_after_s``, ``attempts``)
# and a future audit-replayer can group send-events without touching
# each call site.


async def audit_email_send(
    session: AsyncSession,
    *,
    actor_user_id: str | None,
    actor_email: str | None,
    target_email: str,
    sent: bool,
    reason: str,
    via: str,
    retry_after_s: int | None = None,
    attempts: int = 1,
    extra: dict[str, Any] | None = None,
    required: bool = False,
) -> None:
    """Insert one ``send_invite`` (or send-shaped) audit row (MT-902).

    Args:
        session: per-request ``AsyncSession``; caller commits.
        actor_user_id: UUID of the operator triggering the send; ``None``
            for system-initiated sends (cron sweeps, webhook reactors).
        actor_email: immutable email-as-text for the audit row; falls
            back to ``<unknown>`` when ``None`` (matches
            :func:`write_audit` semantics).
        target_email: recipient address; lands in the ``target`` column.
        sent: ``True`` iff the send actually delivered (or was
            deliberately skipped via suppression and the caller wants
            that recorded as a "non-failure"). Per
            :class:`core.admin.email_client.GotrueSendResult`,
            suppression maps to ``sent=False, reason="suppressed"`` so
            the operator can audit-grep both states.
        reason: short slug from the send helper (``ok`` / ``suppressed``
            / ``rate_limited`` / ``bad_request`` / ``upstream_error``).
        via: short slug for the send pathway — ``admin_invite`` for
            single-row, ``admin_bulk_invite`` for CSV upload, etc.
        retry_after_s: cooldown in seconds when ``reason ==
            "rate_limited"``; preserved on the audit row so a follow-up
            replay knows when to retry without re-running the helper.
        attempts: number of POST attempts the helper made; surfaces
            transient-vs-immediate failures in the audit timeline.
        extra: optional per-call payload extensions (e.g. ``"bulk":
            True``); merged into the audit ``payload`` JSON.
        required: when ``True`` a failing INSERT re-raises so the
            caller's transaction rolls back (mirrors
            :func:`write_audit`).
    """
    payload: dict[str, Any] = {
        "sent": bool(sent),
        "reason": reason,
        "via": via,
        "attempts": int(attempts),
    }
    if retry_after_s is not None:
        payload["retry_after_s"] = int(retry_after_s)
    if extra:
        # Caller-provided keys take precedence so a downstream patch can
        # override (e.g. tagging a row as ``"bulk": True`` without
        # touching this helper).
        payload.update(extra)
    await write_audit(
        session,
        actor_user_id=actor_user_id,
        actor_email=actor_email,
        action="send_invite",
        target=target_email,
        payload=payload,
        required=required,
    )


__all__ = [
    "audit_email_send",
    "merge_impersonation_payload",
    "write_audit",
]
