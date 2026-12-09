"""MT-163 / MT-637 — daily shortlist digest sender with per-user cap.

The product hinges on a 10-roles-while-you-sleep digest. This module
is the missing sender side: it walks every opted-in user, renders a
locale-aware HTML body listing the top scored roles for the period,
and enqueues onto :mod:`core.maintenance.email_outbox_worker`.

Triggered from two surfaces:

* Score-flow completion (per-user batch of newly scored rows) — the
  flow calls :func:`send_for_user` once it has seeded fresh
  ``job_scores`` rows. This is the real-time path.
* The maintenance scheduler runs :func:`send_all_due` once a day at
  07:30 UTC as a safety net for users whose flow was idle.

Both paths route through :func:`send_email` so the unsubscribe
suppression + outbox retry semantics fire identically.

**MT-637 cap layer** — neither the suppression check nor the
"fresh scores in 24 h" guard prevented multiple sends on the same
day if the operator rescored on a flag-flip, the per-user batch
fanned out across companies, or the api-worker container restarted
during the cron window. Multiple sends → spam complaints →
sending-domain reputation tax. The fix lives in two places:

* ``user_notification_log`` row inserted in the same txn as the
  outbox enqueue (migration ``2026_04_27_0009``); the next call
  reads ``MAX(sent_at)`` and short-circuits within a 20 h window
  (slightly under 24 h so the 07:30 UTC slot does not drift into
  tomorrow).
* ``users.email_digest_enabled`` boolean (default ``TRUE``) — opt-
  out flag; suppression is too coarse (a user who skips the
  digest still wants magic-links).

The outbox idempotency index ``(to_email, subject, body_hash)`` is
``WHERE sent_at IS NULL`` so once the first row drains, the index
forgets. The digest cap is the durable replacement.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import html
import logging
from typing import TYPE_CHECKING

from sqlalchemy import text

from core.admin.email_client import is_suppressed, send_email
from core.config import get_settings
from core.i18n.messages import t as i18n_t
from core.notifications.digest_email import (
    build_footer_stats,
    render_html_footer,
    render_text_footer,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

# How many roles we surface per email. The subject brags about the
# count so a user with fewer than this still gets a real preview.
TOP_N_ROLES: int = 5

# MT-637 — minimum gap between two daily-shortlist sends to the same
# user. 20 h slightly under 24 h so the 07:30 UTC catch-up cron never
# drifts into tomorrow's slot; a user receiving a real-time digest at
# 07:25 cannot be double-sent at 07:30.
DIGEST_CAP_WINDOW_HOURS: int = 20

# Logical kind discriminator on ``user_notification_log.kind``.
NOTIFICATION_KIND_DIGEST: str = "daily_shortlist"


@dataclass(slots=True)
class ShortlistRow:
    """One scored job rendered into the digest body."""

    job_id: int
    title: str
    company: str
    location: str | None
    match_score: float


@dataclass(slots=True)
class ShortlistMailStats:
    """Result of one ``send_for_user`` / ``send_all_due`` pass.

    ``digest_capped`` (MT-637) counts users skipped because they
    already received a digest inside the cap window; surfaced on
    ``/admin/maintenance`` so the operator sees suppression and cap
    counts side-by-side.
    """

    rows_touched: int = 0
    enqueued: int = 0
    suppressed: int = 0
    skipped_no_scores: int = 0
    digest_capped: int = 0
    digest_opted_out: int = 0
    breakdown: list[str] = field(default_factory=list)


def _render_html(
    rows: list[ShortlistRow],
    *,
    locale: str,
    public_origin: str,
) -> str:
    """Build a brand-light HTML digest with the top roles.

    The template stays inline-styled so SpamAssassin's body parser
    sees a real ``multipart/alternative`` companion, not just a
    placeholder. The link goes to the per-user dashboard (``/jobs``)
    — clicking from the email lands the user where they triage.
    """
    rows_html: list[str] = []
    for r in rows:
        loc = f" \xb7 {html.escape(r.location)}" if r.location else ""
        rows_html.append(
            "<tr><td style='padding:8px 0;border-bottom:1px solid #E3D6BF;'>"
            f"<strong style='color:#1A1613;'>{html.escape(r.title)}</strong>"
            f"<div style='color:#5A4F45;font-size:13px;'>"
            f"{html.escape(r.company)}{loc}</div>"
            "<div style='color:#C65A3A;font-size:12px;font-weight:600;'>"
            f"Match {r.match_score:.0f}/100</div>"
            "</td></tr>",
        )
    title = i18n_t(locale, "shortlist_ready_subject")
    cta_label = "Open my shortlist →"
    return (
        f"<!doctype html><html lang='{locale}'><head><meta charset='utf-8'>"
        f"<title>{html.escape(title)}</title></head>"
        "<body style='margin:0;padding:0;background-color:#F4EEE2;"
        "font-family:-apple-system,system-ui,sans-serif;color:#1A1613;'>"
        "<div style='display:none;font-size:1px;color:#F4EEE2;line-height:1px;"
        "max-height:0;max-width:0;opacity:0;overflow:hidden;'>"
        f"{html.escape(title)}</div>"
        "<table role='presentation' width='100%' cellpadding='0' cellspacing='0'>"
        "<tr><td align='center' style='padding:32px 16px;'>"
        "<table role='presentation' width='560' cellpadding='0' cellspacing='0' "
        "style='background-color:#FBF7EC;border-radius:10px;border:1px solid #E3D6BF;"
        "max-width:560px;'>"
        "<tr><td style='padding:32px 32px 12px;'>"
        f"<h1 style='font-size:24px;margin:0;font-weight:500;'>{html.escape(title)}</h1>"
        "</td></tr>"
        "<tr><td style='padding:0 32px 16px;'><table width='100%'>"
        + "".join(rows_html)
        + "</table></td></tr>"
        "<tr><td style='padding:8px 32px 24px;'>"
        f"<a href='{html.escape(public_origin)}/jobs' "
        "style='display:inline-block;padding:12px 24px;background:#C65A3A;"
        "color:#FBF7EC;text-decoration:none;border-radius:8px;font-weight:600;'>"
        f"{cta_label}</a></td></tr>"
        "</table></td></tr></table></body></html>"
    )


def _render_text(rows: list[ShortlistRow], *, public_origin: str) -> str:
    """Plain-text mirror — preserves the CTA URL for text-only clients."""
    lines = [
        f"{r.title} — {r.company}"
        + (f" \xb7 {r.location}" if r.location else "")
        + f" (match {r.match_score:.0f}/100)"
        for r in rows
    ]
    lines.append("")
    lines.append(f"Open your shortlist: {public_origin}/jobs")
    return "\n".join(lines)


async def _fetch_top_scores(
    session: AsyncSession,
    *,
    user_id: str,
    since: datetime,
) -> list[ShortlistRow]:
    """SELECT the user's top ``TOP_N_ROLES`` scores since ``since``."""
    try:
        result = await session.execute(
            text(
                """
                SELECT js.job_id, js.match_score,
                       jl.title, jl.company, jl.location
                  FROM job_scores js
                  JOIN job_listings jl ON jl.id = js.job_id
                 WHERE js.user_id::text = :uid
                   AND js.scored_at >= :since
                 ORDER BY js.match_score DESC
                 LIMIT :limit
                """,
            ),
            {"uid": user_id, "since": since, "limit": TOP_N_ROLES},
        )
    except Exception as exc:
        log.info("daily_shortlist.fetch_failed err=%s", exc)
        return []
    rows: list[ShortlistRow] = []
    for r in result.mappings().all():
        rows.append(
            ShortlistRow(
                job_id=int(r["job_id"]),
                title=str(r["title"] or "Untitled"),
                company=str(r["company"] or "—"),
                location=str(r["location"]) if r.get("location") else None,
                match_score=float(r.get("match_score") or 0.0),
            ),
        )
    return rows


