"""Resend webhook ingest (MT-631) — bounces / complaints / delivered.

Resend signs every webhook delivery with Svix-style headers:

* ``svix-id``         — opaque id, used to dedupe re-deliveries.
* ``svix-timestamp``  — unix seconds; clock-skew window is +/-5 minutes.
* ``svix-signature``  — space-separated list of ``v1,<base64sig>``;
  any one match is enough so secrets can be rotated without downtime.

The signed payload is ``{svix-id}.{svix-timestamp}.{raw_body}`` HMACed
with the Resend dashboard's per-endpoint secret (``whsec_…`` prefix is
stripped before key bytes are decoded as base64). On success the
handler:

1. Inserts ``webhook_inbox(provider='resend', event_id=svix-id)`` —
   the existing UNIQUE index makes a re-delivery a 200 no-op.
2. Maps the event:
   * ``email.bounced`` (hard)        — INSERT email_suppressions with
     ``reason='hard_bounce'``.
   * ``email.complained``            — INSERT with ``reason='complaint'``.
   * ``email.delivered``             — UPDATE email_outbox.delivered_at.
   * ``email.delivery_delayed`` (soft) — bump email_outbox.attempts /
     ``next_retry`` if a row matches by message-id; never suppresses.
3. Returns 200 with ``{"ok": true}``.

The route is mounted PUBLIC — Resend has no auth header and the HMAC
signature is the credential. We do NOT decode the body before the
signature check (timing-side-channel hygiene + asymmetric reads).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from core.config import Settings, get_settings
from core.llm.safe_log import recipient_log_ref

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])

_PROVIDER = "resend"

# Tolerated absolute clock-skew between Resend's clock and ours. Svix's
# reference impl uses 5 minutes; matching that protects against replay
# of an exfiltrated signature past the window without false-rejecting
# legitimate deliveries when the api host has a slightly drifting NTP.
_TIMESTAMP_TOLERANCE_S: int = 5 * 60


def _decode_secret(secret: str) -> bytes | None:
    """Decode a ``whsec_…`` key into raw HMAC bytes; ``None`` on failure."""
    if not secret:
        return None
    raw = secret.split("_", 1)[1] if secret.startswith("whsec_") else secret
    try:
        return base64.b64decode(raw)
    except (ValueError, base64.binascii.Error):  # type: ignore[attr-defined]
        return None


def _verify_signature(
    *,
    body: bytes,
    msg_id: str,
    timestamp: str,
    sig_header: str,
    secret: str,
) -> bool:
    """Constant-time HMAC verify against any candidate in ``sig_header``."""
    key = _decode_secret(secret)
    if key is None:
        return False
    try:
        ts_int = int(timestamp)
    except ValueError:
        return False
    now = int(time.time())
    if abs(now - ts_int) > _TIMESTAMP_TOLERANCE_S:
        return False

    signed_payload = f"{msg_id}.{timestamp}.".encode() + body
    expected = base64.b64encode(
        hmac.new(key, signed_payload, hashlib.sha256).digest(),
    ).decode("ascii")

    # The header is a space-separated list of ``v<scheme>,<sig>`` entries
    # to allow secret rotation without downtime. Accept the first match.
    for entry in sig_header.split():
        scheme_sig = entry.split(",", 1)
        if len(scheme_sig) != 2:
            continue
        scheme, candidate = scheme_sig
        if scheme.strip() != "v1":
            continue
        if hmac.compare_digest(candidate.strip(), expected):
            return True
    return False


def _email_from_payload(data: dict[str, Any]) -> str | None:
    """Resend nests the recipient under ``data.to[0]`` (string or list)."""
    to = data.get("to")
    if isinstance(to, list) and to:
        first = to[0]
        return first.lower().strip() if isinstance(first, str) else None
    if isinstance(to, str):
        return to.lower().strip()
    return None


def _bounce_is_hard(data: dict[str, Any]) -> bool:
    """Return ``True`` iff the bounce payload's ``bounce.type`` is hard.

    Resend mirrors AWS SES taxonomy: ``Permanent`` / ``Transient``.
    Older payloads may use the ``hard`` / ``soft`` shorthand. Treat
    ``Permanent`` and ``hard`` as suppress-worthy; everything else is
    a soft bounce that bumps the outbox row but does not suppress.
    """
    bounce = data.get("bounce") or {}
    btype = str(bounce.get("type") or bounce.get("bounceType") or "").lower()
    return btype in {"permanent", "hard"}


async def _store_suppression(
    session: AsyncSession,
    *,
    email: str,
    reason: str,
    source_token: str,
) -> None:
    """INSERT-OR-IGNORE the suppression row (idempotent on PK)."""
    await session.execute(
        text(
            """
            INSERT INTO email_suppressions (email, reason, source_token)
            VALUES (:email, :reason, :token)
            ON CONFLICT (email) DO NOTHING
            """,
        ),
        {
            "email": email.strip().lower(),
            "reason": reason,
            "token": source_token[:200],
        },
    )


async def _record_delivered(
    session: AsyncSession,
    *,
    email: str,
) -> None:
    """Mark the most-recent matching outbox row as delivered.

    Best-effort — a missing column / table degrades to a no-op so the
    webhook still returns 200 and Resend doesn't retry forever. The
    column ``delivered_at`` is the MT-631 addition; if a deploy hits
    this code on the un-migrated schema we just log and move on.
    """
    is_sqlite = bool(
        session.bind is not None
        and getattr(session.bind, "dialect", None) is not None
        and session.bind.dialect.name == "sqlite",
    )
    now_expr = "CURRENT_TIMESTAMP" if is_sqlite else "now()"
    try:
        await session.execute(
            text(
                f"""
                UPDATE email_outbox SET delivered_at = {now_expr}
                 WHERE id = (
                     SELECT id FROM email_outbox
                      WHERE to_email = :email
                        AND sent_at IS NOT NULL
                        AND delivered_at IS NULL
                      ORDER BY sent_at DESC
                      LIMIT 1
                 )
                """,  # noqa: S608 — static identifiers chosen by dialect.
            ),
            {"email": email.strip().lower()},
        )
    except Exception:
        logger.warning(
            "resend.webhook.delivered_update_skipped %s", recipient_log_ref(email)
        )


async def _bump_outbox_for_soft_bounce(
    session: AsyncSession,
    *,
    email: str,
) -> None:
    """Push the next retry on the most-recent matching outbox row."""
    is_sqlite = bool(
        session.bind is not None
        and getattr(session.bind, "dialect", None) is not None
        and session.bind.dialect.name == "sqlite",
    )
    # ``next_retry`` advance keeps the same shape on both engines without
    # leaking a Postgres-only INTERVAL into a sqlite test.
    next_retry_expr = (
        "datetime(CURRENT_TIMESTAMP, '+15 minutes')"
        if is_sqlite
        else "now() + INTERVAL '15 minutes'"
    )
    try:
        await session.execute(
            text(
                f"""
                UPDATE email_outbox
                   SET attempts   = attempts + 1,
                       next_retry = {next_retry_expr}
                 WHERE id = (
                     SELECT id FROM email_outbox
                      WHERE to_email = :email
                        AND sent_at IS NULL
                        AND dead_lettered_at IS NULL
                      ORDER BY created_at DESC
                      LIMIT 1
                 )
                """,  # noqa: S608 — static identifiers chosen by dialect.
            ),
            {"email": email.strip().lower()},
        )
    except Exception:
        logger.warning("resend.webhook.soft_bump_skipped %s", recipient_log_ref(email))


async def _insert_inbox(
    session: AsyncSession,
    *,
    event_id: str,
    kind: str | None,
    payload: dict[str, Any],
) -> bool:
    """``True`` iff a fresh row was inserted (i.e. not a duplicate event)."""
    is_sqlite = bool(
        session.bind is not None
        and getattr(session.bind, "dialect", None) is not None
        and session.bind.dialect.name == "sqlite",
    )
    # Postgres stores ``payload`` as JSONB; sqlite stores TEXT. Cast on
    # PG so a string param doesn't trip ``column "payload" is of type
    # jsonb but expression is of type text``. RETURNING isn't supported
    # on sqlite < 3.35 (and CAST … AS JSONB is meaningless there) so we
    # fall through to a SELECT-after-INSERT to detect duplicates.
    if is_sqlite:
        # sqlite path — INSERT OR IGNORE then read changes() to see if a
        # row landed. Keeps the dedup contract identical to PG.
        before = (
            await session.execute(
                text(
                    "SELECT 1 FROM webhook_inbox WHERE provider = :p AND event_id = :e",
                ),
                {"p": _PROVIDER, "e": event_id[:200]},
            )
        ).first()
        if before is not None:
            return False
        await session.execute(
            text(
                "INSERT INTO webhook_inbox "
                " (provider, event_id, kind, payload) "
                "VALUES (:p, :e, :k, :pl)",
            ),
            {
                "p": _PROVIDER,
                "e": event_id[:200],
                "k": (kind or "")[:200] or None,
                "pl": json.dumps(payload),
            },
        )
        return True
    res = await session.execute(
        text(
            """
            INSERT INTO webhook_inbox (provider, event_id, kind, payload)
            VALUES (:p, :e, :k, CAST(:pl AS JSONB))
            ON CONFLICT (provider, event_id) DO NOTHING
            RETURNING id
            """,
        ),
        {
            "p": _PROVIDER,
            "e": event_id[:200],
            "k": (kind or "")[:200] or None,
            "pl": json.dumps(payload),
        },
    )
    return res.first() is not None


async def _handle_event(
    session: AsyncSession,
    *,
    event_type: str,
    data: dict[str, Any],
    event_id: str,
) -> None:
    """Dispatch one Resend event to the right side-effect."""
    email = _email_from_payload(data)
    if not email:
        logger.info(
            "resend.webhook.no_email type=%s event_id=%s",
            event_type,
            event_id,
        )
        return

    if event_type == "email.bounced":
        if _bounce_is_hard(data):
            await _store_suppression(
                session,
                email=email,
                reason="hard_bounce",
                source_token=event_id,
            )
            logger.info("resend.webhook.hard_bounce %s", recipient_log_ref(email))
        else:
            await _bump_outbox_for_soft_bounce(session, email=email)
            logger.info("resend.webhook.soft_bounce %s", recipient_log_ref(email))
    elif event_type == "email.complained":
        await _store_suppression(
            session,
            email=email,
            reason="complaint",
            source_token=event_id,
        )
        logger.info("resend.webhook.complaint %s", recipient_log_ref(email))
    elif event_type == "email.delivery_delayed":
        await _bump_outbox_for_soft_bounce(session, email=email)
        logger.info("resend.webhook.delayed %s", recipient_log_ref(email))
    elif event_type == "email.delivered":
        await _record_delivered(session, email=email)
    else:
        logger.info("resend.webhook.ignored type=%s", event_type)


@router.post("/resend", status_code=status.HTTP_200_OK)
async def resend_webhook(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Ingest one Resend delivery event (MT-631).

    Returns a JSON envelope so a curl-based smoke test sees something
    actionable. The response code is always 200 unless the signature
    fails (401) or the secret is unconfigured (503) — Resend's retry
    policy treats any non-2xx as "deliver again later" and we don't
    want a malformed inbound event to retry forever.
    """
    secret = settings.resend.webhook_secret
    if not secret:
        # MT-631: refusing to ingest unsigned events is safer than
        # treating an unsigned bounce as authoritative and suppressing
        # a real user. 503 here triggers Resend's retry; the operator
        # has time to drop the secret in.
        logger.error("resend.webhook.secret_missing")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Resend webhook secret not configured.",
        )

    body = await request.body()
    msg_id = request.headers.get("svix-id") or ""
    ts = request.headers.get("svix-timestamp") or ""
    sig = request.headers.get("svix-signature") or ""
    if not (msg_id and ts and sig):
        logger.warning("resend.webhook.missing_headers")
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "missing_signature_headers",
        )

    if not _verify_signature(
        body=body,
        msg_id=msg_id,
        timestamp=ts,
        sig_header=sig,
        secret=secret,
    ):
        logger.warning("resend.webhook.bad_signature")
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "invalid_signature",
        )

    try:
        payload: dict[str, Any] = json.loads(body or b"{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "invalid_json",
        ) from exc

    event_type = str(payload.get("type") or "").strip()
    data = payload.get("data") or {}
    if not isinstance(data, dict):
        data = {}

    inserted = await _insert_inbox(
        session,
        event_id=msg_id,
        kind=event_type,
        payload=payload,
    )
    if not inserted:
        # Re-delivery — already processed. Acknowledge and move on.
        await session.commit()
        logger.info("resend.webhook.duplicate event_id=%s", msg_id)
        return {"ok": True, "deduped": True}

    await _handle_event(
        session,
        event_type=event_type,
        data=data if isinstance(data, dict) else {},
        event_id=msg_id,
    )
    await session.commit()
    return {"ok": True, "type": event_type, "event_id": msg_id}


__all__ = ("router",)
