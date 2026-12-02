"""Admin invitations route — pending/approve/reject/spam/revoke/delete (MT-19, MT-40).

Endpoints:

* ``GET    /admin/invitations``                 — list by status (default: pending).
* ``POST   /admin/invitations/invite``          — admin-side single-email
  invite (MT-808): upsert a ``pending`` row; optionally chain into the
  ``send_one`` flow when ``send_now=true``. Ultra-admin only.
* ``POST   /admin/invitations/bulk-invite``     — admin-side CSV upload
  (MT-808): up to 1,000 rows; optionally chain into bulk-send. Ultra-
  admin only.
* ``POST   /admin/invitations/{id}/send``       — approve + GoTrue OTP.
* ``POST   /admin/invitations/bulk-send``       — bulk variant: list of
  ids OR ``all_pending=true``. Chunks at ``Settings.admin.bulk_chunk_size``
  with ``Settings.admin.bulk_chunk_pause_seconds`` between chunks.
* ``POST   /admin/invitations/{id}/reject``     — polite-decline path.
* ``POST   /admin/invitations/{id}/spam``       — mark spam (silent).
* ``POST   /admin/invitations/{id}/revoke``     — reverse approval; removes
  email from ``approved_invitations`` (ultra-admin only).
* ``DELETE /admin/invitations/{id}``            — hard-delete a pending row
  (ultra-admin only).

Every mutation writes an ``admin_audit`` row. The bulk path commits in
chunks so a mid-flight crash (Resend 5xx, GoTrue restart) leaves the
already-approved rows persisted — the operator can replay against the
remaining pending set without double-sending.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Request,
    UploadFile,
    status,
)
import httpx
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import CurrentUser
from core.admin import (
    InvitationService,
    render_branded_email,
    send_email,
    upsert_pending_returning_id,
    write_audit,
)
from core.config import Settings, get_settings
from core.db.models import User
from core.i18n import DEFAULT_LOCALE, t as i18n_t
from core.llm.safe_log import hash_email

logger = logging.getLogger(__name__)

# Repeated 404 message — extracted to satisfy Sonar python:S1192.
_INVITATION_NOT_FOUND = "Invitation not found"

router = APIRouter(prefix="/invitations", tags=["admin", "invitations"])


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------


async def _send_gotrue_magic_link(
    settings: Settings,
    email: str,
    locale: str = DEFAULT_LOCALE,
) -> bool:
    """POST GoTrue's ``/otp`` endpoint; return ``True`` on 2xx.

    The same call shape as :mod:`api.routes.auth`; duplicated here so
    bulk-approve doesn't have to round-trip through the public auth
    route (which would re-run the rate-limiter).
    """
    cfg = settings.auth
    headers: dict[str, str] = {"x-hireex-locale": locale}
    if cfg.gotrue_anon_key:
        headers["apikey"] = cfg.gotrue_anon_key
    subject = i18n_t(locale, "invite_approved_subject")
    body_intro = i18n_t(locale, "invite_approved_body")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"{cfg.gotrue_url}/otp",
                json={
                    "email": email,
                    "create_user": True,
                    "data": {
                        "locale": locale,
                        "subject": subject,
                        "body_intro": body_intro,
                    },
                },
                headers=headers,
            )
    except httpx.HTTPError as exc:
        # MT-194: log the SHA-256 prefix of the email, not the raw value
        # — a docker-logs leak / forwarder-backup should never carry PII.
        logger.warning(
            "admin.invite.gotrue_transport_error email_h=%s err=%s",
            hash_email(email),
            exc,
        )
        return False
    return resp.status_code < 400


# ----------------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------------


# MT-609 + MT-809: closed enum of invitation list filters.
# Single-value filters mirror ``pending_invitations.status``; the two
# composite filters (``history`` / ``all``) include ``admin_audit``
# rows for hard-deleted entries so the operator can find emails to
# re-invite from one place.
#
# Composite semantics:
#   * ``history`` = rejected ∪ spam ∪ deleted-from-admin-audit.
#   * ``all``     = every status + deleted-from-admin-audit.
_InvitationStatus = Literal[
    "pending",
    "approved",
    "rejected",
    "spam",
    "revoked",
    "history",
    "all",
]

# MT-809: pagination defaults. The History view is a triage surface,
# not a real-time audit log — 100 rows fits the operator's monitor and
# keeps the UNION cheap. ``_DELETED_AUDIT_CAP`` bounds the audit half
# of the UNION so a runaway audit table cannot blow up the query.
_LIST_LIMIT_MAX: int = 500
_DELETED_AUDIT_CAP: int = 5000


@router.get("")
async def invitations_list(
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
    status: _InvitationStatus = "pending",
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """Return paginated invitations filtered by ``status``, newest first.

    MT-609: ``status`` is a closed Literal, and the call writes a
    ``list_invitations`` audit row before returning so the directory
    browse is traceable to a specific admin (mirrors ``users_list``
    in ``api/routes/admin/users.py``). The parent
    ``build_admin_router()`` already wraps ``Depends(require_admin)``;
    this route deliberately stays on the broader admin gate so junior
    admins can still triage applicants — the missing audit row was
    the real bug.

    MT-809: ``status`` accepts ``history`` (rejected ∪ spam ∪ deleted)
    and ``all`` (every status + deleted) so the operator can re-invite
    historic emails when the gate opens. Hard-deleted rows are
    surfaced via a UNION against ``admin_audit.action='delete_invite'``
    rows; their ``status`` field is the synthetic string ``"deleted"``
    and they are read-only (no row to flip — re-invite creates a fresh
    pending row from scratch).

    Args:
        session: Per-request ``AsyncSession``.
        actor: Resolved ``CurrentUser`` (admin gate already passed).
        status: Filter — see ``_InvitationStatus``.
        limit: Max rows returned (clamped to ``_LIST_LIMIT_MAX``).
        offset: Pagination offset (clamped to ``>=0``).

    Returns:
        ``{"invitations": [...], "limit": N, "offset": M}`` — the
        envelope mirrors ``users_list`` so the UI's pagination
        component can be reused without a shape branch.
    """
    safe_limit = max(1, min(int(limit), _LIST_LIMIT_MAX))
    safe_offset = max(0, int(offset))
    if status == "history":
        rows = await InvitationService.list_history(
            session,
            statuses=("rejected", "spam"),
            include_deleted=True,
            limit=safe_limit,
            offset=safe_offset,
            deleted_audit_cap=_DELETED_AUDIT_CAP,
        )
    elif status == "all":
        rows = await InvitationService.list_history(
            session,
            statuses=(
                "pending",
                "approved",
                "rejected",
                "spam",
                "revoked",
            ),
            include_deleted=True,
            limit=safe_limit,
            offset=safe_offset,
            deleted_audit_cap=_DELETED_AUDIT_CAP,
        )
    else:
        rows = await InvitationService.list_pending(
            session,
            status=status,
            limit=safe_limit,
            offset=safe_offset,
        )
    # MT-624: pass actor_email so the audit row outlives the actor row.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="list_invitations",
        target=None,
        payload={
            "filters": {"status": status},
            "result_count": len(rows),
            "limit": safe_limit,
            "offset": safe_offset,
        },
    )
    await session.commit()
    return {
        "invitations": rows,
        "limit": safe_limit,
        "offset": safe_offset,
    }


# ----------------------------------------------------------------------------
# MT-808 — admin-side invite (single + bulk CSV)
# ----------------------------------------------------------------------------


# Locale closed-set; matches ``_HEADER_SAFE_LOCALES`` in api/routes/auth.py.
# A wider literal here would let the operator stamp a row with a locale we
# do not ship UI strings for, which is then silently coerced to ``en`` by
# the email-render layer — confusing the audit trail.
_InviteLocale = Literal["en", "ru", "he"]

# Hard ceiling for one CSV upload. The Resend free tier caps at 100/day,
# but the operator may want to seed a row corpus without sending today —
# 1,000 rows accommodates that without inviting a runaway upload that
# blocks the request loop on a slow connection.
_BULK_INVITE_CAP: int = 1000

# Best-effort RFC-quick check: not full RFC 5322; just ``@`` + a dot in
# the domain part + maxlen 254 (the SMTP RFC 5321 path limit). A stricter
# check belongs at the DB layer (``citext`` already rejects nul bytes).
_EMAIL_MAXLEN: int = 254


def _normalise_email(raw: str) -> tuple[str | None, str | None]:
    """Lowercase + strip + minimal-shape validate one email.

    Args:
        raw: User-supplied email — pre-strip and pre-cast.

    Returns:
        ``(email, None)`` on success; ``(None, reason)`` on failure.
        ``reason`` is a short slug suitable for the ``errors`` payload
        in the bulk response.
    """
    if not raw:
        return (None, "empty")
    cleaned = raw.strip().lower()
    if not cleaned:
        return (None, "empty")
    if len(cleaned) > _EMAIL_MAXLEN:
        return (None, "too_long")
    if "@" not in cleaned:
        return (None, "no_at")
    local, _, domain = cleaned.partition("@")
    if not local or not domain:
        return (None, "missing_part")
    if "." not in domain:
        return (None, "no_domain_dot")
    return (cleaned, None)


def _client_ip(request: Request) -> str | None:
    """Best-effort source IP — honours ``X-Forwarded-For`` left-most hop.

    The admin invite path is itself behind the public proxy, so the
    direct ``request.client.host`` is the proxy address. We surface
    XFF-left when present so the audit trail names the operator's
    real IP, not the load balancer.
    """
    xff = request.headers.get("x-forwarded-for")
    if xff:
        head = xff.split(",", maxsplit=1)[0].strip()
        if head:
            return head
    return request.client.host if request.client else None


class _InviteIn(BaseModel):
    """Body of ``POST /admin/invitations/invite`` (MT-808)."""

    email: str = Field(min_length=3, max_length=_EMAIL_MAXLEN)
    note: str | None = Field(default=None, max_length=500)
    preferred_locale: _InviteLocale = "en"
    send_now: bool = False


@router.post("/invite", status_code=status.HTTP_200_OK)
async def invitations_admin_invite(
    payload: _InviteIn,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Admin-side invite: upsert pending row + (optionally) send magic link.

    MT-808: lets the operator add a row from the admin UI directly
    instead of waiting for the visitor to hit the preflight gate. The
    helper :func:`upsert_pending_returning_id` is reused so the
    partial-unique constraint behaviour matches the public auth path
    (one open ``pending`` row per email; subsequent calls are no-ops).

    When ``send_now=true`` the route chains into the same code path as
    ``POST /admin/invitations/{id}/send`` — :meth:`InvitationService.approve_one`
    flips the row + writes the ``approved_invitations`` row + we fire
    the GoTrue OTP. The audit shape mirrors the manual route so the
    timeline UI can group the two events by ``target``.
    """
    cleaned, reason = _normalise_email(payload.email)
    if cleaned is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"invalid_email: {reason}",
        )
    referer = request.headers.get("referer")
    user_agent = request.headers.get("user-agent")
    ip = _client_ip(request)
    row_id, row_status, inserted = await upsert_pending_returning_id(
        session,
        email=cleaned,
        referer=referer,
        ip=ip,
        user_agent=user_agent,
        note=payload.note,
        preferred_locale=payload.preferred_locale,
    )
    # MT-808: audit the create attempt regardless of insert/no-op so
    # the operator's intent is on record even when the row already
    # existed (e.g. resending after a typo — same email, second click).
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="admin_invite_create",
        target=cleaned,
        payload={
            "id": row_id,
            "inserted": inserted,
            "status": row_status,
            "preferred_locale": payload.preferred_locale,
            "send_now": payload.send_now,
        },
        required=True,
    )

    sent = False
    final_status = row_status
    if payload.send_now:
        # Reuse the existing approve+send pipeline so a future change to
        # ``send_one`` (e.g. a different magic-link provider) lands here
        # too without a duplicate code path.
        approved_email = await InvitationService.approve_one(
            session,
            invitation_id=row_id,
            actor_user_id=str(actor.id),
        )
        # ``approve_one`` returns the email even when the row was already
        # in ``approved`` state — both paths fire the GoTrue OTP, which
        # is idempotent on GoTrue's side (it dedupes by recent issuance).
        if approved_email is None:
            # Row vanished between insert and approve — concurrent delete.
            # We already wrote the create audit row, so commit and bail.
            await session.commit()
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Invitation row vanished before send",
            )
        sent = await _send_gotrue_magic_link(
            settings,
            approved_email,
            locale=payload.preferred_locale,
        )
        final_status = "approved"
        await write_audit(
            session,
            actor_user_id=str(actor.id),
            actor_email=actor.email,
            action="send_invite",
            target=approved_email,
            payload={"sent": sent, "via": "admin_invite"},
            required=True,
        )

    await session.commit()
    return {
        "id": row_id,
        "email": cleaned,
        "status": final_status,
        "sent": sent,
    }