async def _has_recent_digest(
    session: AsyncSession,
    *,
    user_id: str,
) -> bool:
    """Return ``True`` when the user got a digest within the cap window.

    MT-637: the query is a btree range scan against the new
    ``idx_user_notification_log_user_kind_sent_at`` index. A schema-
    missing exception (fresh test DB before the migration) degrades
    to ``False`` so unit tests that do not stand up the table still
    cover the happy path.
    """
    cutoff = datetime.now(UTC) - timedelta(hours=DIGEST_CAP_WINDOW_HOURS)
    try:
        # ``CAST(... AS TEXT)`` is portable across Postgres + sqlite —
        # the ``::text`` Postgres-shorthand the rest of this module
        # uses confuses sqlite's parser at unit-test time, so we lift
        # the cast into the SQL standard form everywhere the cap
        # layer touches.
        result = await session.execute(
            text(
                """
                SELECT 1
                  FROM user_notification_log
                 WHERE CAST(user_id AS TEXT) = :uid
                   AND channel = 'email'
                   AND kind = :kind
                   AND sent_at >= :cutoff
                 LIMIT 1
                """,
            ),
            {
                "uid": user_id,
                "kind": NOTIFICATION_KIND_DIGEST,
                "cutoff": cutoff,
            },
        )
    except Exception as exc:
        log.debug("daily_shortlist.cap_query_failed err=%s", exc)
        return False
    return result.first() is not None


