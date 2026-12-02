"""MT-23 L5: daily cost-runaway canary cron — the klaxon.

Runs once a day at 03:30 UTC, after the retention sweep. Reads the
last 7 days of ``model_calls`` and computes ``unfunded_cents`` —
``sum(cost_cents_actual) - sum(cost_cents_charged)`` over **paid-tier**
rows (we explicitly exclude ``%:free`` model slugs because they cost
$0/call from OpenRouter — free models can never accumulate unfunded
spend, by construction).

Klaxon trigger: any single day's ``unfunded_cents > 100`` (= we paid
OR more than $1 for a user whose wallet didn't cover) emits

* a ``CRITICAL`` log line (``cost_canary.unfunded_breach …``);
* an ``admin_audit`` row of kind ``cost_runaway_klaxon``;
* a Resend email to the operator's security alias (when configured).

The 7-day window keeps recovery noise tame: if yesterday's breach was
real, today's row also fires the alarm so the operator can correlate.

NEVER mutates state — like billing-reconcile, this is a detector. The
incident runbook (``dev/runbooks/cost-runaway-incident.md``) is the
operator playbook for what to do once the klaxon fires.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import json
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from core.admin.email_client import send_email
from core.config import get_settings

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

# Default threshold (cents) below which a single day's unfunded gap is
# silent. Pre-MT-893 this was a hardcoded constant; operators now tune
# the live cap via ``HIREEX_BILLING__COST_CANARY_THRESHOLD_CENTS`` (or
# the symmetric ``HIREEX_COST_CANARY__DAILY_BREACH_CENTS`` alias) on
# :class:`core.config.BillingSettings`. Kept here as the fall-through
# default so a settings load failure does not silently disarm the
# canary.
_CANARY_THRESHOLD_CENTS_DEFAULT: int = 100

# MT-893: default cumulative-breach cap. Fires when the 7-day window's
# ``sum(unfunded)`` exceeds the cap even when no single day breached
# the daily threshold. Catches slow drips a per-day cap blinds to
# (50c / day, 30 d = $15 lost, never trips the 100c daily line).
# Tuned via ``HIREEX_BILLING__COST_CANARY_CUMULATIVE_THRESHOLD_CENTS``.
_CANARY_CUMULATIVE_THRESHOLD_CENTS_DEFAULT: int = 500

# Lookback window. 7 days gives the operator enough context to
# correlate a real breach across consecutive days; longer windows just
# amplify noise on a single one-off bug.
_CANARY_WINDOW_DAYS: int = 7


def _resolve_thresholds() -> tuple[int, int]:
    """Resolve (daily, cumulative) breach caps from settings.

    Returns the live caps from :class:`core.config.BillingSettings`,
    falling back to module defaults on any settings-load failure (the
    canary must stay armed even when env loading hiccups). Exposed as a
    helper so the unit tests can monkeypatch one source of truth.
    """
    try:
        billing = get_settings().billing
        daily = int(
            getattr(
                billing,
                "cost_canary_threshold_cents",
                _CANARY_THRESHOLD_CENTS_DEFAULT,
            )
            or _CANARY_THRESHOLD_CENTS_DEFAULT
        )
        cumulative = int(
            getattr(
                billing,
                "cost_canary_cumulative_threshold_cents",
                _CANARY_CUMULATIVE_THRESHOLD_CENTS_DEFAULT,
            )
            or _CANARY_CUMULATIVE_THRESHOLD_CENTS_DEFAULT
        )
    except Exception:
        log.warning(
            "cost_canary.threshold_resolve_failed — using defaults "
            "daily=%d cumulative=%d",
            _CANARY_THRESHOLD_CENTS_DEFAULT,
            _CANARY_CUMULATIVE_THRESHOLD_CENTS_DEFAULT,
        )
        return (
            _CANARY_THRESHOLD_CENTS_DEFAULT,
            _CANARY_CUMULATIVE_THRESHOLD_CENTS_DEFAULT,
        )
    return daily, cumulative

# Email destination override (test seam). Empty by default: the live
# destination is the operator's on-call address
# (``HIREEX_OBSERVABILITY__ONCALL_EMAIL`` / ``HIREEX_COST_CANARY__EMAIL``).
# When neither is set the email send is disabled (log-only mode).
_CANARY_EMAIL_TO: str = ""


def _canary_destination() -> str:
    """Return the alert recipient, or ``""`` when none is configured."""
    if _CANARY_EMAIL_TO:
        return _CANARY_EMAIL_TO
    try:
        return (get_settings().observability.oncall_email or "").strip()
    except Exception:
        return ""

# MT-219: outbound-email volume canary. Above this many ``email_outbox``
# rows enqueued in a 24 h window we assume a runaway loop or an abuse
# campaign (magic-link spray) and page the operator. Calibrated for a
# single-tenant alpha cohort — at 50 daily-active users sending one
# magic-link per session + transactional notifications a busy day rarely
# crosses 200/day. 1000 leaves >5x headroom before it screams.
_EMAIL_VOLUME_THRESHOLD_24H: int = 1000
_EMAIL_VOLUME_WINDOW_HOURS: int = 24


@dataclass(slots=True)
class _DailyRow:
    """One row from the canary SELECT — kept to type the loop body."""

    day: datetime
    gross_cost: int
    gross_charged: int
    unfunded: int


@dataclass(slots=True)
class CostCanaryStats:
    """Result of a single :func:`run_cost_canary` pass.

    Attributes:
        rows_touched: Number of breach days surfaced (= 0 means quiet).
        breach_days: List of ISO date strings that breached the cap.
        max_unfunded_cents: Worst-day delta in the window.
        email_sent: Whether the Resend send was attempted (and not
            short-circuited by missing config). Failure during send is
            logged separately; this only reflects whether we tried.
        cumulative_unfunded_cents: Sum of ``unfunded_cents`` across the
            full lookback window (MT-893). The cumulative-breach check
            fires when this crosses
            ``BillingSettings.cost_canary_cumulative_threshold_cents``
            even when no single day crossed the daily cap.
        cumulative_breach: ``True`` when ``cumulative_unfunded_cents``
            crossed the configured cumulative cap. Surfaced separately
            from the per-day breach so the operator can correlate slow
            drips vs. one-off spikes.
    """

    rows_touched: int = 0
    breach_days: list[str] = field(default_factory=list)
    max_unfunded_cents: int = 0
    email_sent: bool = False
    # MT-219: outbound email volume tracked alongside the unfunded
    # canary so a single cron pass surfaces both leaks. ``email_volume``
    # is the count over the last 24h; ``email_volume_breach`` is True
    # when it crosses _EMAIL_VOLUME_THRESHOLD_24H.
    email_volume_24h: int = 0
    email_volume_breach: bool = False
    # MT-893: cumulative-breach surface. Independent of per-day
    # breaches so a slow drip ($15 / 30 d, never crossing the daily
    # threshold) still pages the operator on the next sweep.
    cumulative_unfunded_cents: int = 0
    cumulative_breach: bool = False


# MT-152: every successful paid LLM call writes TWO rows:
#   1. The L3 pre-row (``status='authorising'`` → flipped to
#      ``'completed'`` / ``'rejected_by_or'`` / ``'orphaned'`` by the
#      L3→L4 hand-off or the authorising_sweep cron).
#   2. The consume-row inserted by ``consume_call`` — ``status``
#      defaults to NULL on this insert.
# Both rows carry the same ``cost_cents_charged`` / ``cost_cents_actual``,
# so a naive sum double-counts. The status filter below keeps only
# NULL-status rows (= consume-rows) so each logical call is counted
# exactly once and the daily ``unfunded_cents`` reflects reality.
# Pre-row terminal statuses ``authorising`` / ``completed`` /
# ``rejected_by_or`` / ``orphaned`` are excluded.
_PRE_ROW_STATUSES: tuple[str, ...] = (
    "authorising",
    "completed",
    "rejected_by_or",
    "orphaned",
)

_CANARY_SQL_PG = text(
    """
    SELECT date_trunc('day', created_at) AS day,
           COALESCE(sum(cost_cents_actual), 0)  AS gross_cost,
           COALESCE(sum(cost_cents_charged), 0) AS gross_charged,
           COALESCE(sum(cost_cents_actual), 0)
             - COALESCE(sum(cost_cents_charged), 0)  AS unfunded_cents
      FROM model_calls
     WHERE created_at >= :since
       AND model NOT LIKE :free_pattern
       AND status IS NULL
     GROUP BY 1
     ORDER BY 1 DESC
    """,
)

# Sqlite fallback — no ``date_trunc``; we pull rows and aggregate in
# Python. Only used by the unit-test fixture (in-memory sqlite); on
# Postgres the PG variant runs and the loop here never executes.
_CANARY_SQL_SQLITE = text(
    """
    SELECT created_at,
           COALESCE(cost_cents_actual, 0)  AS gross_cost,
           COALESCE(cost_cents_charged, 0) AS gross_charged
      FROM model_calls
     WHERE created_at >= :since
       AND model NOT LIKE :free_pattern
       AND status IS NULL
    """,
)


def _aggregate_python(
    rows: list[dict[str, Any]],
) -> list[_DailyRow]:
    """Group raw rows by day-bucket, summing cost columns.

    Used as the sqlite fallback when ``date_trunc`` is not available.
    The bucket is the row's ``created_at`` truncated to UTC midnight.
    """
    buckets: dict[datetime, _DailyRow] = {}
    for r in rows:
        ts_raw = r["created_at"]
        if isinstance(ts_raw, str):
            try:
                ts = datetime.fromisoformat(ts_raw)
            except ValueError:
                continue
        else:
            ts = ts_raw
        if ts is None:
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=UTC)
        day = ts.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        existing = buckets.get(day)
        gc = int(r["gross_cost"] or 0)
        gd = int(r["gross_charged"] or 0)
        if existing is None:
            buckets[day] = _DailyRow(
                day=day,
                gross_cost=gc,
                gross_charged=gd,
                unfunded=gc - gd,
            )
        else:
            existing.gross_cost += gc
            existing.gross_charged += gd
            existing.unfunded = existing.gross_cost - existing.gross_charged
    return sorted(buckets.values(), key=lambda r: r.day, reverse=True)


async def _query_canary_rows(
    session: AsyncSession,
    *,
    since: datetime,
) -> list[_DailyRow]:
    """Run the canary SELECT and parse rows; tolerant of missing tables.

    Tries the Postgres ``date_trunc`` variant first; on operational
    error (sqlite fixture, missing table) falls back to the row-level
    SELECT + Python aggregation. Returns an empty list when even the
    fallback fails — the operator sees ``cost_canary.no_data`` in the
    logs instead of a 500.
    """
    try:
        result = await session.execute(
            _CANARY_SQL_PG,
            {"since": since, "free_pattern": "%:free"},
        )
    except Exception as pg_exc:
        try:
            result = await session.execute(
                _CANARY_SQL_SQLITE,
                {"since": since, "free_pattern": "%:free"},
            )
        except Exception as exc:
            log.info(
                "cost_canary.no_data reason_pg=%s reason_sqlite=%s",
                pg_exc,
                exc,
            )
            return []
        raw = [dict(r) for r in result.mappings().all()]
        return _aggregate_python(raw)
    rows: list[_DailyRow] = []
    for r in result.mappings().all():
        rows.append(
            _DailyRow(
                day=r["day"],
                gross_cost=int(r["gross_cost"] or 0),
                gross_charged=int(r["gross_charged"] or 0),
                unfunded=int(r["unfunded_cents"] or 0),
            ),
        )
    return rows


async def _write_admin_audit_row(
    session: AsyncSession,
    *,
    breach_days: list[_DailyRow],
    max_unfunded: int,
    threshold_cents: int,
    cumulative_unfunded_cents: int = 0,
    cumulative_threshold_cents: int = 0,
    cumulative_breach: bool = False,
) -> None:
    """Insert one ``admin_audit`` row of kind ``cost_runaway_klaxon``.

    Best-effort — when the table doesn't exist on this DB (operator on
    a stale schema) we log and move on. The ``payload`` JSONB is the
    structured breach summary the operator drills into via the admin
    console.

    MT-893: ``threshold_cents`` is now the live, env-tunable cap rather
    than a module constant; the cumulative-breach surface is included so
    a slow-drip alarm stamps the same audit row as a per-day breach.
    """
    payload = {
        "breach_days": [
            {
                "day": r.day.isoformat() if r.day else None,
                "gross_cost_cents": r.gross_cost,
                "gross_charged_cents": r.gross_charged,
                "unfunded_cents": r.unfunded,
            }
            for r in breach_days
        ],
        "max_unfunded_cents": max_unfunded,
        "threshold_cents": threshold_cents,
        "cumulative_unfunded_cents": cumulative_unfunded_cents,
        "cumulative_threshold_cents": cumulative_threshold_cents,
        "cumulative_breach": cumulative_breach,
    }
    try:
        await session.execute(
            text(
                """
                INSERT INTO admin_audit (
                    actor_user_id, kind, target, payload, created_at
                ) VALUES (
                    NULL, 'cost_runaway_klaxon', NULL,
                    CAST(:payload AS JSONB), :ts
                )
                """,
            ),
            {
                "payload": json.dumps(payload),
                "ts": datetime.now(UTC),
            },
        )
    except Exception:
        log.exception("cost_canary.admin_audit_write_failed")


async def _send_resend_email(
    *,
    breach_days: list[_DailyRow],
    max_unfunded: int,
    threshold_cents: int,
    cumulative_unfunded_cents: int = 0,
    cumulative_threshold_cents: int = 0,
    cumulative_breach: bool = False,
) -> bool:
    """Enqueue a Resend email to the on-call address; return ``True`` on attempt.

    MT-160 + MT-162: routes through ``email_outbox`` so a transient
    Resend hiccup does not lose the klaxon. Short-circuits to ``False``
    (no attempt) when ``HIREEX_RESEND__API_KEY`` is empty or the
    destination address is empty. Failures during enqueue are logged
    but never propagate - the cron must stay resilient and the
    CRITICAL log line is the primary channel.

    MT-893: thresholds are passed in (not read from a module constant)
    so the live env-tunable values render in the alert body. The
    cumulative-breach surface is included whenever it was triggered.
    """
    cfg = get_settings().resend
    if not cfg.api_key:
        log.info("cost_canary.email.skip reason=no_resend_key")
        return False
    destination = _canary_destination()
    if not destination:
        log.info("cost_canary.email.skip reason=no_destination")
        return False

    html_lines = [
        "<h2>Cost-runaway klaxon</h2>",
        f"<p>Max unfunded: {max_unfunded}\xa2 (daily threshold "
        f"{threshold_cents}\xa2).</p>",
    ]
    text_lines = [
        "Cost-runaway klaxon",
        f"Max unfunded: {max_unfunded}c (daily threshold {threshold_cents}c).",
    ]
    if cumulative_breach:
        html_lines.append(
            f"<p>7-day cumulative unfunded: "
            f"{cumulative_unfunded_cents}\xa2 "
            f"(threshold {cumulative_threshold_cents}\xa2).</p>",
        )
        text_lines.append(
            f"7-day cumulative unfunded: {cumulative_unfunded_cents}c "
            f"(threshold {cumulative_threshold_cents}c).",
        )
    html_lines.extend(
        [
            "<table border='1' cellpadding='4'>",
            "<tr><th>Day</th><th>Gross cost</th>"
            "<th>Gross charged</th><th>Unfunded</th></tr>",
        ],
    )
    text_lines.append("Day | Gross cost | Gross charged | Unfunded")
    for r in breach_days:
        day = r.day.date().isoformat() if r.day else "?"
        html_lines.append(
            f"<tr><td>{day}</td><td>{r.gross_cost}\xa2</td>"
            f"<td>{r.gross_charged}\xa2</td><td>{r.unfunded}\xa2</td></tr>",
        )
        text_lines.append(
            f"{day} | {r.gross_cost}c | {r.gross_charged}c | {r.unfunded}c",
        )
    html_lines.append("</table>")
    html_lines.append(
        "<p>See <code>dev/runbooks/cost-runaway-incident.md</code> "
        "for the panic-button checklist.</p>",
    )
    text_lines.append(
        "See dev/runbooks/cost-runaway-incident.md for the checklist.",
    )

    subject = (
        f"[HireEx CRITICAL] Cost-runaway canary fired - max unfunded {max_unfunded}\xa2"
    )
    try:
        return await send_email(
            get_settings(),
            to=destination,
            subject=subject,
            body="\n".join(text_lines),
            html="\n".join(html_lines),
        )
    except Exception:
        log.exception("cost_canary.email.exception")
        return False


async def _count_recent_email_outbox(
    session: AsyncSession,
    *,
    since: datetime,
) -> int:
    """Return the count of ``email_outbox`` rows enqueued since ``since``.

    Returns 0 on missing-table / sqlite-fallback errors — the caller
    interprets 0 as "no signal" rather than crashing the cron. The
    SELECT is index-friendly (sequential scan over a partial index on
    ``created_at`` already exists for the worker poll); on the alpha
    workload this is a single-digit-ms query.

    Args:
        session: live :class:`AsyncSession` (caller owns the txn).
        since: lower bound on ``email_outbox.created_at``.

    Returns:
        Row count, or 0 if the table is missing on this DB.
    """
    try:
        result = await session.execute(
            text(
                "SELECT COUNT(*) AS cnt FROM email_outbox WHERE created_at >= :since",
            ),
            {"since": since},
        )
        row = result.first()
        if row is None:
            return 0
        return int(row[0] or 0)
    except Exception:
        log.info("cost_canary.email_volume.no_data")
        return 0


async def _send_email_volume_alert(
    *,
    volume: int,
    window_hours: int,
) -> bool:
    """Page the operator when outbound-email volume crosses the cap.

    Same delivery path as the unfunded klaxon (Resend → on-call address
    via ``email_outbox``). Short-circuits when Resend is unconfigured.
    """
    cfg = get_settings().resend
    destination = _canary_destination()
    if not cfg.api_key or not destination:
        log.info("cost_canary.email_volume.email.skip")
        return False
    subject = (
        f"[HireEx CRITICAL] Email-volume canary fired - {volume} sends/{window_hours}h"
    )
    body = (
        f"Outbound email volume crossed the {_EMAIL_VOLUME_THRESHOLD_24H}/"
        f"{window_hours}h cap. Current: {volume} rows enqueued.\n"
        "Likely causes: runaway magic-link spray, GoTrue rate-limit "
        "header misconfigured, or transactional-email loop. "
        "Inspect: SELECT to_email, COUNT(*) FROM email_outbox WHERE "
        "created_at > now() - interval '24 hours' GROUP BY 1 ORDER BY "
        "2 DESC LIMIT 20;"
    )
    try:
        return await send_email(
            get_settings(),
            to=destination,
            subject=subject,
            body=body,
            html=f"<pre>{body}</pre>",
        )
    except Exception:
        log.exception("cost_canary.email_volume.email.exception")
        return False


async def run_cost_canary(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> CostCanaryStats:
    """Run one canary pass; emit klaxon on per-day or cumulative breach.

    MT-893: thresholds are env-tunable via :class:`BillingSettings`
    (``cost_canary_threshold_cents`` for the per-day cap,
    ``cost_canary_cumulative_threshold_cents`` for the 7-day rolling
    sum). Pre-fix the per-day cap was a hardcoded 100¢ and the rolling
    sum was unmonitored — a 50¢/day slow drip lived under the radar
    for weeks. The cumulative path catches that class of leak; the
    daily path retains the legacy "spike" semantics.

    Args:
        session: live :class:`AsyncSession`. Caller owns the transaction
            (the scheduler wrapper commits).
        now: clock override (used by the unit test to seed deterministic
            rows in a known window).

    Returns:
        :class:`CostCanaryStats` — the breach summary, including the
        cumulative-window rollup so the operator can see at a glance
        whether the alarm fired on a spike, a drip, or both.
    """
    eval_now = now or datetime.now(UTC)
    since = eval_now - timedelta(days=_CANARY_WINDOW_DAYS)
    rows = await _query_canary_rows(session, since=since)

    daily_threshold, cumulative_threshold = _resolve_thresholds()
    breaches = [r for r in rows if r.unfunded > daily_threshold]
    max_unfunded = max((r.unfunded for r in rows), default=0)
    cumulative_unfunded = sum(r.unfunded for r in rows if r.unfunded > 0)
    cumulative_breach = cumulative_unfunded > cumulative_threshold

    # MT-893: log the threshold in use every pass so an operator can
    # spot a misconfigured override at a glance ("why did the canary
    # stay quiet during the leak?" → the env override was 10x too high).
    log.info(
        "cost_canary.threshold_in_use daily_threshold_cents=%d "
        "cumulative_threshold_cents=%d window_days=%d",
        daily_threshold,
        cumulative_threshold,
        _CANARY_WINDOW_DAYS,
    )

    # MT-219: independent outbound-email volume canary. Runs every pass
    # so even a quiet cost day still trips on a magic-link spray.
    email_since = eval_now - timedelta(hours=_EMAIL_VOLUME_WINDOW_HOURS)
    email_volume = await _count_recent_email_outbox(session, since=email_since)
    email_volume_breach = email_volume > _EMAIL_VOLUME_THRESHOLD_24H

    stats = CostCanaryStats(
        rows_touched=len(breaches),
        breach_days=[r.day.date().isoformat() for r in breaches if r.day is not None],
        max_unfunded_cents=max_unfunded,
        email_sent=False,
        email_volume_24h=email_volume,
        email_volume_breach=email_volume_breach,
        cumulative_unfunded_cents=cumulative_unfunded,
        cumulative_breach=cumulative_breach,
    )

    if email_volume_breach:
        log.critical(
            "cost_canary.email_volume_breach window_h=%d count=%d threshold=%d",
            _EMAIL_VOLUME_WINDOW_HOURS,
            email_volume,
            _EMAIL_VOLUME_THRESHOLD_24H,
        )
        await _send_email_volume_alert(
            volume=email_volume,
            window_hours=_EMAIL_VOLUME_WINDOW_HOURS,
        )

    if not breaches and not cumulative_breach:
        log.info(
            "cost_canary.quiet window_days=%d max_unfunded=%d "
            "cumulative_unfunded=%d email_volume_24h=%d",
            _CANARY_WINDOW_DAYS,
            max_unfunded,
            cumulative_unfunded,
            email_volume,
        )
        return stats

    if breaches:
        log.critical(
            "cost_canary.unfunded_breach window_days=%d breach_days=%s "
            "max_unfunded_cents=%d threshold_cents=%d",
            _CANARY_WINDOW_DAYS,
            stats.breach_days,
            max_unfunded,
            daily_threshold,
        )
    if cumulative_breach:
        log.critical(
            "cost_canary.cumulative_breach window_days=%d "
            "cumulative_unfunded_cents=%d threshold_cents=%d",
            _CANARY_WINDOW_DAYS,
            cumulative_unfunded,
            cumulative_threshold,
        )
    await _write_admin_audit_row(
        session,
        breach_days=breaches,
        max_unfunded=max_unfunded,
        threshold_cents=daily_threshold,
        cumulative_unfunded_cents=cumulative_unfunded,
        cumulative_threshold_cents=cumulative_threshold,
        cumulative_breach=cumulative_breach,
    )
    stats.email_sent = await _send_resend_email(
        breach_days=breaches,
        max_unfunded=max_unfunded,
        threshold_cents=daily_threshold,
        cumulative_unfunded_cents=cumulative_unfunded,
        cumulative_threshold_cents=cumulative_threshold,
        cumulative_breach=cumulative_breach,
    )
    return stats


__all__ = (
    "CostCanaryStats",
    "run_cost_canary",
)