def _parse_invite_csv(raw: bytes) -> list[tuple[int, str, str | None]]:
    """Parse a CSV upload into ``(row_number, email, note)`` triples.

    MT-808 — tolerant rules:

    * One email per row in column 1.
    * Optional column 2 = ``note``.
    * Header row auto-detected: if row 1's first cell does not contain
      ``@``, we treat row 1 as a header and skip it.
    * BOM-stripped + utf-8 with ``replace`` for malformed bytes so a
      Windows Excel export with a BOM does not 400 the whole upload.
    * Empty rows are silently skipped (operators copy-paste blanks).

    The returned ``row_number`` is 1-indexed against the original file
    so the ``errors`` payload back to the UI matches what the operator
    sees in the spreadsheet.
    """
    text_blob = raw.decode("utf-8", errors="replace").lstrip("﻿")
    reader = csv.reader(io.StringIO(text_blob))
    rows = [r for r in reader if r and any(cell.strip() for cell in r)]
    if not rows:
        return []
    # Header auto-detect: a real email always carries ``@``.
    first_cell = (rows[0][0] or "").strip()
    if "@" not in first_cell:
        rows = rows[1:]
        offset = 2  # account for the skipped header
    else:
        offset = 1
    out: list[tuple[int, str, str | None]] = []
    for idx, row in enumerate(rows):
        row_number = idx + offset
        email = (row[0] or "").strip()
        note = None
        if len(row) > 1:
            candidate = (row[1] or "").strip()
            note = candidate or None
        out.append((row_number, email, note))
    return out


