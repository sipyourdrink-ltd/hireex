"""Structured auth-flow telemetry (T-509).

Single source of truth for the magic-link login pipeline observability.
Every step in :mod:`api.routes.auth` emits one row through :func:`emit`;
each row carries a per-flow ``auth_trace_id`` that propagates from the
first ``POST /auth/login`` (or ``GET /auth/callback``) hit, through the
GET → POST callback handoff, into the GoTrue verify call, and out to the
session-cookie response. Operators grep one id end-to-end.

The store is process-local — Loki / Prometheus is the long-term truth;
this in-memory ring backs the ``/admin/auth-monitoring`` panel so the
operator sees "did the last 50 logins succeed" without a trip to the
log aggregator. Memory cost: ``_MAX_TRACES * ~600B ≈ 600KB`` worst case.

Privacy contract:

* Email is NEVER stored raw — only :func:`hash_email` (12-char SHA-256
  prefix); the same hash already used by MT-194 for log lines so the
  operator can correlate without a separate dictionary.
* IPs are masked to /24 for IPv4 and /48 for IPv6 before they land in
  any record.
* GoTrue tokens are never stored beyond a 6-char hash prefix.
* The ``auth_trace_id`` is NOT written into any client-readable cookie.
  It rides only:
    1. ``x-auth-trace-id`` response header (server-stamped, server-only).
    2. The ``trace_id_var`` log contextvar (server logs).
    3. A hidden form field on the GET ``/auth/callback`` HTML page,
       so the POST inherits the same id.
    4. The in-memory ring + Sentry tag.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, defaultdict, deque
import contextvars
from dataclasses import dataclass, field
from datetime import UTC, datetime
import ipaddress
import logging
import threading
import time
from typing import Any, Final, Literal
import uuid

from core.llm.safe_log import hash_email

logger = logging.getLogger("auth")

# ---------------------------------------------------------------------------
# Trace context
# ---------------------------------------------------------------------------

# Header name carried on every auth response so the operator can grep
# the same id from the browser's network panel through to the API logs.
AUTH_TRACE_ID_HEADER: Final[str] = "x-auth-trace-id"

auth_trace_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "auth_trace_id",
    default=None,
)


def new_auth_trace_id() -> str:
    """Return a fresh UUID v4 hex (32 chars) as the auth trace id."""
    return uuid.uuid4().hex


def get_auth_trace_id() -> str | None:
    """Return the current auth trace id, or ``None`` outside a flow."""
    return auth_trace_id_var.get()


def set_auth_trace_id(value: str | None) -> contextvars.Token[str | None]:
    """Bind ``value`` to the contextvar; return a token for ``reset``."""
    return auth_trace_id_var.set(value)


# ---------------------------------------------------------------------------
# PII masking
# ---------------------------------------------------------------------------


def mask_ip(ip: str | None) -> str:
    """Return a privacy-safe masked form of ``ip``.

    IPv4 → ``a.b.c.0`` (/24); IPv6 → ``aaaa:bbbb:cccc::`` (/48). Any
    parse error degrades to the empty string so a malformed XFF cannot
    poison the audit row.
    """
    if not ip:
        return ""
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return ""
    if isinstance(addr, ipaddress.IPv4Address):
        net = ipaddress.ip_network(f"{addr}/24", strict=False)
        return str(net.network_address)
    net = ipaddress.ip_network(f"{addr}/48", strict=False)
    return str(net.network_address)


def short_token_hash(token: str | None) -> str:
    """Return a 6-char SHA-256 prefix of ``token`` for safe logging."""
    if not token:
        return ""
    from hashlib import sha256

    return sha256(token.encode("utf-8")).hexdigest()[:6]


# ---------------------------------------------------------------------------
# Outcome buckets — codified once so the rollup query in the admin
# panel and the alarm dispatcher agree on the same labels.
# ---------------------------------------------------------------------------

Outcome = Literal[
    "accepted",  # 2xx — happy path
    "rate_limited",  # 429 — per-email or per-ip cap
    "gotrue_5xx",  # GoTrue /otp or /verify returned 5xx
    "gotrue_4xx",  # GoTrue rejected the request (bad email, etc.)
    "token_expired",  # /verify returned 401 because token is stale
    "state_mismatch",  # POST callback double-submit failed (CSRF guard)
    "cookie_invalid",  # session cookie rejected post-set
    "transport_error",  # httpx exception talking to GoTrue
    "unknown",  # uncategorised — investigate
]

OUTCOME_BUCKETS: tuple[Outcome, ...] = (
    "accepted",
    "rate_limited",
    "gotrue_5xx",
    "gotrue_4xx",
    "token_expired",
    "state_mismatch",
    "cookie_invalid",
    "transport_error",
    "unknown",
)


# ---------------------------------------------------------------------------
# Event types — tight enum so the operator can pivot on a finite set.
# ---------------------------------------------------------------------------

EventType = Literal[
    "auth.login.received",
    "auth.login.gotrue_call",
    "auth.login.outcome",
    "auth.callback.received",
    "auth.callback.continue_rendered",
    "auth.callback.posted",
    "auth.callback.gotrue_verify",
    "auth.callback.session_set",
    "auth.callback.outcome",
    "auth.replay.synthetic",
]


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class AuthStep:
    """One step in an auth flow — one log line, one ring entry."""

    event: EventType
    ts: float
    auth_trace_id: str
    fields: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AuthTrace:
    """Aggregate view of a single login attempt — keyed by trace_id.

    Built lazily as steps land via :func:`emit`. The admin panel renders
    one row per :class:`AuthTrace` so the operator can see "step
    timeline + final outcome + total elapsed".
    """

    auth_trace_id: str
    started_at: float
    steps: list[AuthStep] = field(default_factory=list)
    outcome: Outcome | None = None
    final_status: int | None = None
    elapsed_ms: float | None = None
    email_hash: str = ""
    ip_masked: str = ""

    @property
    def step_count(self) -> int:
        return len(self.steps)

    @property
    def last_event(self) -> EventType | None:
        return self.steps[-1].event if self.steps else None


# ---------------------------------------------------------------------------
# Ring + rollups
# ---------------------------------------------------------------------------

_MAX_TRACES: Final[int] = 200  # last 200 traces in memory
_MAX_OUTCOME_WINDOW_S: Final[int] = 24 * 3600  # 24 h rolling outcome buckets
_MAX_SPARKLINE_BUCKETS: Final[int] = 60  # last 60 minutes
_CLICK_TIME_WINDOW_S: Final[int] = 6 * 3600  # 6 h click-time tracker

# Lock guards every mutation; the path is hot only on auth flows so a
# single threading.Lock is fine — we are not in a per-request fast path
# for unrelated traffic.
_lock = threading.Lock()

# Ordered map: auth_trace_id -> AuthTrace; pruned when oversized.
_traces: OrderedDict[str, AuthTrace] = OrderedDict()

# Per-bucket counters with timestamps so a 5-min / 24-h rolling rate is
# trivial. Each entry is ``(unix_ts, bucket)``.
_outcome_log: deque[tuple[float, Outcome]] = deque(maxlen=10_000)

# GoTrue 5xx tracker — separate so the alarm dispatcher can compute a
# 1/min rate without scanning the whole outcome log.
_gotrue_5xx_log: deque[float] = deque(maxlen=2_000)

# Click-time tracker — pairs of (link-sent ts, link-clicked ts). A
# login.gotrue_call success starts the timer; the next callback.received
# closes it for the same email_hash.
_email_link_sent: dict[str, float] = {}
_click_time_log: deque[tuple[float, float]] = deque(maxlen=2_000)

# Trace start ts per minute bucket — drives the 60-min sparkline.
_minute_buckets: deque[tuple[int, int]] = deque(maxlen=120)  # (epoch_min, count)


def _prune_traces_locked() -> None:
    """Drop oldest traces beyond :data:`_MAX_TRACES`. Caller holds the lock."""
    while len(_traces) > _MAX_TRACES:
        _traces.popitem(last=False)


def _prune_outcome_log_locked(now: float) -> None:
    """Trim entries older than :data:`_MAX_OUTCOME_WINDOW_S` (caller holds lock)."""
    cutoff = now - _MAX_OUTCOME_WINDOW_S
    while _outcome_log and _outcome_log[0][0] < cutoff:
        _outcome_log.popleft()
    while _gotrue_5xx_log and _gotrue_5xx_log[0] < cutoff:
        _gotrue_5xx_log.popleft()
    cutoff_click = now - _CLICK_TIME_WINDOW_S
    while _click_time_log and _click_time_log[0][0] < cutoff_click:
        _click_time_log.popleft()
    cutoff_min = int(now / 60) - _MAX_SPARKLINE_BUCKETS
    while _minute_buckets and _minute_buckets[0][0] < cutoff_min:
        _minute_buckets.popleft()


def _bump_minute_bucket_locked(now: float) -> None:
    """Increment the current-minute trace counter (caller holds lock)."""
    minute = int(now / 60)
    if _minute_buckets and _minute_buckets[-1][0] == minute:
        last_min, last_count = _minute_buckets[-1]
        _minute_buckets[-1] = (last_min, last_count + 1)
        return
    _minute_buckets.append((minute, 1))


# ---------------------------------------------------------------------------
# emit() — single entry point for every auth step
# ---------------------------------------------------------------------------


def emit(
    event: EventType,
    *,
    auth_trace_id: str | None = None,
    outcome: Outcome | None = None,
    status: int | None = None,
    duration_ms: float | None = None,
    email: str | None = None,
    email_hash_override: str | None = None,
    ip: str | None = None,
    token: str | None = None,
    extra: dict[str, Any] | None = None,
) -> str:
    """Log + ring + Sentry-tag one auth-flow step.

    Args:
        event: One of the :data:`EventType` literals.
        auth_trace_id: Caller-supplied id; falls back to the contextvar
            and finally a fresh UUID v4 hex when both are unset (the
            very first hit on a new login).
        outcome: Optional bucket — only ``auth.*.outcome`` events should
            populate this; the alarm dispatcher rolls up only outcome
            events, so a stray earlier-step ``outcome`` would skew rates.
        status: HTTP status of the upstream / our response.
        duration_ms: Step latency.
        email: Raw email — hashed via :func:`hash_email` before storage.
        email_hash_override: Pre-computed hash (e.g. when the caller
            already has a hash in scope and wants to avoid hashing twice).
        ip: Raw client IP — masked via :func:`mask_ip` before storage.
        token: Token-shaped value (magic-link token, JWT) — short-hashed
            via :func:`short_token_hash` before storage.
        extra: Free-form fields appended verbatim onto the JSON line.

    Returns:
        The resolved ``auth_trace_id`` so a caller without one in scope
        can stamp it onto the response header / hidden form field.
    """
    tid = auth_trace_id or get_auth_trace_id() or new_auth_trace_id()
    now = time.time()
    eh = (email_hash_override or hash_email(email or "")).strip()
    ip_m = mask_ip(ip)
    th = short_token_hash(token)
    extras = dict(extra or {})

    # Build the structured log line. The JSON formatter (MT-193) picks
    # up ``auth_trace_id`` via ``extra`` and emits it on the JSON record.
    log_extra: dict[str, Any] = {
        "auth_trace_id": tid,
        "auth_event": event,
    }
    if eh:
        log_extra["email_hash"] = eh
    if ip_m:
        log_extra["ip_masked"] = ip_m
    if th:
        log_extra["token_hash"] = th
    if status is not None:
        log_extra["status"] = status
    if duration_ms is not None:
        log_extra["duration_ms"] = round(duration_ms, 2)
    if outcome:
        log_extra["outcome"] = outcome
    log_extra.update(extras)

    # Compose a grep-friendly message body. The structured ``extra`` is
    # the source of truth; the message body is for ``tail -f | grep``
    # operators on a vanilla terminal.
    parts = [event]
    if status is not None:
        parts.append(f"status={status}")
    if duration_ms is not None:
        parts.append(f"duration_ms={duration_ms:.0f}")
    if outcome:
        parts.append(f"outcome={outcome}")
    if eh:
        parts.append(f"email_hash={eh}")
    if ip_m:
        parts.append(f"ip={ip_m}")
    if th:
        parts.append(f"token_hash={th}")
    for key, value in extras.items():
        parts.append(f"{key}={value}")
    message = " ".join(parts)
    logger.info(message, extra=log_extra)

    # Best-effort Sentry tag so a stack trace ties back to one trace_id.
    try:
        import sentry_sdk

        sentry_sdk.set_tag("auth_trace_id", tid)
    except Exception:
        pass

    step = AuthStep(event=event, ts=now, auth_trace_id=tid, fields=log_extra.copy())

    with _lock:
        trace = _traces.get(tid)
        if trace is None:
            trace = AuthTrace(
                auth_trace_id=tid,
                started_at=now,
                email_hash=eh,
                ip_masked=ip_m,
            )
            _traces[tid] = trace
            _bump_minute_bucket_locked(now)
        else:
            # Preserve already-known PII-safe fields if not re-supplied
            # this round so the rollup keeps the first observation.
            if eh and not trace.email_hash:
                trace.email_hash = eh
            if ip_m and not trace.ip_masked:
                trace.ip_masked = ip_m
            # Touch order so LRU pruning prefers truly old traces.
            _traces.move_to_end(tid)
        trace.steps.append(step)
        if event.endswith(".outcome") and outcome is not None:
            trace.outcome = outcome
            trace.final_status = status
            trace.elapsed_ms = (now - trace.started_at) * 1000
            _outcome_log.append((now, outcome))
            if outcome == "gotrue_5xx":
                _gotrue_5xx_log.append(now)

        # Click-time tracker: link-sent on a successful otp call,
        # link-clicked on the next callback.received with the same
        # email_hash. The mapping is best-effort — if the user never
        # comes back the entry is GC'd by :func:`_prune_outcome_log_locked`
        # via the click_time_log window.
        if (
            event == "auth.login.gotrue_call"
            and status is not None
            and 200 <= status < 300
        ):
            if eh:
                _email_link_sent[eh] = now
        elif event == "auth.callback.received" and eh:
            sent_ts = _email_link_sent.pop(eh, None)
            if sent_ts is not None:
                _click_time_log.append((sent_ts, now))

        _prune_traces_locked()
        _prune_outcome_log_locked(now)

    # Schedule the alarm evaluator. The dispatcher itself is throttled
    # so a hot-fire path is cheap (one dict lookup + ts compare).
    if event.endswith(".outcome") and outcome is not None:
        _maybe_schedule_alarm_eval()

    return tid


# ---------------------------------------------------------------------------
# Read helpers — consumed by /admin/auth-monitoring routes.
# ---------------------------------------------------------------------------


def recent_traces(limit: int = 50) -> list[AuthTrace]:
    """Return the last ``limit`` traces, newest first."""
    with _lock:
        return list(_traces.values())[-limit:][::-1]


def get_trace(auth_trace_id: str) -> AuthTrace | None:
    """Return the trace with ``auth_trace_id`` or ``None``."""
    with _lock:
        return _traces.get(auth_trace_id)


def outcome_rates(window_s: int = 24 * 3600) -> dict[str, dict[str, float | int]]:
    """Return per-outcome counts + share over the last ``window_s`` seconds.

    Returns:
        ``{bucket: {"count": int, "share": float}}`` for every
        :data:`OUTCOME_BUCKETS` entry. ``share`` is ``count / total`` and
        defaults to ``0.0`` for an empty window so the operator panel
        renders flat-zero stripes instead of ``NaN``.
    """
    now = time.time()
    cutoff = now - window_s
    with _lock:
        snapshot = [(ts, b) for ts, b in _outcome_log if ts >= cutoff]
    total = len(snapshot)
    counts: dict[str, int] = dict.fromkeys(OUTCOME_BUCKETS, 0)
    for _, bucket in snapshot:
        counts[bucket] = counts.get(bucket, 0) + 1
    out: dict[str, dict[str, float | int]] = {}
    for bucket, count in counts.items():
        share = (count / total) if total else 0.0
        out[bucket] = {"count": count, "share": round(share, 4)}
    out["_total"] = {"count": total, "share": 1.0 if total else 0.0}
    return out


# MT-506: buckets that mean "the auth pipeline is WORKING AS DESIGNED"
# — they are explicitly excluded from the fail-rate numerator so the
# on-call alarm doesn't fire on a small enumerator surge or on the L1-
# L4 anti-scanner gate doing exactly what it was built for. A separate
# informational alarm (``_evaluate_rate_limited_spike``) covers a
# genuine surge.
_NON_FAILURE_BUCKETS: frozenset[str] = frozenset(
    {"accepted", "rate_limited", "state_mismatch"},
)


def fail_rate(window_s: int = 5 * 60) -> tuple[float, int, int]:
    """Return ``(fail_share, fail_count, total_count)`` over ``window_s``.

    MT-506: "fail" is everything NOT in :data:`_NON_FAILURE_BUCKETS`.
    Sweeping ``rate_limited`` / ``state_mismatch`` into the failing
    pile pages on-call on every organic burst (a user mistyping their
    email five times, the L1-L4 anti-scanner gate doing its job).
    Used by the alarm dispatcher (T-509: > 20 % over 5 min → page).
    """
    now = time.time()
    cutoff = now - window_s
    with _lock:
        snapshot = [b for ts, b in _outcome_log if ts >= cutoff]
    total = len(snapshot)
    if total == 0:
        return 0.0, 0, 0
    fails = sum(1 for b in snapshot if b not in _NON_FAILURE_BUCKETS)
    return fails / total, fails, total


def rate_limited_count(window_s: int = 5 * 60) -> int:
    """Return the count of ``rate_limited`` outcomes over ``window_s``.

    MT-506: the rate-limit-spike alarm reads this directly so the alert
    body can quote the raw count without re-walking the outcome log.
    """
    now = time.time()
    cutoff = now - window_s
    with _lock:
        return sum(1 for ts, b in _outcome_log if ts >= cutoff and b == "rate_limited")


def fail_breakdown(window_s: int = 5 * 60) -> dict[str, int]:
    """Return per-bucket counts (every non-empty bucket) over ``window_s``.

    MT-506: the on-call alarm body shows ALL non-zero buckets so the
    operator paged at 3am sees the actual distribution at a glance.
    Non-failure buckets (``rate_limited`` / ``state_mismatch``) are
    included here for context — the alarm dispatcher already excluded
    them from the page-trigger predicate.
    """
    now = time.time()
    cutoff = now - window_s
    counts: dict[str, int] = defaultdict(int)
    with _lock:
        for ts, bucket in _outcome_log:
            if ts >= cutoff:
                counts[bucket] += 1
    return dict(counts)


def gotrue_5xx_rate_per_min(window_s: int = 60) -> float:
    """Return GoTrue ``/verify`` 5xx rate per minute over ``window_s`` seconds."""
    now = time.time()
    cutoff = now - window_s
    with _lock:
        count = sum(1 for ts in _gotrue_5xx_log if ts >= cutoff)
    minutes = max(window_s / 60.0, 1e-6)
    return count / minutes


def median_click_time_seconds(window_s: int = 5 * 60) -> float | None:
    """Return median time-from-link-sent to link-clicked over ``window_s``.

    A rough proxy for "did the user receive the email" — a > 30 min
    median for 3 consecutive 5-min windows means deliverability is
    likely degraded.

    Returns:
        Median seconds, or ``None`` when the window has no closed pairs.
    """
    now = time.time()
    cutoff = now - window_s
    with _lock:
        deltas = sorted(
            click - sent
            for sent, click in _click_time_log
            if sent >= cutoff or click >= cutoff
        )
    if not deltas:
        return None
    mid = len(deltas) // 2
    if len(deltas) % 2 == 1:
        return float(deltas[mid])
    return float((deltas[mid - 1] + deltas[mid]) / 2.0)


def sparkline_60min() -> list[int]:
    """Return a 60-bucket array of trace counts per minute (oldest first)."""
    now_min = int(time.time() / 60)
    with _lock:
        bucket_map: dict[int, int] = dict(_minute_buckets)
    return [bucket_map.get(now_min - 59 + i, 0) for i in range(60)]


# ---------------------------------------------------------------------------
# Alarm dispatcher integration — late-bound to avoid an import cycle
# (auth_alarms imports from this module).
# ---------------------------------------------------------------------------


def _maybe_schedule_alarm_eval() -> None:
    """Fire-and-forget evaluator scheduled on the running loop, if any.

    The alarm dispatcher is async (HTTP POST to Resend); calling it from
    the synchronous emit path means we either block the request thread
    or schedule onto the loop. We choose schedule when a loop is running
    (the FastAPI request path always has one); otherwise we silently
    skip — alarms can also be triggered by the periodic sweep from the
    APScheduler maintenance loop.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    try:
        from core.observability.auth_alarms import evaluate_and_dispatch

        loop.create_task(evaluate_and_dispatch())
    except Exception as exc:
        logger.debug("auth_alarms.schedule_failed err=%s", exc)


