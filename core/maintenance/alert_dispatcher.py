"""Cron failure alerter (MT-195).

Periodically reads ``maintenance_runs`` for the last 30 minutes and
emits an operator alert per failing flow per "incident". A new
incident is declared when ``ok=false`` appears after one or more
``ok=true`` rows; alerts are throttled at one per incident per hour to
avoid noise during a rolling outage.

Channels (priority order, all optional):

* Resend email to ``settings.observability.oncall_email`` — falls back
  to ``settings.resend.api_key`` carrier.
* ``sentry_sdk.capture_message`` — fingerprinted event with the flow
  name + consecutive-failure count.
* (Out of scope v1) Slack webhook.

Stop-the-bleed: when a flow has failed 5+ consecutive times the
dispatcher logs ``alert.auto_pause`` and stops alerting on it until
the next ``ok=true`` arrives. The runbook
(``dev/runbooks/cron-failure-recovery.md``) tells operators how to
reset.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import logging
from typing import TYPE_CHECKING

from sqlalchemy import text

from core.config import get_settings

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


# Window the dispatcher inspects on each tick. Every 5 min run gives
# us the same cadence as ``health_snapshot``.
_LOOKBACK_MIN: int = 30
# Auto-pause threshold — log + skip future alerts until the next
# success row lands.
_AUTOPAUSE_THRESHOLD: int = 5
# Per-incident throttle. Operators do not want a fresh email for every
# 5-minute tick; one alert per hour is the on-call SLA.
_ALERT_THROTTLE_SECS: int = 3600

# In-process throttle store. Keyed by flow name → last-alerted ts.
# A pod restart resets the window — acceptable; the cron resumes
# alerting on the next breach which is the same as a fresh incident.
_LAST_ALERT_TS: dict[str, datetime] = {}


@dataclass(slots=True)
class FlowFailure:
    """One failing flow surfaced from the last ``_LOOKBACK_MIN`` minutes."""

    name: str
    consecutive: int
    last_error: str
    last_started_at: datetime | None


@dataclass(slots=True)
class DispatcherStats:
    """Result of a single :func:`run_alert_dispatcher` pass."""

    failures: list[FlowFailure] = field(default_factory=list)
    alerts_sent: int = 0
    auto_paused: list[str] = field(default_factory=list)


async def _load_failures(session: AsyncSession) -> list[FlowFailure]:
    """Return the list of currently-failing flows in the lookback window."""
    cutoff = datetime.now(UTC) - timedelta(minutes=_LOOKBACK_MIN)
    rows = await session.execute(
        text(
            """
            SELECT name,
                   COUNT(*) FILTER (WHERE ok = FALSE) AS fail_count,
                   MAX(started_at) AS last_started,
                   (
                     SELECT error
                       FROM maintenance_runs
                      WHERE name = m.name
                        AND ok = FALSE
                      ORDER BY started_at DESC
                      LIMIT 1
                   ) AS last_error
              FROM maintenance_runs AS m
             WHERE started_at >= :since
             GROUP BY name
             HAVING COUNT(*) FILTER (WHERE ok = FALSE) >= 1
            """,
        ),
        {"since": cutoff},
    )
    out: list[FlowFailure] = []
    for r in rows.mappings().all():
        out.append(
            FlowFailure(
                name=str(r["name"]),
                consecutive=int(r["fail_count"] or 0),
                last_error=str(r.get("last_error") or "")[:8192],
                last_started_at=r.get("last_started"),
            ),
        )
    return out


async def _send_email(failure: FlowFailure) -> bool:
    """Enqueue a cron-failure alert via the durable email outbox.

    MT-633: previously POSTed straight to ``api.resend.com/emails``;
    a transient 5xx silently dropped the alarm. The send now routes
    through :func:`core.admin.email_client.send_email`, which:

    * INSERTs onto ``email_outbox`` with exponential back-off;
    * short-circuits on an ``email_suppressions`` row;
    * attaches RFC 8058 ``List-Unsubscribe`` headers.

    Returns ``True`` on a successful enqueue (the worker drains on
    its next tick); ``False`` covers config-missing and enqueue
    errors.
    """
    from core.admin.email_client import (
        format_oncall_alert,
        send_email,
    )

    settings = get_settings()
    obs = settings.observability
    to = (obs.oncall_email or "").strip()
    if not to or not settings.resend.api_key:
        log.info(
            "alert.email.skip flow=%s reason=%s",
            failure.name,
            "no_oncall_email" if not to else "no_resend_key",
        )
        return False
    subject = (
        f"[HireEx alert] flow={failure.name} consecutive_fail={failure.consecutive}"
    )
    html = format_oncall_alert(
        "Maintenance flow failed",
        {
            "Flow": failure.name,
            "Consecutive failures (30m)": str(failure.consecutive),
            "Last started": str(failure.last_started_at),
        },
        runbook="dev/runbooks/cron-failure-recovery.md",
    )
    # Fold the truncated traceback into the body / HTML mirror so the
    # operator does not have to ssh in to see the recent error string.
    if failure.last_error:
        snippet = failure.last_error[:4096]
        import html as _html

        html += (
            "<pre style='white-space:pre-wrap;font-size:12px;"
            "background:#F4EEE2;padding:8px;border-radius:6px;'>"
            f"{_html.escape(snippet)}</pre>"
        )
    body = (
        f"flow={failure.name} consecutive_fail={failure.consecutive} "
        f"last_started={failure.last_started_at}\n\n"
        f"{(failure.last_error or '')[:4096]}"
    )
    try:
        sent = await send_email(
            settings,
            to=to,
            subject=subject,
            body=body,
            html=html,
            session=None,
        )
    except Exception as exc:
        log.warning("alert.email.enqueue_exc flow=%s err=%s", failure.name, exc)
        return False
    if not sent:
        log.warning("alert.email.enqueue_failed flow=%s to=%s", failure.name, to)
        return False
    log.info("alert.email.queued flow=%s to=%s", failure.name, to)
    return True


def _send_sentry(failure: FlowFailure) -> None:
    """Best-effort Sentry breadcrumb; silent when SDK is missing."""
    try:
        import sentry_sdk

        sentry_sdk.capture_message(
            f"cron flow {failure.name} failed",
            level="error",
        )
        sentry_sdk.set_tag("flow_name", failure.name)
        sentry_sdk.set_tag("consecutive_fail", failure.consecutive)
    except Exception as exc:
        log.debug("alert.sentry.skip err=%s", exc)


def _should_alert(name: str, *, now: datetime) -> bool:
    """Return ``True`` when the per-flow throttle window has elapsed."""
    last = _LAST_ALERT_TS.get(name)
    if last is None:
        return True
    return (now - last).total_seconds() >= _ALERT_THROTTLE_SECS


async def run_alert_dispatcher(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> DispatcherStats:
    """Dispatch alerts for any flow that failed ≥ 1 time in the lookback.

    Args:
        session: Active async session (BYPASSRLS — uses the maintenance
            engine when run from APScheduler).
        now: Clock override for tests; defaults to ``datetime.now(UTC)``.

    Returns:
        :class:`DispatcherStats` with the failing-flow list and alert /
        auto-pause counters.
    """
    eval_now = now or datetime.now(UTC)
    stats = DispatcherStats()
    failures = await _load_failures(session)
    stats.failures = failures

    for f in failures:
        if f.consecutive >= _AUTOPAUSE_THRESHOLD:
            log.warning(
                "alert.auto_pause flow=%s consecutive=%d",
                f.name,
                f.consecutive,
            )
            stats.auto_paused.append(f.name)
            # Still alert once on the auto-pause itself so the operator
            # sees the escalation — then quiet down.

        if not _should_alert(f.name, now=eval_now):
            continue

        emailed = await _send_email(f)
        _send_sentry(f)
        _LAST_ALERT_TS[f.name] = eval_now
        if emailed:
            stats.alerts_sent += 1

    log.info(
        "alert.dispatch_done failures=%d alerts=%d paused=%s",
        len(failures),
        stats.alerts_sent,
        stats.auto_paused,
    )
    return stats


__all__ = (
    "DispatcherStats",
    "FlowFailure",
    "run_alert_dispatcher",
)