@router.post("/bulk-invite", status_code=status.HTTP_200_OK)
async def invitations_admin_bulk_invite(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    actor: Annotated[User, Depends(require_ultra_admin)],
    file: Annotated[UploadFile, File(description="CSV — one email per row")],
    send_now: bool = False,
    preferred_locale: _InviteLocale = "en",
) -> dict[str, Any]:
    """Admin-side bulk invite from a CSV upload (MT-808).

    Behaviour:

    * Parse the CSV (header auto-detected); cap at ``_BULK_INVITE_CAP``
      rows, else 413.
    * For each unique email: upsert one ``pending_invitations`` row.
      An already-approved / rejected / etc. row is preserved as-is —
      the bulk path never downgrades status.
    * Audit one ``admin_invite_bulk`` row with the rollup counts so a
      reconcile job can match this upload against the row deltas.
    * When ``send_now=true``: fire :meth:`InvitationService.approve_one`
      + :func:`_send_gotrue_magic_link` for each row that is currently
      in ``pending`` status (newly inserted OR pre-existing pending),
      then audit each ``send_invite`` separately so the timeline UI
      shows one event per recipient.
    """
    raw = await file.read()
    parsed = _parse_invite_csv(raw)
    if len(parsed) > _BULK_INVITE_CAP:
        # 413 mirrors the upload-size cap convention used elsewhere
        # (api/routes/onboarding.py); the UI surfaces a row-count chip
        # so the operator can split the file before retrying.
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            f"too_many_rows: {len(parsed)} > {_BULK_INVITE_CAP}",
        )

    referer = request.headers.get("referer")
    user_agent = request.headers.get("user-agent")
    ip = _client_ip(request)

    errors: list[dict[str, Any]] = []
    seen: set[str] = set()
    inserted_count = 0
    existed_count = 0
    # Track per-row id+status so the optional send_now stage can fan out
    # without re-upserting (which would overwrite ``note`` from a typo
    # the operator just fixed in the same file).
    upserted: list[tuple[str, str, str]] = []  # (row_id, email, status)

    for row_number, raw_email, note in parsed:
        cleaned, reason = _normalise_email(raw_email)
        if cleaned is None:
            errors.append(
                {
                    "row": row_number,
                    "email": raw_email,
                    "reason": f"invalid_email:{reason}",
                }
            )
            continue
        if cleaned in seen:
            errors.append(
                {
                    "row": row_number,
                    "email": cleaned,
                    "reason": "duplicate_in_file",
                }
            )
            continue
        seen.add(cleaned)
        try:
            row_id, row_status, was_inserted = await upsert_pending_returning_id(
                session,
                email=cleaned,
                referer=referer,
                ip=ip,
                user_agent=user_agent,
                note=note,
                preferred_locale=preferred_locale,
            )
        except Exception as exc:
            errors.append(
                {
                    "row": row_number,
                    "email": cleaned,
                    "reason": f"db_error:{type(exc).__name__}",
                }
            )
            logger.warning(
                "admin.bulk_invite.row_error row=%d email_h=%s err=%s",
                row_number,
                hash_email(cleaned),
                exc,
            )
            continue
        if was_inserted:
            inserted_count += 1
        else:
            existed_count += 1
        upserted.append((row_id, cleaned, row_status))

    # MT-808: one rollup audit row per upload — cheaper to scan in the
    # admin timeline than N per-email rows. Per-email send rows still
    # land below when ``send_now=true``.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="admin_invite_bulk",
        target=None,
        payload={
            "emails_attempted": len(parsed),
            "emails_inserted": inserted_count,
            "emails_skipped_existing": existed_count,
            "errors_count": len(errors),
            "send_now": send_now,
            "preferred_locale": preferred_locale,
            "filename": file.filename,
        },
        required=True,
    )

    sent_count = 0
    if send_now and upserted:
        # Daily-cap belt-and-brace: pre-flight the eligible-pending count
        # against ``settings.admin.daily_send_cap`` so a 1k-row upload
        # cannot bypass the cap by chaining through this route. We do
        # NOT 400 here — the operator already paid the upload cost; we
        # just stop sending once the cap is reached and surface the
        # truncated count in the response.
        cap = max(0, int(settings.admin.daily_send_cap))
        sendable = [
            (row_id, email)
            for row_id, email, row_status in upserted
            if row_status == "pending"
        ]
        for row_id, email in sendable[:cap]:
            approved_email = await InvitationService.approve_one(
                session,
                invitation_id=row_id,
                actor_user_id=str(actor.id),
            )
            if approved_email is None:
                # Row vanished mid-loop; record per-row error and skip.
                errors.append(
                    {
                        "row": -1,
                        "email": email,
                        "reason": "row_missing_at_send",
                    }
                )
                continue
            ok = await _send_gotrue_magic_link(
                settings,
                approved_email,
                locale=preferred_locale,
            )
            if ok:
                sent_count += 1
            await write_audit(
                session,
                actor_user_id=str(actor.id),
                actor_email=actor.email,
                action="send_invite",
                target=approved_email,
                payload={"sent": ok, "via": "admin_bulk_invite"},
            )

    await session.commit()
    return {
        "accepted": len(parsed),
        "inserted": inserted_count,
        "already_existed": existed_count,
        "sent": sent_count,
        "errors": errors,
    }


