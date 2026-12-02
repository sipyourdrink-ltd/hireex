"""Public Lemon Squeezy webhook endpoint (MT-09).

``POST /webhooks/billing`` does the absolute minimum on the hot path,
per the "outbox + inbox pattern":

0. Reject with 404 unless ``HIREEX_BILLING__PROVIDER=lemonsqueezy``.
1. Read the **raw** request body — signature verification needs the
   exact bytes, including whitespace LS sent.
2. HMAC-SHA256 verify against ``LEMONSQUEEZY_WEBHOOK_SECRET``. Bad
   signature → 400.
3. ``INSERT ... ON CONFLICT (provider, event_id) DO NOTHING`` into
   ``webhook_inbox``. Duplicate event → 200 immediately, no
   dispatcher call.
4. Dispatch via :func:`core.billing.lemonsqueezy.process_event`. Mark
   ``processed_at = now()`` on success; on exception, write the error
   and bump ``attempts`` (the inbox sweep retries later).

Provider-agnostic path (``/webhooks/billing``) and provider-agnostic
event ID — once we pivot to native Stripe the same handler works as
long as the signature scheme is swapped in.

The route is mounted **without** an auth dep — the LS HMAC signature
is the auth. Any auth-middleware that consumes the body would break
signature verification, so this router goes onto the app before any
such middleware is added (today none consume the body).
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from core.billing import lemonsqueezy as ls
from core.billing.lemonsqueezy import BillingSignatureError
from core.billing.provider import lemonsqueezy_enabled
from core.db.engine import lock_scope

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

# Hard-coded provider tag stored in ``webhook_inbox.provider``. Keeping
# it as a module constant (not a settings field) means a future
# co-tenancy with native Stripe can land both providers in one table
# without a schema migration.
_PROVIDER = "lemonsqueezy"


def _extract_event_id(payload: dict[str, Any]) -> str | None:
    """Return the LS-stable event id; tolerate slight payload shape drift.

    LS sends ``meta.webhook_id`` (UUID) on every webhook. Older test
    fixtures may use ``meta.event_id`` instead — accept both.
    """
    meta = payload.get("meta") or {}
    return meta.get("webhook_id") or meta.get("event_id") or meta.get("id")


async def _try_advisory_lock(
    session: AsyncSession,
    *,
    provider: str,
    event_id: str,
) -> bool:
    """Try to acquire a transaction-scoped advisory lock on the event.

    MT-70: ``ON CONFLICT DO NOTHING`` is not enough — a concurrent
    re-delivery from LS + an admin reprocess can both pass the dedup
    gate when the first worker is still inside ``process_event``. The
    advisory lock is held for the lifetime of the transaction so no two
    workers can be inside the dispatch for the same ``(provider, event)``
    simultaneously. The lock is released atomically when we commit (or
    rollback), so a crashed worker leaves no stale lock behind.

    Returns:
        ``True`` when the lock was acquired (or the underlying engine
        does not support advisory locks — e.g. sqlite tests; falling
        through preserves the in-memory test fixtures' behaviour).
        ``False`` when another worker holds the lock.
    """
    from sqlalchemy import text as _text

    try:
        result = await session.execute(
            _text(
                "SELECT pg_try_advisory_xact_lock("
                "  hashtextextended(:key, 0)"
                ") AS acquired",
            ),
            {"key": f"{provider}:{event_id}"},
        )
        row = result.first()
        if row is None:
            return True  # impossible on Postgres; defensive
        return bool(row[0])
    except Exception:
        # sqlite / non-Postgres engine has no advisory lock; fall
        # through to the inbox-row dedup gate. Production talks to
        # Postgres so the race is still closed there.
        return True


@router.post("/billing", status_code=status.HTTP_200_OK)
async def billing_webhook(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Handle one Lemon Squeezy webhook delivery.

    Rejected with 404 unless ``HIREEX_BILLING__PROVIDER=lemonsqueezy``.
    """
    if not lemonsqueezy_enabled():
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "billing_disabled",
        )
    body = await request.body()
    sig = request.headers.get("x-signature") or request.headers.get("X-Signature")
    try:
        valid = ls.verify_webhook(body, sig)
    except BillingSignatureError as exc:
        logger.exception("billing.webhook.misconfigured")
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Billing webhook secret not configured.",
        ) from exc
    if not valid:
        logger.warning("billing.webhook.invalid_signature")
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "invalid_signature",
        )

    try:
        payload: dict[str, Any] = json.loads(body)
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "invalid_json",
        ) from exc

    event_id = _extract_event_id(payload)
    if not event_id:
        # No stable id → cannot dedup. We accept the event but skip the
        # inbox row to avoid silently swallowing the dispatch. MT-580:
        # bracket the dispatch in an explicit txn so multi-statement
        # writes (plan flip + snapshot row) are atomic under engine
        # AUTOCOMMIT.
        logger.warning("billing.webhook.no_event_id")
        async with lock_scope(session):
            await ls.process_event(payload, session)
        return {"received": True, "deduped": False}

    event_name = (payload.get("meta") or {}).get("event_name")
    kind = ((payload.get("meta") or {}).get("custom_data") or {}).get(
        "kind"
    ) or event_name

    # MT-70 + MT-580: serialise concurrent re-deliveries for the same
    # event id. ``lock_scope`` opens an explicit BEGIN/COMMIT around the
    # advisory-lock + inbox INSERT + dispatch + mark_processed so the
    # lock survives under engine AUTOCOMMIT (pgbouncer pooler). On
    # exception the scope rolls back and we re-open a fresh txn to
    # record the failure.
    duplicate_short_circuit = False
    handler_exc: Exception | None = None
    result: Any = None
    try:
        async with lock_scope(session):
            locked = await _try_advisory_lock(
                session,
                provider=_PROVIDER,
                event_id=str(event_id),
            )
            if not locked:
                logger.info(
                    "billing.webhook.lock_contention event_id=%s event_name=%s",
                    event_id,
                    event_name,
                )
                # 409 is the canonical "already in progress" — LS
                # retries with backoff per its at-least-once policy
                # and the next attempt finds the row already processed.
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "in_flight",
                )

            # MT-70: the inbox INSERT, dispatch, and mark_processed now
            # share ONE transaction with the advisory lock. A crash
            # between the insert and the handler completion rolls back
            # the inbox row; LS's retry sees a clean slate and the
            # side effects fire exactly once.
            inserted = await ls.insert_inbox_event(
                session,
                provider=_PROVIDER,
                event_id=str(event_id),
                kind=str(kind) if kind else None,
                payload=payload,
            )
            if not inserted:
                # Existing inbox row — only a true no-op when the prior
                # delivery actually finished its handler. The advisory
                # lock guarantees no other worker is inside
                # ``process_event`` for this event right now, so a NULL
                # ``processed_at`` definitively means the prior attempt
                # crashed mid-dispatch and we MUST re-run.
                already_done = await ls.is_inbox_processed(
                    session,
                    provider=_PROVIDER,
                    event_id=str(event_id),
                )
                if already_done:
                    logger.info(
                        "billing.webhook.duplicate event_id=%s event_name=%s",
                        event_id,
                        event_name,
                    )
                    duplicate_short_circuit = True
                else:
                    logger.info(
                        "billing.webhook.retry_unprocessed event_id=%s event_name=%s",
                        event_id,
                        event_name,
                    )

            if not duplicate_short_circuit:
                try:
                    result = await ls.process_event(payload, session)
                    await ls.mark_inbox_processed(
                        session,
                        event_id=str(event_id),
                        provider=_PROVIDER,
                    )
                except HTTPException:
                    raise
                except Exception as exc:
                    # Capture so we can finalise the failure record
                    # OUTSIDE the lock scope (which will rollback when
                    # we re-raise).
                    handler_exc = exc
                    raise
    except HTTPException:
        # 409 in_flight or signature errors — propagate as-is.
        raise
    except Exception as exc:
        # MT-70: ``lock_scope`` rolled back the in-flight txn so the
        # inbox row disappears for the next retry. Open a fresh txn
        # to record the failure for the reconcile sweep.
        if handler_exc is None:
            handler_exc = exc
        logger.exception(
            "billing.webhook.handler_failed event_id=%s",
            event_id,
        )
        try:
            async with lock_scope(session):
                # MT-522: pass payload + kind so the failure-path
                # INSERT keeps the original dispatchable JSON for an
                # admin retry. Without this the inbox row carries
                # ``payload='{}'::jsonb`` and the retry no-ops,
                # breaking duplicate detection forever.
                await ls.mark_inbox_processed(
                    session,
                    event_id=str(event_id),
                    provider=_PROVIDER,
                    error=repr(handler_exc),
                    kind=str(kind) if kind else None,
                    payload=payload,
                )
        except Exception:
            logger.exception(
                "billing.webhook.failure_record_failed event_id=%s",
                event_id,
            )
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "handler_failed",
        ) from handler_exc

    if duplicate_short_circuit:
        return {"received": True, "deduped": True}

    logger.info(
        "billing.webhook.processed event_id=%s event_name=%s result=%s",
        event_id,
        event_name,
        result,
    )
    return {"received": True, "event_id": str(event_id), "result": result}