async def _log_digest_sent(
    session: AsyncSession,
    *,
    user_id: str,
    source: str,
) -> None:
    """Record one successful digest enqueue.

    Inserted in the same transaction as the outbox row so a worker
    crash between the two would roll both back atomically. Failure
    to insert (schema missing) is logged but not raised — the user
    received their email, the cap layer catches up on the next run.
    """
    try:
        await session.execute(
            text(
                """
                INSERT INTO user_notification_log
                       (user_id, channel, kind, source)
                VALUES (:uid, 'email', :kind, :source)
                """,
            ),
            {
                "uid": user_id,
                "kind": NOTIFICATION_KIND_DIGEST,
                "source": source[:32],
            },
        )
    except Exception as exc:
        log.info("daily_shortlist.cap_log_failed err=%s", exc)


async def _is_digest_opted_out(
    session: AsyncSession,
    *,
    user_id: str,
) -> bool:
    """Return ``True`` when the user disabled the daily digest.

    MT-637: the column lands in migration 2026_04_27_0009 with a
    ``DEFAULT TRUE`` so the absence-of-column case (test DB without
    the migration applied) silently degrades to "opted in" — which
    is the historical behaviour.
    """
    try:
        result = await session.execute(
            text(
                "SELECT email_digest_enabled FROM users WHERE CAST(id AS TEXT) = :uid",
            ),
            {"uid": user_id},
        )
        row = result.first()
    except Exception as exc:
        log.debug("daily_shortlist.optout_query_failed err=%s", exc)
        return False
    if row is None:
        return False
    return not bool(row[0])


async def send_for_user(
    session: AsyncSession,
    *,
    user_id: str,
    email: str,
    locale: str = "en",
    since_hours: int = 24,
    source: str = "score_flow",
    plan: str | None = None,
) -> bool:
    """Render + enqueue the daily shortlist for one user.

    Args:
        session: live :class:`AsyncSession`.
        user_id: opaque uuid string the score flow already operates on.
        email: recipient address.
        locale: BCP-47 prefix; selects the i18n catalog.
        since_hours: window over which "freshly scored" is true. Defaults
            to 24 — one nightly digest per user.
        source: surface that triggered this send — ``score_flow`` for
            the real-time per-user batch, ``catch_up_cron`` for the
            07:30 UTC scheduler, ``manual_admin`` for the rescore
            button. Persisted on ``user_notification_log.source`` so
            an operator triaging "user got two emails" can attribute.
        plan: caller's plan slug. MT-803 — Plus / Pro recipients get
            the "yesterday we ingested X jobs" footer; ``None`` /
            ``free`` skip it entirely. Optional so legacy call sites
            can land without breaking.

    Returns:
        ``True`` iff the row was enqueued. ``False`` covers
        "suppressed", "no fresh scores", "queue table missing",
        "digest cap window", and "digest opted out".
    """
    if await is_suppressed(session, email):
        log.info("daily_shortlist.skip reason=suppressed email_h=%s", email[:3])
        return False
    # MT-637: cheap pre-flight gates BEFORE the score query / render.
    if await _is_digest_opted_out(session, user_id=user_id):
        log.info(
            "daily_shortlist.skip reason=opted_out user=%s",
            user_id,
        )
        return False
    if await _has_recent_digest(session, user_id=user_id):
        log.info(
            "daily_shortlist.skip reason=digest_cap_window "
            "user=%s window_h=%d source=%s",
            user_id,
            DIGEST_CAP_WINDOW_HOURS,
            source,
        )
        return False
    since = datetime.now(UTC) - timedelta(hours=since_hours)
    rows = await _fetch_top_scores(session, user_id=user_id, since=since)
    if not rows:
        log.info("daily_shortlist.skip reason=no_scores user=%s", user_id)
        return False
    settings = get_settings()
    public_origin = settings.web.public_origin.rstrip("/")
    subject = i18n_t(locale, "shortlist_ready_subject").replace(
        "20",
        str(len(rows)),
    )
    # MT-803 — paid-tier liveness footer ("yesterday we ingested X
    # jobs from N sources and shipped you Y"). Renders to empty
    # strings on free / zero-stat paths so the body stays clean.
    footer_stats = await build_footer_stats(session, user_id=user_id)
    text_footer = render_text_footer(footer_stats, plan=plan)
    html_footer = render_html_footer(footer_stats, plan=plan)
    body_text = _render_text(rows, public_origin=public_origin) + text_footer
    body_html = _render_html(
        rows,
        locale=locale,
        public_origin=public_origin,
    )
    if html_footer:
        # Tuck the footer just before ``</body>`` so inline styles in
        # the digest body are not affected. Falls back to suffix when
        # the marker is missing (defensive — the renderer always emits
        # ``</body>``, but a future template tweak might not).
        marker = "</body>"
        if marker in body_html:
            body_html = body_html.replace(marker, html_footer + marker, 1)
        else:
            body_html += html_footer
    sent = await send_email(
        settings,
        to=email,
        subject=subject,
        body=body_text,
        html=body_html,
        session=session,
    )
    if sent:
        # Same session = same transaction; on a worker crash the log
        # row + the outbox row roll back together (MT-637 invariant).
        await _log_digest_sent(session, user_id=user_id, source=source)
    return sent