@router.post("/{invitation_id}/send", status_code=status.HTTP_200_OK)
async def invitations_send_one(
    invitation_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    actor: CurrentUser,
) -> dict[str, Any]:
    """Approve one pending row + send the real magic-link."""
    email = await InvitationService.approve_one(
        session,
        invitation_id=invitation_id,
        actor_user_id=str(actor.id),
    )
    if email is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _INVITATION_NOT_FOUND)
    sent = await _send_gotrue_magic_link(settings, email)
    # MT-624 + MT-625: send-invite is destructive (sends email, flips
    # status to approved); paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="send_invite",
        target=email,
        payload={"sent": sent},
        required=True,
    )
    await session.commit()
    return {"status": "ok", "email": email, "sent": sent}


class _BulkSendIn(BaseModel):
    """Body of ``POST /admin/invitations/bulk-send``.

    MT-629: ``email_ids`` is unbounded at the schema layer because the
    daily cap is dynamic (``settings.admin.daily_send_cap``). The route
    enforces the cap pre-mutation so a 100k-element list cannot
    transition every pending row to ``approved`` before the 400 fires.
    """

    email_ids: list[str] = Field(default_factory=list)
    all_pending: bool = False


@router.post("/bulk-send")
async def invitations_bulk_send(
    payload: _BulkSendIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    actor: CurrentUser,
) -> dict[str, Any]:
    """Approve a batch + paced GoTrue send (Resend 100/day cap aware)."""
    # MT-629: cap the inbound payload BEFORE ``approve_many`` flips
    # rows to ``approved``. Pre-fix a 100k-element list:
    #   1. promoted 100k pending rows in one DB UPDATE batch,
    #   2. 400'd back to the client,
    #   3. left the rows in ``approved`` state so a follow-up
    #      ``all_pending=true`` would silently bypass the daily cap
    #      because they were no longer ``pending``.
    # The cap also covers the ``all_pending=true`` branch via the
    # post-resolve check below — that branch is bounded by the table
    # state, not the inbound payload, so the existing 400 is sufficient.
    cap = int(settings.admin.daily_send_cap)
    if not payload.all_pending and len(payload.email_ids) > cap:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Payload {len(payload.email_ids)} ids exceeds daily cap {cap}",
        )
    if payload.all_pending:
        approved = await InvitationService.approve_all_pending(
            session,
            actor_user_id=str(actor.id),
        )
    else:
        approved = await InvitationService.approve_many(
            session,
            invitation_ids=payload.email_ids,
            actor_user_id=str(actor.id),
        )
    if len(approved) > settings.admin.daily_send_cap:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Bulk count {len(approved)} exceeds daily cap "
            f"{settings.admin.daily_send_cap}",
        )
    chunk = max(1, int(settings.admin.bulk_chunk_size))
    pause = max(0, int(settings.admin.bulk_chunk_pause_seconds))

    results: list[dict[str, Any]] = []
    for batch_start in range(0, len(approved), chunk):
        slice_ = approved[batch_start : batch_start + chunk]
        for email in slice_:
            sent = await _send_gotrue_magic_link(settings, email)
            results.append({"email": email, "sent": sent})
            # MT-624: pass actor_email; bulk path keeps required=False
            # because dropping one row of a 100-row send must not roll
            # back the other 99 already-sent emails. Operator follows up
            # via the audit-loss alarm if any row drops.
            await write_audit(
                session,
                actor_user_id=str(actor.id),
                actor_email=actor.email,
                action="send_invite",
                target=email,
                payload={"sent": sent, "bulk": True},
            )
        # Sleep between chunks (skip the last one).
        if batch_start + chunk < len(approved) and pause > 0:
            await asyncio.sleep(pause)
    await session.commit()
    return {"status": "ok", "count": len(approved), "results": results}


