"""MT-803 — daily-digest "we're alive" footer for Plus / Pro users.

The morning shortlist email already exists
(:mod:`core.maintenance.daily_shortlist_mail`). This module owns the
single line of liveness copy that rides at the bottom of that email
on the Plus / Pro tier:

    "Yesterday we ingested 142 jobs from 4 sources and shipped you 5."

The line tells a paying user the pipeline is healthy without making
them open the dashboard. Free users do not receive the footer — the
line is a quality-of-service signal that maps to the paid tier.

Design notes:

* Numbers are computed from one DB read in :func:`build_footer_stats`
  (windowed over ``yesterday_local`` in the user's locale day) so the
  caller only pays for it when it actually plans to render the
  footer.
* Rendering is split across :func:`render_html_footer` and
  :func:`render_text_footer` so the digest's existing
  ``multipart/alternative`` story stays intact.
* When stats are zero across the board (cold start, prod outage)
  the helpers return empty strings so the digest body is never
  uglified with "ingested 0 jobs from 0 sources" noise.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
import html
import logging
from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

# Plans that receive the footer. Free users see the digest body but
# not the liveness line — the footer is a paid-tier QoS signal.
_FOOTER_ELIGIBLE_PLANS: frozenset[str] = frozenset({"plus", "pro"})


@dataclass(slots=True)
class DigestFooterStats:
    """Aggregates rendered into the one-line footer.

    ``shipped`` is the per-user delivery count (their ``job_scores``
    rows that landed in the same window) — the only number that
    discriminates one user from another. The other two are global
    pipeline health figures.
    """

    ingested_jobs: int = 0
    sources_count: int = 0
    shipped: int = 0


def is_eligible(plan: str | None) -> bool:
    """Return ``True`` when ``plan`` should see the footer."""
    if not plan:
        return False
    return plan.lower() in _FOOTER_ELIGIBLE_PLANS


def _yesterday_window_utc(now: datetime | None = None) -> tuple[datetime, datetime]:
    """Return the [start, end) UTC range covering "yesterday".

    The digest fires at 07:30 UTC daily, so "yesterday" maps cleanly
    to the prior UTC calendar day. Per-user TZ adjustment is not
    worth the complexity here — the line is operational copy, not a
    receipt; a 12-hour skew on the boundary is acceptable.
    """
    ref = now or datetime.now(UTC)
    today: date = ref.date()
    yesterday: date = today - timedelta(days=1)
    start = datetime.combine(yesterday, time.min, tzinfo=UTC)
    end = datetime.combine(today, time.min, tzinfo=UTC)
    return start, end


async def build_footer_stats(
    session: AsyncSession,
    *,
    user_id: str,
    now: datetime | None = None,
) -> DigestFooterStats:
    """Read yesterday's pipeline + per-user delivery counts.

    Args:
        session: Live :class:`AsyncSession`.
        user_id: Caller's UUID (string form). Scopes the
            ``shipped`` count to the recipient.
        now: Optional wall-clock anchor — threaded for tests so the
            "yesterday" boundary is deterministic.

    Returns:
        :class:`DigestFooterStats` populated from one to three
        cheap aggregate queries. On any DB error the dataclass
        falls back to zeros and the caller renders an empty
        footer.
    """
    start, end = _yesterday_window_utc(now)

    ingested = 0
    sources = 0
    try:
        row = await session.execute(
            text(
                "SELECT COUNT(*) AS jobs, "
                "       COUNT(DISTINCT source) AS sources "
                "  FROM job_listings "
                " WHERE created_at >= :start AND created_at < :end",
            ),
            {"start": start, "end": end},
        )
        rec = row.mappings().first()
        if rec is not None:
            ingested = int(rec["jobs"] or 0)
            sources = int(rec["sources"] or 0)
    except Exception as exc:
        log.info("digest_footer.global_query_failed err=%s", exc)

    shipped = 0
    try:
        row = await session.execute(
            text(
                "SELECT COUNT(*) AS n FROM job_scores "
                "WHERE user_id = :uid "
                "  AND created_at >= :start AND created_at < :end",
            ),
            {"uid": user_id, "start": start, "end": end},
        )
        shipped = int(row.scalar() or 0)
    except Exception as exc:
        log.info("digest_footer.user_query_failed err=%s", exc)

    return DigestFooterStats(
        ingested_jobs=ingested,
        sources_count=sources,
        shipped=shipped,
    )


def _render_text_line(stats: DigestFooterStats) -> str:
    """Produce the canonical text line, or empty string when silent."""
    if stats.ingested_jobs <= 0 and stats.shipped <= 0:
        return ""
    sources = max(stats.sources_count, 0)
    return (
        f"Yesterday we ingested {stats.ingested_jobs} jobs from "
        f"{sources} {'source' if sources == 1 else 'sources'} "
        f"and shipped you {stats.shipped}."
    )


def render_text_footer(
    stats: DigestFooterStats,
    *,
    plan: str | None,
) -> str:
    """Plain-text footer. Empty string for free users / zero stats."""
    if not is_eligible(plan):
        return ""
    line = _render_text_line(stats)
    if not line:
        return ""
    return "\n\n" + line


def render_html_footer(
    stats: DigestFooterStats,
    *,
    plan: str | None,
) -> str:
    """HTML footer. Empty string for free users / zero stats.

    Inline-styled so SpamAssassin's body parser sees a real
    ``multipart/alternative`` companion (matches the rest of the
    digest body's posture).
    """
    if not is_eligible(plan):
        return ""
    line = _render_text_line(stats)
    if not line:
        return ""
    return (
        "<p style='margin:16px 32px 24px;color:#5A4F45;"
        "font-size:12px;line-height:1.5;border-top:1px solid #E3D6BF;"
        "padding-top:12px;'>"
        f"{html.escape(line)}"
        "</p>"
    )


__all__ = [
    "DigestFooterStats",
    "build_footer_stats",
    "is_eligible",
    "render_html_footer",
    "render_text_footer",
]