# ---------------------------------------------------------------------------
# Test helper — not called from production paths.
# ---------------------------------------------------------------------------


def reset_state_for_tests() -> None:
    """Drop every retained event + counter (test-only)."""
    with _lock:
        _traces.clear()
        _outcome_log.clear()
        _gotrue_5xx_log.clear()
        _email_link_sent.clear()
        _click_time_log.clear()
        _minute_buckets.clear()


def trace_to_dict(trace: AuthTrace) -> dict[str, Any]:
    """Project an :class:`AuthTrace` to a JSON-safe dict for the panel."""
    return {
        "auth_trace_id": trace.auth_trace_id,
        "started_at": datetime.fromtimestamp(
            trace.started_at,
            tz=UTC,
        ).isoformat(),
        "step_count": trace.step_count,
        "last_event": trace.last_event,
        "outcome": trace.outcome,
        "final_status": trace.final_status,
        "elapsed_ms": (
            round(trace.elapsed_ms, 1) if trace.elapsed_ms is not None else None
        ),
        "email_hash": trace.email_hash,
        "ip_masked": trace.ip_masked,
        "steps": [
            {
                "event": step.event,
                "ts": datetime.fromtimestamp(
                    step.ts,
                    tz=UTC,
                ).isoformat(),
                "fields": {
                    k: v for k, v in step.fields.items() if k not in {"auth_trace_id"}
                },
            }
            for step in trace.steps
        ],
    }


__all__ = (
    "AUTH_TRACE_ID_HEADER",
    "OUTCOME_BUCKETS",
    "AuthStep",
    "AuthTrace",
    "EventType",
    "Outcome",
    "auth_trace_id_var",
    "emit",
    "fail_rate",
    "get_auth_trace_id",
    "get_trace",
    "gotrue_5xx_rate_per_min",
    "hash_email",
    "mask_ip",
    "median_click_time_seconds",
    "new_auth_trace_id",
    "outcome_rates",
    "recent_traces",
    "reset_state_for_tests",
    "set_auth_trace_id",
    "short_token_hash",
    "sparkline_60min",
    "trace_to_dict",
)