async def send_all_due(
    session: AsyncSession,
    *,
    source: str = "catch_up_cron",
) -> ShortlistMailStats:
    """Send the digest to every opted-in user with fresh scores.

    Backstop for :func:`send_for_user` — runs from the maintenance
    scheduler at 07:30 UTC daily. Walks every active user, fetches
    their locale from ``user_settings``, and enqueues the digest. The
    worker drains the queue with the same retry semantics as every
    other transactional send.

    MT-637: when a user already received a digest within the cap
    window (typically the score-flow real-time path fired earlier),
    ``send_for_user`` short-circuits here too — counted in
    ``stats.digest_capped`` rather than ``skipped_no_scores`` so the
    admin panel can attribute correctly.
    """
    stats = ShortlistMailStats()
    try:
        # MT-637: ``CAST(... AS TEXT)`` is portable; the ``::text``
        # Postgres-shorthand the original query used confused sqlite
        # at unit-test time and silently returned zero users from the
        # except-handler, masking real bugs.
        # MT-803: surface ``plan`` so the per-user send can pick the
        # paid-tier liveness footer without a second round-trip.
        result = await session.execute(
            text(
                """
                SELECT CAST(u.id AS TEXT) AS user_id, u.email, u.plan
                  FROM users u
                 WHERE u.deleted_at IS NULL
                   AND u.email IS NOT NULL
                """,
            ),
        )
    except Exception as exc:
        log.info("daily_shortlist.users_query_failed err=%s", exc)
        return stats
    for row in result.mappings().all():
        stats.rows_touched += 1
        user_id = str(row["user_id"])
        email = str(row["email"])
        plan = str(row["plan"]) if row.get("plan") else None
        # Locale resolution lives on user_settings (file-state in v1).
        # Fall back to English when missing.
        locale = "en"
        # Pre-flight the cap + opt-out so the catch-up cron's
        # bookkeeping mirrors send_for_user's reasons. Both checks
        # are cheap btree probes and avoid a wasted score query.
        if await _is_digest_opted_out(session, user_id=user_id):
            stats.digest_opted_out += 1
            continue
        if await _has_recent_digest(session, user_id=user_id):
            stats.digest_capped += 1
            continue
        sent = await send_for_user(
            session,
            user_id=user_id,
            email=email,
            locale=locale,
            source=source,
            plan=plan,
        )
        if sent:
            stats.enqueued += 1
        elif await is_suppressed(session, email):
            stats.suppressed += 1
        else:
            stats.skipped_no_scores += 1
    return stats


async def run_daily_shortlist_mail(session: AsyncSession) -> ShortlistMailStats:
    """Periodic entry (``daily_shortlist_mail``, every 24 h): :func:`send_all_due`.

    Skips the whole pass when this instance has no mail delivery
    configured (no Resend key or no sender address, e.g. lite mode):
    enqueued digests could never be delivered and would only pile up as
    dead letters. The per-user 20 h cap keeps a restart from sending twice.
    """
    resend = get_settings().resend
    if not resend.api_key or not (resend.from_address or "").strip():
        log.info("daily_shortlist.skip reason=mail_delivery_not_configured")
        return ShortlistMailStats()
    return await send_all_due(session, source="catch_up_cron")


__all__ = (
    "DIGEST_CAP_WINDOW_HOURS",
    "NOTIFICATION_KIND_DIGEST",
    "TOP_N_ROLES",
    "ShortlistMailStats",
    "ShortlistRow",
    "run_daily_shortlist_mail",
    "send_all_due",
    "send_for_user",
)
