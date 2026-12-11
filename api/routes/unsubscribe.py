"""RFC 8058 one-click unsubscribe endpoint (MT-160 / MT-630).

Handles BOTH the GET (link tap from the email client) and the POST
(``List-Unsubscribe-Post: List-Unsubscribe=One-Click`` requirement
Gmail/Yahoo enforce since Feb 2024).

* GET — **non-mutating**. Renders a confirmation page with a one-click
  form that POSTs the same token. Apple Mail Privacy, Gmail's image
  proxy, M365 SafeLinks, Mimecast, Proofpoint and Outlook ATP all
  prefetch GET URLs from inboxes — if GET unsubscribed, every paying
  user behind a corporate gateway would silently churn (MT-630).
* POST — **mutating**. Verifies the token, INSERTs an
  ``email_suppressions`` row (idempotent on PK), returns
  ``204 No Content``. This is the path Gmail's bulk-sender check
  exercises and it is the only path that should ever flip suppression.

Mounted PUBLIC (no auth gate) — the recipient does not have a session
and the token *is* the credential. Replays are intentional: flipping
the suppression bit twice is a no-op, but the URL must remain valid for
the lifetime of every mail it ever saw.
"""

from __future__ import annotations

import html
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from core.admin.unsubscribe_token import verify_unsubscribe_token
from core.config import Settings, get_settings
from core.llm.safe_log import hash_email

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["unsubscribe"])


async def _store_suppression(
    session: AsyncSession,
    *,
    email: str,
    token: str,
) -> None:
    """INSERT-OR-IGNORE the suppression row; commit the transaction."""
    await session.execute(
        text(
            """
            INSERT INTO email_suppressions (email, reason, source_token)
            VALUES (:email, 'unsubscribe', :token)
            ON CONFLICT (email) DO NOTHING
            """,
        ),
        {"email": email.strip().lower(), "token": token[:200]},
    )
    await session.commit()


def _verify_or_400(token: str, settings: Settings) -> str:
    """Verify the unsubscribe token, raise 400 on any failure.

    Returns:
        The lower-cased email on success.

    Raises:
        :class:`HTTPException`: ``400`` on a malformed / expired token —
            no enumeration of valid emails leaks back to the caller.
    """
    email = verify_unsubscribe_token(token, settings.auth.jwt_secret)
    if not email:
        # Generic 400 on any verification failure — never differentiate
        # "bad signature" vs "expired" so a bot scraper cannot probe
        # whether a leaked token was once valid.
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Invalid or expired unsubscribe link.",
        )
    return email


async def _do_unsubscribe(
    *,
    token: str,
    session: AsyncSession,
    settings: Settings,
) -> str:
    """Verify the token + flip the suppression row.

    POST-only path. Callers must guarantee they are in a mutating
    context — the GET handler MUST NOT reach this function (MT-630).
    """
    email = _verify_or_400(token, settings)
    try:
        await _store_suppression(session, email=email, token=token)
    except Exception:
        logger.warning("unsubscribe.store_failed")
    logger.info("unsubscribe.processed email_h=%s", hash_email(email))
    return email


@router.get("/unsubscribe", status_code=status.HTTP_200_OK)
async def unsubscribe_get(
    t: str,
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    """Render a confirmation page with a one-click POST form.

    MT-630: this handler MUST NOT mutate any state. Mail clients
    (Apple Mail Privacy Protection, Gmail image proxy, M365 SafeLinks,
    Mimecast, Proofpoint, Outlook ATP, WhatsApp link previews) all
    prefetch GETs without the user clicking. A mutating GET silently
    unsubscribed paying users behind every corporate inbox gateway.

    The token is verified up front so a bad / expired link 400s without
    ever rendering the form. The page contains a single ``<form
    method=POST action=/api/unsubscribe?t=...>`` that the recipient
    submits to actually flip suppression.
    """
    email = _verify_or_400(t, settings)
    safe_email = html.escape(email)
    safe_token = html.escape(t)
    body = (
        "<!doctype html><html lang='en'><head>"
        "<meta charset='utf-8'>"
        "<title>Confirm unsubscribe — HireEx</title></head>"
        "<body style='font-family:-apple-system,system-ui,sans-serif;"
        "background:#F4EEE2;color:#1A1613;padding:48px 24px;text-align:center;'>"
        "<h1 style='font-weight:500;'>Unsubscribe from HireEx?</h1>"
        f"<p>Click the button below to stop sending mail to <strong>{safe_email}</strong>.</p>"
        f"<form method='POST' action='/api/unsubscribe?t={safe_token}'>"
        "<button type='submit' "
        "style='background:#1A1613;color:#F4EEE2;border:0;border-radius:8px;"
        "padding:14px 32px;font-size:16px;cursor:pointer;'>Confirm unsubscribe</button>"
        "</form>"
        "<p style='color:#5A4F45;font-size:14px;margin-top:32px;'>"
        "Changed your mind? Just close this tab — no action will be taken.</p>"
        "</body></html>"
    )
    return Response(
        content=body,
        media_type="text/html; charset=utf-8",
        headers={
            # MT-630: defence-in-depth. ``Cache-Control: no-store`` keeps
            # the page out of any CDN; ``Vary: User-Agent`` stops a
            # shared cache from collapsing two visitors' confirmation
            # pages onto one cached entry.
            "Cache-Control": "no-store",
            "X-Robots-Tag": "noindex, nofollow",
            "Vary": "User-Agent",
        },
    )


@router.post("/unsubscribe", status_code=status.HTTP_204_NO_CONTENT)
async def unsubscribe_post(
    t: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    """Bulk-sender one-click unsubscribe POST (RFC 8058).

    Returns ``204`` per the spec — Gmail / Yahoo require the body to be
    empty and the response to complete within 10 minutes without further
    interaction. Idempotent — the underlying INSERT swallows duplicates.
    """
    await _do_unsubscribe(token=t, session=session, settings=settings)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


__all__ = ("router",)
