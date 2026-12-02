"""MT-947 Phase 2 — provider-agnostic webhook router.

Single endpoint:

    POST /billing/webhook/{processor_slug}

Lookup flow:

1. Resolve the adapter via
   ``core.billing.processors.registry.get_by_slug(session, slug)`` —
   the helper loads ``payment_processors.config_jsonb`` and constructs
   the cached adapter instance. Unknown slug → 404.
2. Verify the request signature via the adapter — bad signature → 401.
3. Parse the raw body into a normalised event via the adapter; an
   adapter that returns ``None`` (event type the adapter intentionally
   ignores) → 204.
4. Hand the normalised event to
   :func:`core.billing.processor_dispatch.dispatch_normalised_event`,
   which owns the inbox-keyed idempotency gate + the wallet /
   subscription mutations. The dispatch helper is provider-agnostic.

The legacy ``/webhooks/billing`` route (LS-only) stays mounted during
the transition. A follow-up ticket retires it once Phase 4's call-site
sweep lands.

The route is mounted **without** an auth dep — the adapter's
:meth:`verify_webhook` is the auth gate. Any auth-middleware that
consumes the body would break signature verification, so this router
goes onto the app before any such middleware (today none consume the
body).
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from core.billing.processor_dispatch import dispatch_normalised_event
from core.billing.processors.registry import (
    PaymentProcessorNotFound,
    get_by_slug,
)
from core.billing.provider import billing_enabled

logger = logging.getLogger(__name__)


# Mounted by ``api/main.py`` after CORS + JSON-logging middleware. No
# auth dep — the adapter's ``verify_webhook`` is the auth gate.
router = APIRouter(prefix="/billing/webhook", tags=["billing", "webhooks"])


@router.post("/{processor_slug}", status_code=status.HTTP_200_OK)
async def webhook(
    processor_slug: str,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
) -> Response:
    """Verify, parse, and dispatch one provider webhook delivery.

    Args:
        processor_slug: Path component identifying the adapter — must
            match a row in ``payment_processors.slug``. Unknown slugs
            return 404.
        request: FastAPI request — the raw body is read **before** any
            JSON parse so HMAC verification operates on the exact bytes
            the provider sent.
        session: Active :class:`AsyncSession` — supplied by the standard
            DB dependency. The dispatcher writes to ``webhook_inbox``
            and the wallet/subscription tables; we ``commit()`` here so
            a per-route transaction boundary exists and ``get_db`` rolls
            back on uncaught exceptions.

    Returns:
        200 with empty body on a successful dispatch, 204 when the
        adapter chose to ignore the event type, 401 on signature
        failure, 404 on unknown processor or when billing is disabled
        (``HIREEX_BILLING__PROVIDER=none``).
    """
    if not billing_enabled():
        # Billing off: reject before touching the DB or the body.
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "billing_disabled",
        )
    try:
        adapter = await get_by_slug(session, processor_slug)
    except PaymentProcessorNotFound as exc:
        # Unknown slug — 404 so an operator typo on a webhook URL
        # surfaces fast instead of silently 200-ing the delivery.
        logger.warning(
            "billing.webhook.unknown_processor slug=%s", processor_slug,
        )
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "unknown_processor",
        ) from exc

    raw_body = await request.body()
    headers = dict(request.headers)

    try:
        verified = await adapter.verify_webhook(
            headers=headers, raw_body=raw_body,
        )
    except Exception as exc:
        # Adapter bugs (mis-configured secret, malformed header) must
        # surface as 401, not 500 — providers treat 5xx as "retry" and
        # would storm the inbox with duplicate deliveries.
        logger.exception(
            "billing.webhook.verify_failed slug=%s", processor_slug,
        )
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "verify_failed",
        ) from exc

    if not verified:
        logger.warning(
            "billing.webhook.bad_signature slug=%s", processor_slug,
        )
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "bad_signature",
        )

    event = adapter.parse_event(raw_body)
    if event is None:
        # Adapter intentionally ignored this event type (e.g. a
        # provider-specific test ping). LS treats 2xx as "stop
        # retrying" — 204 is the canonical "accepted, no body".
        logger.info(
            "billing.webhook.ignored slug=%s", processor_slug,
        )
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    result = await dispatch_normalised_event(session, event, processor_slug)
    logger.info(
        "billing.webhook.dispatched slug=%s kind=%s result=%s",
        processor_slug,
        getattr(event, "kind", None),
        result,
    )
    # Per-route txn boundary — the dispatcher writes inside this scope.
    await session.commit()
    return Response(status_code=status.HTTP_200_OK)


__all__ = ["router"]
