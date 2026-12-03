"""Invitation lifecycle helpers (MT-19, MT-40).

The preflight gate pours visitor emails into ``pending_invitations``;
the operator approves them via the admin console which:

1. Marks the row ``status = 'approved'`` + stamps ``approved_at`` /
   ``approved_by``.
2. Inserts an ``approved_invitations`` row keyed by email so the next
   ``POST /auth/login`` skips the gate.
3. Triggers the real GoTrue magic-link send (route layer owns the
   HTTP call; this module returns a list of approved emails for the
   route to fan out over).

MT-40 adds two reverse edges:

* ``revoke_one`` — flips ``approved → revoked`` AND deletes the
  ``approved_invitations`` row so the email hits the gate again.
* ``delete_one`` — hard-deletes a ``pending`` row for typos / spam
  cleanup. The audit row is written by the route layer before this call.

All helpers are safe to call inside one transaction. The route layer
calls ``await session.commit()`` once after the bulk loop, so a
crashing send leaves the DB consistent (no half-approved rows).
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


class InvitationError(Exception):
    """Raised when an invitation row cannot be transitioned."""


async def upsert_pending(
    session: AsyncSession,
    *,
    email: str,
    referer: str | None,
    ip: str | None,
    user_agent: str | None,
    note: str | None = None,
    preferred_locale: str | None = None,
) -> bool:
    """Insert a pending row for ``email`` unless an open or approved one exists.

    The partial-unique index ``uq_pending_invitations_email_open``
    blocks two ``status='pending'`` rows for the same email; this
    helper turns that into a friendly idempotent UPSERT. An approved
    email keeps its approved row (MT-808).

    Args:
        session: Per-request ``AsyncSession`` — caller commits.
        email: Lower-cased email — caller normalises.
        referer: ``Referer`` header value (or ``None``).
        ip: Source IP (or ``None``).
        user_agent: ``User-Agent`` header value.
        note: Optional operator-provided note (unused by the gate;
            populated by future "request access" form variants).
        preferred_locale: MT-635 — locale snapshot from the visitor's
            ``hireex-locale`` cookie or ``Accept-Language`` chain at
            sign-up time, so the polite-decline email can render in
            the recipient's language. ``None`` defaults to ``"en"``
            server-side.

    Returns:
        ``True`` if a new pending row was created, ``False`` if a
        pending row already existed (insert was a no-op).
    """
    # ``:ip::inet`` cast — asyncpg sends bind values as varchar, and
    # Postgres' ``inet`` column refuses an implicit varchar→inet coercion
    # on INSERT. Verified 2026-04-25 against ``user@example.com``: the
    # preflight branch 500'd with ``DatatypeMismatchError: column "ip" is
    # of type inet but expression is of type character varying``. The
    # explicit cast makes asyncpg send the bind as text and lets Postgres
    # parse it into ``inet`` server-side.
    # The partial index only covers ``pending`` rows, so an approved email
    # would get a second, pending row (and the admin invite would report
    # it as pending). Skip the INSERT when an approved row exists; a
    # rejected / spam / revoked email still opens a new pending row.
    result = await session.execute(
        text(
            "INSERT INTO pending_invitations "
            "(email, referer, ip, user_agent, note, preferred_locale) "
            "SELECT :email, :referer, CAST(:ip AS inet), :ua, :note, "
            "       COALESCE(:locale, 'en') "
            "WHERE NOT EXISTS ("
            "    SELECT 1 FROM pending_invitations "
            "     WHERE email = :email AND status = 'approved'"
            ") "
            "ON CONFLICT (email) WHERE status = 'pending' DO NOTHING "
            "RETURNING id",
        ).bindparams(
            email=email,
            referer=referer,
            ip=ip,
            ua=user_agent,
            note=note,
            locale=preferred_locale,
        ),
    )
    row = result.scalar_one_or_none()
    return row is not None


async def upsert_pending_returning_id(
    session: AsyncSession,
    *,
    email: str,
    referer: str | None,
    ip: str | None,
    user_agent: str | None,
    note: str | None = None,
    preferred_locale: str | None = None,
) -> tuple[str, str, bool]:
    """Thin wrapper around :func:`upsert_pending` that returns row id+status.

    MT-808: the admin-side ``POST /admin/invitations/invite`` endpoint
    needs the row id (to optionally chain into ``send_one``) AND the
    current status (so a bulk upload can preserve an already-approved
    row instead of rolling it back to ``pending``). The base
    :func:`upsert_pending` only returns a "did we insert?" bool because
    that's all the auth-route preflight branch needs.

    Args:
        session: Per-request ``AsyncSession`` — caller commits.
        email: Lower-cased + stripped email — caller normalises.
        referer: ``Referer`` header value (or ``None``).
        ip: Source IP (or ``None``).
        user_agent: ``User-Agent`` header value (or ``None``).
        note: Optional operator-provided note.
        preferred_locale: Recipient locale snapshot (``en``/``ru``/``he``).

    Returns:
        ``(row_id, status, inserted)`` — ``row_id`` is the UUID string
        of the (existing or newly inserted) ``pending_invitations`` row;
        ``status`` is its current value (``pending``, ``approved``, …);
        ``inserted`` is ``True`` only when a new row was created.
    """
    inserted = await upsert_pending(
        session,
        email=email,
        referer=referer,
        ip=ip,
        user_agent=user_agent,
        note=note,
        preferred_locale=preferred_locale,
    )
    # The base helper's INSERT ... ON CONFLICT (email) WHERE status =
    # 'pending' DO NOTHING does not RETURN the conflicted row, so on
    # ``inserted=False`` we need a follow-up SELECT to fetch the id
    # AND the current status (which may be ``approved`` / ``rejected`` /
    # ``spam`` / ``revoked`` for a previously-handled email).
    row = await session.execute(
        text(
            "SELECT id, status FROM pending_invitations "
            "WHERE email = :email "
            "ORDER BY requested_at DESC LIMIT 1",
        ).bindparams(email=email),
    )
    found = row.first()
    if found is None:
        # Defensive: the INSERT just succeeded (or a pre-existing row
        # was guaranteed to match), so this branch implies the row was
        # deleted concurrently. Surface a clear error instead of a
        # cryptic ``None`` downstream.
        raise InvitationError(
            f"pending_invitations row vanished for email={email!r}",
        )
    row_id_raw, status = found[0], found[1]
    # ``str(UUID)`` and ``str(str)`` both yield the canonical form we
    # need; no per-type branch necessary (Sonar S3923).
    row_id = str(row_id_raw)
    return (row_id, str(status), inserted)


async def is_email_approved(session: AsyncSession, email: str) -> bool:
    """Return ``True`` if ``email`` is in the ``approved_invitations`` table.

    Args:
        session: Per-request ``AsyncSession``.
        email: Lower-cased email — caller normalises.

    Returns:
        ``True`` if a row exists, else ``False``.
    """
    from core.db.rls import pg_admin_rls_scope

    async with pg_admin_rls_scope(session):
        result = await session.execute(
            text(
                "SELECT 1 FROM approved_invitations WHERE email = :email LIMIT 1",
            ).bindparams(email=email),
        )
        return result.scalar_one_or_none() is not None


class InvitationService:
    """Mutating helpers for the admin invitations tab.

    Methods take an ``AsyncSession`` and the actor UUID; the caller
    commits once at the end. The service does NOT call GoTrue directly
    — the route layer does, after this service returns the list of
    emails that transitioned. Decoupling lets us swap GoTrue for a
    different magic-link provider without touching the row logic.
    """

    @staticmethod
    async def list_pending(
        session: AsyncSession,
        *,
        status: str = "pending",
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Return up to ``limit`` rows matching ``status``, newest first.

        Args:
            session: Per-request ``AsyncSession`` — caller commits.
            status: Filter value — any valid ``pending_invitations.status``
                value (``pending``, ``approved``, ``rejected``, ``spam``,
                ``revoked``). Defaults to ``'pending'`` to preserve the
                existing behaviour for callers that don't pass it.
            limit: Maximum rows returned (default 100).
            offset: Pagination offset (MT-809). Default 0 keeps the
                existing single-page semantics.

        Returns:
            List of row dicts with ``id`` and ``requested_at`` coerced
            to strings for JSON serialisation.
        """
        result = await session.execute(
            text(
                "SELECT id, email, status, requested_at, referer, "
                "ip::text AS ip, user_agent, note "
                "FROM pending_invitations "
                "WHERE status = :status "
                "ORDER BY requested_at DESC "
                "LIMIT :lim OFFSET :ofs",
            ).bindparams(status=status, lim=limit, ofs=offset),
        )
        out: list[dict[str, Any]] = []
        for row in result.mappings().all():
            d = dict(row)
            if isinstance(d.get("id"), UUID):
                d["id"] = str(d["id"])
            if d.get("requested_at") is not None:
                d["requested_at"] = d["requested_at"].isoformat()
            out.append(d)
        return out

    @staticmethod
    async def list_history(
        session: AsyncSession,
        *,
        statuses: tuple[str, ...] = ("rejected", "spam"),
        include_deleted: bool = True,
        limit: int = 100,
        offset: int = 0,
        deleted_audit_cap: int = 5000,
    ) -> list[dict[str, Any]]:
        """List archived rows: ``pending_invitations`` ∪ deleted-audit (MT-809).

        The "History" tab on the admin invitations surface needs to show
        every email the operator ever rejected, marked as spam, OR
        hard-deleted — so they can be re-invited when the gate opens to
        the next cohort.

        Hard-deleted rows live ONLY in ``admin_audit`` (the
        ``pending_invitations`` row was DELETEd by the route's
        ``delete_invite`` action). We therefore UNION the live archived
        rows with a synthesised view of the audit log:

        * ``status='deleted'`` — synthetic, indicates the row no longer
          exists in ``pending_invitations``; the operator cannot
          un-delete (read-only marker), only re-invite.
        * ``id`` — extracted from ``payload->>'id'`` when present, else
          ``NULL``; the UI uses the email as the stable key for History
          rows since the row id may be missing.
        * ``requested_at`` — falls back to the audit row's ``ts``.
        * The deleted union is capped at ``deleted_audit_cap`` (default
          5,000) so even on a heavily-spammed deploy this stays a
          single index range scan.

        Args:
            session: Per-request ``AsyncSession``.
            statuses: ``pending_invitations.status`` values to include
                from the live table. Default
                ``("rejected", "spam")`` matches the History pill
                (rejected ∪ spam ∪ deleted).
            include_deleted: When ``True``, UNION in the
                ``admin_audit`` rows for ``action='delete_invite'``.
                When ``False``, the call degrades to a plain status
                filter against ``pending_invitations`` (used by the
                ``all`` filter, which separately enumerates statuses).
            limit: Maximum rows returned (default 100).
            offset: Pagination offset.
            deleted_audit_cap: Bound for the audit half of the UNION
                so a runaway audit table cannot blow up the query.

        Returns:
            List of row dicts in the same shape as
            :meth:`list_pending`, with ``status='deleted'`` /
            synthetic ``id`` for audit-only rows.
        """
        # Build the IN-list dynamically — sqlalchemy ``text`` does not
        # interpolate tuples for us, and we want a closed-set query plan
        # so a typo cannot widen the filter.
        if not statuses:
            # Empty statuses + include_deleted=True -> deleted-only path.
            live_sql = (
                "SELECT NULL::uuid AS id, NULL::text AS email, "
                "NULL::text AS status, NULL::timestamptz AS requested_at, "
                "NULL::text AS referer, NULL::text AS ip, "
                "NULL::text AS user_agent, NULL::text AS note WHERE FALSE"
            )
            live_params: dict[str, Any] = {}
        else:
            placeholders = ", ".join(f":s{i}" for i in range(len(statuses)))
            live_sql = (
                "SELECT id, email, status, requested_at, referer, "
                "ip::text AS ip, user_agent, note "
                "FROM pending_invitations "
                f"WHERE status IN ({placeholders})"
            )
            live_params = {f"s{i}": s for i, s in enumerate(statuses)}

        if include_deleted:
            # ``admin_audit`` shape: id, actor_user_id, action, target,
            # payload, created_at, actor_email. The MT-809 author
            # mistakenly used ``ts`` here (likely from migration 0011's
            # original draft column name); prod schema uses
            # ``created_at`` and the SELECT 500'd on every history /
            # all-status read. Patched to ``created_at``.
            # The ``delete_invite`` action's target IS the email; the
            # row id (when present) lives at ``payload->>'id'``.
            audit_sql = (
                "SELECT "
                "  CASE WHEN payload->>'id' IS NOT NULL "
                "       THEN (payload->>'id')::uuid ELSE NULL::uuid END AS id, "
                "  target AS email, "
                "  'deleted'::text AS status, "
                "  created_at AS requested_at, "
                "  NULL::text AS referer, "
                "  NULL::text AS ip, "
                "  NULL::text AS user_agent, "
                "  NULL::text AS note "
                "FROM admin_audit "
                "WHERE action = 'delete_invite' "
                "  AND target IS NOT NULL "
                "ORDER BY created_at DESC "
                "LIMIT :audit_cap"
            )
            sql = (
                f"SELECT * FROM ("
                f"  ({live_sql}) "
                f"  UNION ALL "
                f"  ({audit_sql}) "
                f") combined "
                f"ORDER BY requested_at DESC "
                f"LIMIT :lim OFFSET :ofs"
            )
            params = {
                **live_params,
                "audit_cap": deleted_audit_cap,
                "lim": limit,
                "ofs": offset,
            }
        else:
            sql = f"{live_sql} ORDER BY requested_at DESC LIMIT :lim OFFSET :ofs"
            params = {**live_params, "lim": limit, "ofs": offset}

        result = await session.execute(text(sql).bindparams(**params))
        out: list[dict[str, Any]] = []
        for row in result.mappings().all():
            d = dict(row)
            if isinstance(d.get("id"), UUID):
                d["id"] = str(d["id"])
            if d.get("requested_at") is not None:
                d["requested_at"] = d["requested_at"].isoformat()
            out.append(d)
        return out

    @staticmethod
    async def approve_one(
        session: AsyncSession,
        *,
        invitation_id: str,
        actor_user_id: str | None,
    ) -> str | None:
        """Approve one pending row by id. Returns the email or ``None``.

        Idempotent for ``approved`` rows (re-fires the magic link).
        MT-903: revoked / rejected / spam / deleted rows are NOT
        re-approvable; the helper returns ``None`` and the route
        layer surfaces a 409 so the admin UI re-fetches fresh state.
        """
        result = await session.execute(
            text(
                "UPDATE pending_invitations "
                "SET status = 'approved', "
                "    approved_at = now(), "
                "    approved_by = CAST(:actor AS uuid) "
                "WHERE id = CAST(:rid AS uuid) AND status = 'pending' "
                "RETURNING email",
            ).bindparams(rid=invitation_id, actor=actor_user_id),
        )
        email = result.scalar_one_or_none()
        if email is None:
            # MT-903: tighten the idempotency branch — fetch BOTH the
            # email AND the current status so a revoked / rejected /
            # spam row cannot silently re-arm ``approved_invitations``.
            # Only ``approved`` falls through to the re-fire-magic-link
            # path; everything else returns None and the route 409s.
            existing = await session.execute(
                text(
                    "SELECT email, status FROM pending_invitations "
                    "WHERE id = CAST(:rid AS uuid)",
                ).bindparams(rid=invitation_id),
            )
            row = existing.first()
            if row is None:
                return None
            email, status = str(row[0]), str(row[1] or "")
            if status != "approved":
                logger.warning(
                    "invitations.approve_one.non_pending_blocked rid=%s status=%s",
                    invitation_id, status,
                )
                return None
        await session.execute(
            text(
                "INSERT INTO approved_invitations "
                "(email, approved_at, approved_by) "
                "VALUES (:email, now(), CAST(:actor AS uuid)) "
                "ON CONFLICT (email) DO UPDATE SET "
                "    approved_at = EXCLUDED.approved_at, "
                "    approved_by = EXCLUDED.approved_by",
            ).bindparams(email=email, actor=actor_user_id),
        )
        return email

    @staticmethod
    async def approve_many(
        session: AsyncSession,
        *,
        invitation_ids: list[str],
        actor_user_id: str | None,
    ) -> list[str]:
        """Approve a batch of pending rows; returns the approved emails."""
        out: list[str] = []
        for rid in invitation_ids:
            email = await InvitationService.approve_one(
                session,
                invitation_id=rid,
                actor_user_id=actor_user_id,
            )
            if email is not None:
                out.append(email)
        return out

    @staticmethod
    async def approve_all_pending(
        session: AsyncSession,
        *,
        actor_user_id: str | None,
    ) -> list[str]:
        """Approve every open pending row; returns the approved emails."""
        ids = await session.execute(
            text(
                "SELECT id FROM pending_invitations "
                "WHERE status = 'pending' "
                "ORDER BY requested_at ASC",
            ),
        )
        id_list = [str(r) for r in ids.scalars().all()]
        return await InvitationService.approve_many(
            session,
            invitation_ids=id_list,
            actor_user_id=actor_user_id,
        )

    @staticmethod
    async def reject_one(
        session: AsyncSession,
        *,
        invitation_id: str,
        reason: str | None,
        actor_user_id: str | None,
    ) -> tuple[str, str] | None:
        """Mark a pending row as rejected; returns ``(email, locale)``.

        MT-635: returns a tuple instead of just the email so the
        caller can render the polite-decline body in the recipient's
        locale (snapshot at sign-up). ``None`` on a 404 / non-pending
        row.
        """
        result = await session.execute(
            text(
                "UPDATE pending_invitations "
                "SET status = 'rejected', "
                "    rejected_at = now(), "
                "    rejected_reason = :reason "
                "WHERE id = CAST(:rid AS uuid) AND status = 'pending' "
                "RETURNING email, COALESCE(preferred_locale, 'en') AS locale",
            ).bindparams(rid=invitation_id, reason=reason),
        )
        del actor_user_id  # actor lives on the audit row, not the invite
        row = result.first()
        if row is None:
            return None
        return (str(row[0]), str(row[1] or "en"))

    @staticmethod
    async def mark_spam(
        session: AsyncSession,
        *,
        invitation_id: str,
        actor_user_id: str | None,
    ) -> str | None:
        """Mark a pending row as spam; returns the email."""
        del actor_user_id
        result = await session.execute(
            text(
                "UPDATE pending_invitations "
                "SET status = 'spam', "
                "    rejected_at = now(), "
                "    rejected_reason = 'spam' "
                "WHERE id = CAST(:rid AS uuid) AND status = 'pending' "
                "RETURNING email",
            ).bindparams(rid=invitation_id),
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def revoke_one(
        session: AsyncSession,
        *,
        invitation_id: str,
        actor_user_id: str | None,
    ) -> str | None:
        """Revoke an approved invitation (approved → revoked).

        Flips ``status`` to ``'revoked'`` and removes the row from
        ``approved_invitations`` so the email hits the gate on the next
        login attempt. The ``pending_invitations`` audit trail is preserved.

        Args:
            session: Per-request ``AsyncSession`` — caller commits.
            invitation_id: UUID of the ``pending_invitations`` row.
            actor_user_id: UUID of the acting admin (audit trail).

        Returns:
            The email that was revoked, or ``None`` if the row was not
            found in ``approved`` status.
        """
        del actor_user_id
        result = await session.execute(
            text(
                "UPDATE pending_invitations "
                "SET status = 'revoked', "
                "    rejected_at = now(), "
                "    rejected_reason = 'revoked by admin' "
                "WHERE id = CAST(:rid AS uuid) AND status = 'approved' "
                "RETURNING email",
            ).bindparams(rid=invitation_id),
        )
        email = result.scalar_one_or_none()
        if email is None:
            return None
        await session.execute(
            text(
                "DELETE FROM approved_invitations WHERE email = :email",
            ).bindparams(email=email),
        )
        return email

    @staticmethod
    async def delete_one(
        session: AsyncSession,
        *,
        invitation_id: str,
        actor_user_id: str | None,
    ) -> str | None:
        """Hard-delete a pending row (typo / spam cleanup).

        Only deletes rows that are still in ``'pending'`` status.
        The audit row is written by the route layer before this call.

        Args:
            session: Per-request ``AsyncSession`` — caller commits.
            invitation_id: UUID of the ``pending_invitations`` row.
            actor_user_id: UUID of the acting admin (unused here;
                audit is the route layer's responsibility).

        Returns:
            The email of the deleted row, or ``None`` if the row was
            not found or was not pending.
        """
        del actor_user_id
        result = await session.execute(
            text(
                "DELETE FROM pending_invitations "
                "WHERE id = CAST(:rid AS uuid) AND status = 'pending' "
                "RETURNING email",
            ).bindparams(rid=invitation_id),
        )
        return result.scalar_one_or_none()
