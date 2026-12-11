"""Admin maintenance endpoints — GoTrue-bypass diagnostics (MT-370).

Adds a single ``POST /admin/maintenance/test-send`` route that bypasses
GoTrue and posts a "ping" payload directly to Resend's ``/emails`` REST
API. The operator uses it to triangulate "magic link not arriving"
incidents:

* If the magic-link flow fails AND ``test-send`` succeeds → the bug is
  in the GoTrue side (SMTP creds, rate limit, template fetch).
* If the magic-link flow succeeds AND ``test-send`` fails → Resend's
  REST credential is the wrong one (the SMTP user/pass GoTrue uses is
  separate from the API key the REST client uses).
* If both fail → likely the Resend account itself (suspended, free
  tier exhausted, domain unverified).

The route is gated by :func:`require_ultra_admin` — sending a real
email costs operator quota, so a normal admin cannot trigger it. The
audit trail captures the actor + the recipient + Resend's response
status so a post-mortem can correlate against the Resend dashboard.

MT-629: a per-actor in-process cooldown (60s) prevents accidental or
malicious quota burn — Resend's free tier is 100/day across the
entire account; one bored ultra-admin running ``for i in $(seq 1 100);
do curl …; done`` previously exhausted the day in seconds. The
cooldown is keyed on ``actor.id`` and resets on pod restart (acceptable
noise floor — rolling restart re-arms the cooldown for every actor).
The 429 carries ``Retry-After`` so operators see the exact wait window.
"""

from __future__ import annotations

import logging
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, EmailStr
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from core.admin import write_audit
from core.admin.email_client import post_resend
from core.config import Settings, get_settings
from core.db.models import User
from core.llm.safe_log import hash_email

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/maintenance", tags=["admin", "maintenance"])

# MT-370: a deliberately boring "ping" so the operator-facing inbox
# doesn't fill with marketing-shaped noise. The HTML mirror keeps
# multipart deliverability flat (MT-168 contract).
_PING_SUBJECT: str = "HireEx maintenance ping"
_PING_TEXT: str = (
    "This is a maintenance ping sent from the HireEx admin console. "
    "If you received this, Resend REST is healthy from the API "
    "container. No action needed."
)
_PING_HTML: str = (
    "<!doctype html><html><body>"
    "<p>This is a maintenance ping sent from the HireEx admin console.</p>"
    "<p>If you received this, Resend REST is healthy from the API "
    "container. No action needed.</p>"
    "</body></html>"
)


class _TestSendIn(BaseModel):
    """Body of ``POST /admin/maintenance/test-send``."""

    to: EmailStr


# MT-629: in-process per-actor cooldown for the maintenance ping. Same
# shape as ``core/admin/monitoring.py::_OR_LAST_RATIO_ALERT_TS`` — a
# dict keyed on actor.id so cross-actor calls don't share the budget.
# Reset on pod restart; acceptable noise floor (rolling restart re-arms
# every actor and we have one api-worker replica today). The map is
# unbounded but bounded in practice by the ultra-admin allowlist (~3
# entries today; revisit when MT-50's HA ticket lands and a Redis-
# backed limiter replaces this in-memory dict).
_TEST_SEND_LAST_TS: dict[str, float] = {}
_TEST_SEND_COOLDOWN_S: float = 60.0


def _clear_test_send_cooldown() -> None:
    """Test helper — wipe the per-actor cooldown map between cases."""
    _TEST_SEND_LAST_TS.clear()


@router.post("/test-send")
async def test_send(
    payload: _TestSendIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, object]:
    """Bypass GoTrue and POST one ping email through Resend REST (MT-370).

    Returns:
        ``{ok, status_code, error}``. ``ok=True`` means Resend accepted
        the payload (2xx). ``ok=False`` carries the ``status_code`` and
        a redacted ``error`` snippet for operator triage.

    Raises:
        HTTPException(429): when the same actor triggered a test-send
            inside the cooldown window. The response carries
            ``Retry-After`` (seconds remaining). Audit captures the
            throttled attempt so operators see clipboard-malice in the
            paper trail. (MT-629)
        HTTPException(503): when ``RESEND_API_KEY`` is unset — the
            operator forgot to deploy the secret to the prod env.
    """
    # MT-629: per-actor cooldown gate. We check BEFORE the API-key /
    # Resend hop so a clipboard-shotgun never burns quota; the 429
    # ships a ``Retry-After`` header keyed on the cooldown remainder.
    actor_key = str(actor.id)
    now = time.monotonic()
    last = _TEST_SEND_LAST_TS.get(actor_key, 0.0)
    elapsed = now - last
    if last > 0.0 and elapsed < _TEST_SEND_COOLDOWN_S:
        retry_after = max(1, int(_TEST_SEND_COOLDOWN_S - elapsed))
        # Audit even the throttled attempt — clipboard-malice should
        # show up in the paper trail (best-effort; cooldown trumps
        # audit-write failure).
        try:
            await write_audit(
                session,
                actor_user_id=actor_key,
                actor_email=actor.email,
                action="admin.maintenance.test_send.throttled",
                target=str(payload.to),
                payload={"retry_after_s": retry_after},
            )
            await session.commit()
        except Exception:
            logger.debug("test_send.throttle.audit_failed", exc_info=True)
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"test-send cooldown active; retry in {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )
    if not settings.resend.api_key:
        # MT-370: fail loudly so the operator sees the real misconfig
        # instead of a misleading "send queued" success.
        logger.error(
            "admin.maintenance.test_send.api_key_missing actor_id=%s",
            actor.id,
        )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "RESEND_API_KEY is not configured. Set HIREEX_RESEND__API_KEY "
            "(or RESEND_API_KEY) on the API container and redeploy.",
        )
    result = await post_resend(
        settings,
        to=str(payload.to).strip().lower(),
        subject=_PING_SUBJECT,
        html=_PING_HTML,
        text_body=_PING_TEXT,
    )
    # MT-629: stamp the cooldown AFTER the Resend hop so a 5xx /
    # transport error doesn't lock the operator out of retrying. The
    # cooldown is about quota burn; if the call never hit Resend's
    # side, no quota was spent.
    if result.ok:
        _TEST_SEND_LAST_TS[actor_key] = time.monotonic()
    # MT-625: test-send burns Resend quota + leaves a delivery
    # footprint — paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="admin.maintenance.test_send",
        target=str(payload.to),
        payload={
            "ok": result.ok,
            "status_code": result.status_code,
            "error": result.error,
        },
        required=True,
    )
    await session.commit()
    logger.info(
        "admin.maintenance.test_send actor_id=%s to_h=%s status=%s ok=%s",
        actor.id,
        hash_email(str(payload.to)),
        result.status_code,
        result.ok,
    )
    return {
        "ok": result.ok,
        "status_code": result.status_code,
        "error": result.error,
    }
