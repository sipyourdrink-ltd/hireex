"""Auth-flow alarm dispatcher (T-509).

Three alarms, all paged via the existing Resend on-call email
(``settings.observability.oncall_email``):

* **fail_rate** — fail-rate (non-``accepted`` outcomes) > 20 % over 5
  minutes. Fires once per cooldown so a stuck pipe does not flood the
  inbox.
* **click_time** — median click-time > 30 minutes for 3 consecutive
  5-minute windows. Strong signal that email delivery is degraded
  (Resend bounce, DMARC issue, GoTrue mailer misconfig).
* **gotrue_5xx** — GoTrue ``/verify`` 5xx rate > 1 / minute (1-minute
  rolling window).

Each alarm is independently throttled (1-hour cooldown by default) and
mirrors the pattern in :mod:`core.maintenance.alert_dispatcher` so the
operator's mental model stays consistent.

Wired in three places:

1. :func:`evaluate_and_dispatch` is called from the auth_events emit()
   on every outcome event (fire-and-forget, scheduled on the loop).
2. The maintenance scheduler ticks it every 5 minutes regardless so a
   silent pipe (no traffic at all → no emit() calls) still gets a
   click-time / fail-rate evaluation.
3. The replay endpoint calls it directly so the operator sees alarms
   re-evaluate on demand.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import logging
import time
from typing import Final, Literal

from core.observability.auth_events import (
    fail_breakdown,
    fail_rate,
    gotrue_5xx_rate_per_min,
    median_click_time_seconds,
    rate_limited_count,
)

log = logging.getLogger(__name__)

AlarmName = Literal[
    "fail_rate",
    "click_time",
    "gotrue_5xx",
    "rate_limited_spike",
]


# ---------------------------------------------------------------------------
# Thresholds — single source of truth, also surfaced verbatim on
# ``GET /admin/auth-monitoring/alarms`` so the panel can render the
# active rule next to the live value.
# ---------------------------------------------------------------------------

FAIL_RATE_THRESHOLD: Final[float] = 0.20  # 20 %
FAIL_RATE_WINDOW_S: Final[int] = 5 * 60  # 5 minutes
FAIL_RATE_MIN_SAMPLES: Final[int] = 5  # avoid panicking on 1/2 fails

CLICK_TIME_THRESHOLD_S: Final[float] = 30 * 60  # 30 minutes
CLICK_TIME_CONSECUTIVE_WINDOWS: Final[int] = 3  # over 3x 5-min windows

GOTRUE_5XX_THRESHOLD_PER_MIN: Final[float] = 1.0  # > 1/min

# Per-alarm cooldown so we don't flood the on-call inbox with the same
# breach. One hour mirrors the maintenance alert dispatcher's window.
ALARM_COOLDOWN_S: Final[float] = 3600.0


# ---------------------------------------------------------------------------
# State — process-local. Pod restart re-arms every alarm; the resulting
# duplicate page is a known acceptable cost.
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class AlarmState:
    """In-memory state for one alarm rule."""

    last_paged_ts: float = 0.0
    consecutive_breaches: int = 0
    # Surface fields for the admin panel — last evaluation result.
    last_eval_ts: float = 0.0
    last_value: float | None = None
    last_breached: bool = False


_state: dict[AlarmName, AlarmState] = {
    "fail_rate": AlarmState(),
    "click_time": AlarmState(),
    "gotrue_5xx": AlarmState(),
    # MT-506: informational spike alarm — fires on > 50 rate-limited
    # outcomes / 5 min so a genuine enumerator surge surfaces, just on
    # a different channel than the fail-rate page.
    "rate_limited_spike": AlarmState(),
}

# MT-506: spike threshold + window match the fail-rate evaluator's
# 5-min slice so the operator can correlate.
RATE_LIMITED_SPIKE_THRESHOLD: Final[int] = 50


@dataclass(slots=True)
class AlarmEvaluation:
    """Outcome of one :func:`evaluate_and_dispatch` pass."""

    fired: list[AlarmName] = field(default_factory=list)
    skipped_throttle: list[AlarmName] = field(default_factory=list)


def _state_for(name: AlarmName) -> AlarmState:
    """Return the mutable state for ``name`` — never raises."""
    return _state[name]


def _should_page(name: AlarmName, *, now: float) -> bool:
    """Return ``True`` when the cooldown window for ``name`` has elapsed."""
    last = _state_for(name).last_paged_ts
    return (now - last) >= ALARM_COOLDOWN_S


# ---------------------------------------------------------------------------
# Email send — late-bound on settings so a missing config degrades to a
# log line rather than blocking the request that scheduled this task.
# ---------------------------------------------------------------------------


async def _send_oncall_email(
    name: AlarmName,
    subject: str,
    html: str,
) -> bool:
    """Enqueue an on-call alert via the durable email_outbox.

    MT-633: previously POSTed direct to ``api.resend.com/emails`` —
    transient 5xx → silent drop, no retry; ``email_suppressions`` not
    consulted; no ``List-Unsubscribe`` header → Gmail/Yahoo reputation
    penalty on the whole sending domain. The send now goes through
    :func:`core.admin.email_client.send_email`, which:

    * INSERTs into ``email_outbox`` with exponential back-off on
      transient failures;
    * short-circuits on an ``email_suppressions`` row with a
      ``last_error='suppressed'`` audit;
    * attaches RFC 8058 ``List-Unsubscribe`` headers via
      ``list_unsubscribe_headers``.

    Passes ``session=None`` so the helper opens a short-lived session —
    auth alarms run from a fire-and-forget ``asyncio.create_task``
    that has no caller-owned txn.
    """
    try:
        from core.config import get_settings

        settings = get_settings()
        oncall = (settings.observability.oncall_email or "").strip()
        resend = settings.resend
    except Exception as exc:
        log.warning("auth_alarm.config_failed name=%s err=%s", name, exc)
        return False
    if not oncall or not resend.api_key:
        log.info(
            "auth_alarm.skip name=%s reason=%s",
            name,
            "no_oncall_email" if not oncall else "no_resend_key",
        )
        return False
    try:
        # MT-633: omit ``body`` so ``send_email`` derives the text mirror
        # from the HTML via ``html_to_text``; passing ``body=html`` here
        # bypasses that derivation and ships raw HTML markup as the text
        # alternative (Spamassassin's MIME_HTML_ONLY adjacent failure).
        from core.admin.email_client import (
            html_to_text,
            send_email,
        )

        sent = await send_email(
            settings,
            to=oncall,
            subject=subject,
            body=html_to_text(html),
            html=html,
            session=None,
        )
    except Exception as exc:
        log.warning("auth_alarm.send_exc name=%s err=%s", name, exc)
        return False
    if sent:
        log.info("auth_alarm.queued name=%s to=%s", name, oncall)
    return bool(sent)


# ---------------------------------------------------------------------------
# Evaluators — one per alarm. Each updates AlarmState.last_* so the
# admin panel can render the live values regardless of whether the
# threshold was breached.
# ---------------------------------------------------------------------------


async def _evaluate_fail_rate(
    *,
    now: float,
    evaluation: AlarmEvaluation,
) -> None:
    """Fire on > 20 % fail rate over 5 min (with a minimum sample size)."""
    state = _state_for("fail_rate")
    share, fails, total = fail_rate(window_s=FAIL_RATE_WINDOW_S)
    state.last_eval_ts = now
    state.last_value = share
    breached = total >= FAIL_RATE_MIN_SAMPLES and share > FAIL_RATE_THRESHOLD
    state.last_breached = breached
    if not breached:
        return
    if not _should_page("fail_rate", now=now):
        evaluation.skipped_throttle.append("fail_rate")
        return
    # MT-506: embed per-bucket counts in the body so the on-call
    # operator paged at 3am sees the actual failure pattern at a
    # glance instead of just "fail-rate above threshold".
    breakdown = fail_breakdown(window_s=FAIL_RATE_WINDOW_S)
    breakdown_html = "".join(
        f"<li><code>{name}={count}</code></li>"
        for name, count in sorted(breakdown.items(), key=lambda kv: -kv[1])
    )
    sent = await _send_oncall_email(
        "fail_rate",
        subject=(
            f"[HireEx alert] auth fail-rate {share:.0%} ({fails}/{total} over 5m)"
        ),
        html=(
            f"<h2>Auth fail-rate above threshold</h2>"
            f"<p><b>Share:</b> {share:.1%}<br>"
            f"<b>Failed:</b> {fails} / <b>Total:</b> {total} (5 min window)<br>"
            f"<b>Threshold:</b> {FAIL_RATE_THRESHOLD:.0%}</p>"
            f"<p><b>Bucket breakdown (5 min):</b></p>"
            f"<ul>{breakdown_html or '<li>(empty window)</li>'}</ul>"
            f"<p>Open <code>/admin/auth-monitoring</code> and grep "
            f"<code>auth.callback.outcome</code> for the failing trace ids.</p>"
        ),
    )
    state.last_paged_ts = now
    if sent:
        evaluation.fired.append("fail_rate")


async def _evaluate_rate_limited_spike(
    *,
    now: float,
    evaluation: AlarmEvaluation,
) -> None:
    """Informational alarm — fires on a genuine enumerator burst (MT-506).

    Distinct from the fail-rate page because the limiter doing its job
    is NOT a failure; we still want the operator notified so they can
    pivot the firewall / pin a CIDR. Same email channel; subject
    prefixed with ``[INFO]`` so triage rules can route to a quieter
    inbox.
    """
    state = _state_for("rate_limited_spike")
    count = rate_limited_count(window_s=FAIL_RATE_WINDOW_S)
    state.last_eval_ts = now
    state.last_value = float(count)
    breached = count > RATE_LIMITED_SPIKE_THRESHOLD
    state.last_breached = breached
    if not breached:
        return
    if not _should_page("rate_limited_spike", now=now):
        evaluation.skipped_throttle.append("rate_limited_spike")
        return
    sent = await _send_oncall_email(
        "rate_limited_spike",
        subject=(f"[HireEx INFO] rate_limited spike ({count} hits over 5m)"),
        html=(
            f"<h2>Auth rate-limit spike</h2>"
            f"<p><b>Hits:</b> {count} (5 min window)<br>"
            f"<b>Threshold:</b> {RATE_LIMITED_SPIKE_THRESHOLD}</p>"
            f"<p>The limiter is doing its job — informational only. "
            f"If the spike persists for &gt; 30 min consider a manual "
            f"firewall block on the offending /48.</p>"
        ),
    )
    state.last_paged_ts = now
    if sent:
        evaluation.fired.append("rate_limited_spike")


async def _evaluate_click_time(
    *,
    now: float,
    evaluation: AlarmEvaluation,
) -> None:
    """Fire on > 30 min median click-time for 3 consecutive 5-min windows."""
    state = _state_for("click_time")
    median_s = median_click_time_seconds(window_s=FAIL_RATE_WINDOW_S)
    state.last_eval_ts = now
    state.last_value = median_s
    if median_s is None:
        # No closed click pairs in the window — treat as "no breach"
        # so an idle pipe doesn't accumulate consecutive_breaches.
        state.consecutive_breaches = 0
        state.last_breached = False
        return
    breached_window = median_s > CLICK_TIME_THRESHOLD_S
    state.last_breached = breached_window
    if breached_window:
        state.consecutive_breaches += 1
    else:
        state.consecutive_breaches = 0
    if state.consecutive_breaches < CLICK_TIME_CONSECUTIVE_WINDOWS:
        return
    if not _should_page("click_time", now=now):
        evaluation.skipped_throttle.append("click_time")
        return
    sent = await _send_oncall_email(
        "click_time",
        subject=(
            f"[HireEx alert] median email click-time "
            f"{median_s / 60:.1f} min ({state.consecutive_breaches} windows)"
        ),
        html=(
            f"<h2>Email deliverability suspected</h2>"
            f"<p><b>Median click-time:</b> {median_s / 60:.1f} min<br>"
            f"<b>Threshold:</b> {CLICK_TIME_THRESHOLD_S / 60:.0f} min<br>"
            f"<b>Consecutive 5-min windows breached:</b> "
            f"{state.consecutive_breaches} "
            f"(needs {CLICK_TIME_CONSECUTIVE_WINDOWS})</p>"
            f"<p>Check Resend dashboard, GoTrue mailer logs, and the "
            f"<code>email_outbox</code> table for stuck rows.</p>"
        ),
    )
    state.last_paged_ts = now
    state.consecutive_breaches = 0
    if sent:
        evaluation.fired.append("click_time")


async def _evaluate_gotrue_5xx(
    *,
    now: float,
    evaluation: AlarmEvaluation,
) -> None:
    """Fire on GoTrue /verify 5xx rate > 1 / min."""
    state = _state_for("gotrue_5xx")
    rate = gotrue_5xx_rate_per_min(window_s=60)
    state.last_eval_ts = now
    state.last_value = rate
    breached = rate > GOTRUE_5XX_THRESHOLD_PER_MIN
    state.last_breached = breached
    if not breached:
        return
    if not _should_page("gotrue_5xx", now=now):
        evaluation.skipped_throttle.append("gotrue_5xx")
        return
    sent = await _send_oncall_email(
        "gotrue_5xx",
        subject=f"[HireEx alert] GoTrue /verify 5xx {rate:.1f}/min",
        html=(
            f"<h2>GoTrue verify endpoint degraded</h2>"
            f"<p><b>Rate:</b> {rate:.2f} 5xx / min<br>"
            f"<b>Threshold:</b> {GOTRUE_5XX_THRESHOLD_PER_MIN} / min</p>"
            f"<p>Container <code>gotrue</code> may be OOM, DB unreachable, "
            f"or upstream Postgres in failover. "
            f"<code>docker logs gotrue --tail=200</code>.</p>"
        ),
    )
    state.last_paged_ts = now
    if sent:
        evaluation.fired.append("gotrue_5xx")


async def evaluate_and_dispatch() -> AlarmEvaluation:
    """Evaluate every alarm; page the on-call once per cooldown.

    Returns:
        :class:`AlarmEvaluation` with the names of alarms that fired
        this pass and those skipped due to the per-alarm throttle.
    """
    now = time.time()
    evaluation = AlarmEvaluation()
    await _evaluate_fail_rate(now=now, evaluation=evaluation)
    await _evaluate_click_time(now=now, evaluation=evaluation)
    await _evaluate_gotrue_5xx(now=now, evaluation=evaluation)
    # MT-506: informational spike alarm — same channel, distinct
    # subject prefix.
    await _evaluate_rate_limited_spike(now=now, evaluation=evaluation)
    return evaluation


def state_snapshot() -> dict[str, dict[str, float | bool | None]]:
    """Return a JSON-safe snapshot of every alarm's last evaluation."""
    out: dict[str, dict[str, float | bool | None]] = {}
    for name, state in _state.items():
        out[name] = {
            "last_value": state.last_value,
            "last_eval_ts": state.last_eval_ts,
            "last_paged_ts": state.last_paged_ts,
            "last_breached": state.last_breached,
            "consecutive_breaches": state.consecutive_breaches,
            "cooldown_remaining_s": max(
                0.0,
                ALARM_COOLDOWN_S - (time.time() - state.last_paged_ts),
            ),
        }
    out["_thresholds"] = {  # type: ignore[assignment]
        "fail_rate": FAIL_RATE_THRESHOLD,
        "fail_rate_window_s": FAIL_RATE_WINDOW_S,
        "fail_rate_min_samples": FAIL_RATE_MIN_SAMPLES,
        "click_time_s": CLICK_TIME_THRESHOLD_S,
        "click_time_consecutive_windows": CLICK_TIME_CONSECUTIVE_WINDOWS,
        "gotrue_5xx_per_min": GOTRUE_5XX_THRESHOLD_PER_MIN,
        "cooldown_s": ALARM_COOLDOWN_S,
    }
    return out


def reset_state_for_tests() -> None:
    """Drop alarm state — test only."""
    for state in _state.values():
        state.last_paged_ts = 0.0
        state.last_eval_ts = 0.0
        state.last_value = None
        state.last_breached = False
        state.consecutive_breaches = 0


__all__ = (
    "ALARM_COOLDOWN_S",
    "CLICK_TIME_CONSECUTIVE_WINDOWS",
    "CLICK_TIME_THRESHOLD_S",
    "FAIL_RATE_MIN_SAMPLES",
    "FAIL_RATE_THRESHOLD",
    "FAIL_RATE_WINDOW_S",
    "GOTRUE_5XX_THRESHOLD_PER_MIN",
    "AlarmEvaluation",
    "AlarmName",
    "evaluate_and_dispatch",
    "reset_state_for_tests",
    "state_snapshot",
)