class _RejectIn(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


@router.post("/{invitation_id}/reject")
async def invitations_reject_one(
    invitation_id: str,
    payload: _RejectIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
    actor: CurrentUser,
) -> dict[str, Any]:
    """Mark a row as rejected + send the polite-decline email."""
    rejected = await InvitationService.reject_one(
        session,
        invitation_id=invitation_id,
        reason=payload.reason,
        actor_user_id=str(actor.id),
    )
    if rejected is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _INVITATION_NOT_FOUND)
    email, locale = rejected
    # MT-162: enqueue onto ``email_outbox`` inside the route's
    # transaction so the audit row + outbox row land atomically. The
    # worker drains transients with exponential back-off.
    # MT-635: render the polite decline in the recipient's locale —
    # snapshot at sign-up time. ``DEFAULT_LOCALE`` is the fallback
    # only when the row predates the migration (no preferred_locale).
    # MT-636: render the polite decline in the magic-link visual shell
    # so it doesn't ship as a raw ``<pre>`` block. Subject doubles as
    # the headline; ``HireEx`` (the brand wordmark in the body's signing
    # line) is the italic terracotta accent.
    decline_subject = i18n_t(locale, "decline_polite_subject")
    decline_body = i18n_t(locale, "decline_polite_body")
    sent = await send_email(
        settings,
        to=email,
        subject=decline_subject,
        body=decline_body,
        html=render_branded_email(
            eyebrow=i18n_t(locale, "decline_polite_eyebrow"),
            headline=decline_subject,
            body=decline_body,
            accent_word="HireEx",
        ),
        session=session,
    )
    # MT-625: rejection is destructive (email body sent + status flipped) —
    # paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="reject_invite",
        target=email,
        payload={"sent": sent, "reason": payload.reason},
        required=True,
    )
    await session.commit()
    return {"status": "ok", "email": email, "sent": sent}


@router.post("/{invitation_id}/spam")
async def invitations_mark_spam(
    invitation_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
) -> dict[str, Any]:
    """Mark a row as spam (no email; silent)."""
    email = await InvitationService.mark_spam(
        session,
        invitation_id=invitation_id,
        actor_user_id=str(actor.id),
    )
    if email is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _INVITATION_NOT_FOUND)
    # MT-625: marking as spam is destructive (locks the email out) —
    # paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="spam_invite",
        target=email,
        payload={},
        required=True,
    )
    await session.commit()
    return {"status": "ok", "email": email}


@router.post("/{invitation_id}/revoke")
async def invitations_revoke_one(
    invitation_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Revoke an approved invitation (ultra-admin only).

    Flips the ``pending_invitations`` row to ``'revoked'`` and deletes
    the corresponding ``approved_invitations`` row so the email hits
    the gate again on the next login attempt.
    """
    email = await InvitationService.revoke_one(
        session,
        invitation_id=invitation_id,
        actor_user_id=str(actor.id),
    )
    if email is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Approved invitation not found",
        )
    # MT-625: revoke walks the user back through the gate — paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="revoke_invite",
        target=email,
        payload={},
        required=True,
    )
    await session.commit()
    return {"status": "ok", "email": email}


@router.delete("/{invitation_id}")
async def invitations_delete_one(
    invitation_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Hard-delete a pending invitation row (ultra-admin only).

    Only deletes rows still in ``'pending'`` status. Writes an audit
    entry before the delete so the paper trail survives even if the
    row itself is gone.
    """
    # Audit before delete — the row won't exist after the DELETE.
    result = await session.execute(
        text(
            "SELECT email FROM pending_invitations "
            "WHERE id = CAST(:rid AS uuid) AND status = 'pending'",
        ).bindparams(rid=invitation_id),
    )
    email_pre = result.scalar_one_or_none()
    if email_pre is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Pending invitation not found",
        )
    # MT-625: hard-delete; the audit row is the ONLY trace after the
    # DELETE. ``required=True`` so a missing trail rolls back the delete.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="delete_invite",
        target=email_pre,
        payload={"id": invitation_id},
        required=True,
    )
    deleted_email = await InvitationService.delete_one(
        session,
        invitation_id=invitation_id,
        actor_user_id=str(actor.id),
    )
    if deleted_email is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Pending invitation not found",
        )
    await session.commit()
    return {"status": "ok", "email": deleted_email}
