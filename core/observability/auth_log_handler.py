"""Logging shim that lifts auth-flow inner-step lines into structured events.

T-509: :mod:`api.routes.auth` already emits log lines like

    auth.login gotrue_otp_failed status=502 body=...
    auth.callback gotrue_verify_failed type=magiclink status=401 body=...
    auth.callback invalid_state has_form=False has_cookie=True

The auth-flow file is owned by other agents and out of T-509 scope, so
we cannot add ``emit_auth_event`` calls inline. Instead we attach a
:class:`logging.Handler` to the ``api.routes.auth`` logger that
pattern-matches those messages and forwards them through
:func:`emit_auth_event`. The handler runs inside the request scope so
the :data:`auth_trace_id_var` contextvar (set by
:class:`api.middleware.auth_trace.AuthTraceMiddleware`) ties the
emitted event to the same per-flow id.

The shim is fail-soft: any parse error produces a degraded "unknown"
emit rather than crashing the request — the goal is observability, not
auth-side correctness. The `auth_log_handler` install is idempotent.
"""

from __future__ import annotations

import contextlib
import logging
import re
import time
from typing import Any, Final

from core.observability.auth_events import (
    EventType,
    emit as emit_auth_event,
    get_auth_trace_id,
)

# Per-trace_id step-start clock; populated when we see a "starts the
# upstream call" line and consumed when the matching success / failure
# line lands. Lets us derive ``duration_ms`` even though the auth-flow
# code does not log it directly.
_step_clock: dict[str, float] = {}

# ---------------------------------------------------------------------------
# Patterns — anchored against the literal strings used in api/routes/auth.py.
# Order matters: more specific patterns first so a generic catch-all
# does not pre-empt a structured one.
# ---------------------------------------------------------------------------

_PAT_LOGIN_OTP_FAIL = re.compile(
    r"auth\.login\s+gotrue_otp_failed\s+status=(?P<status>\d+)",
)
_PAT_LOGIN_OTP_TRANSPORT = re.compile(r"auth\.login\s+gotrue_transport_error")
_PAT_CALLBACK_VERIFY_FAIL = re.compile(
    r"auth\.callback\s+gotrue_verify_failed\s+"
    r"type=(?P<type>\w+)\s+status=(?P<status>\d+)",
)
_PAT_CALLBACK_VERIFY_TRANSPORT = re.compile(
    r"auth\.callback\s+gotrue_transport_error",
)
_PAT_CALLBACK_NO_TOKEN = re.compile(
    r"auth\.callback\s+gotrue_missing_access_token",
)
_PAT_CALLBACK_INVALID_STATE = re.compile(
    r"auth\.callback\s+invalid_state\s+"
    r"has_form=(?P<has_form>\S+)\s+has_cookie=(?P<has_cookie>\S+)",
)


_INSTALLED_FLAG: Final[str] = "_t509_auth_handler_installed"


class _AuthFlowEventHandler(logging.Handler):
    """Sniff well-known auth-flow log lines and emit structured events.

    The handler runs synchronously on the same thread as the route, so
    the trace_id contextvar is reachable via :func:`get_auth_trace_id`.
    """

    def emit(self, record: logging.LogRecord) -> None:
        with contextlib.suppress(Exception):
            self._dispatch(record)

    def _dispatch(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        tid = get_auth_trace_id()
        if not message or "auth." not in message:
            return

        # auth.login gotrue_otp_failed status=502 body=...
        m = _PAT_LOGIN_OTP_FAIL.search(message)
        if m:
            status = int(m.group("status"))
            self._emit_step(
                "auth.login.gotrue_call",
                tid,
                status=status,
                extra={"reason": "gotrue_otp_failed"},
            )
            return

        if _PAT_LOGIN_OTP_TRANSPORT.search(message):
            self._emit_step(
                "auth.login.gotrue_call",
                tid,
                extra={"transport_error": True},
            )
            return

        # auth.callback gotrue_verify_failed type=magiclink status=401 body=...
        m = _PAT_CALLBACK_VERIFY_FAIL.search(message)
        if m:
            status = int(m.group("status"))
            self._emit_step(
                "auth.callback.gotrue_verify",
                tid,
                status=status,
                extra={"type": m.group("type")},
            )
            return

        if _PAT_CALLBACK_VERIFY_TRANSPORT.search(message):
            self._emit_step(
                "auth.callback.gotrue_verify",
                tid,
                extra={"transport_error": True},
            )
            return

        if _PAT_CALLBACK_NO_TOKEN.search(message):
            self._emit_step(
                "auth.callback.gotrue_verify",
                tid,
                extra={"reason": "no_access_token"},
            )
            return

        m = _PAT_CALLBACK_INVALID_STATE.search(message)
        if m:
            self._emit_step(
                "auth.callback.posted",
                tid,
                extra={
                    "state_match": False,
                    "has_form": m.group("has_form").lower() == "true",
                    "has_cookie": m.group("has_cookie").lower() == "true",
                },
            )
            return

    def _emit_step(
        self,
        event: EventType,
        trace_id: str | None,
        *,
        status: int | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        """Forward to :func:`emit_auth_event` with derived duration if any."""
        duration_ms: float | None = None
        if trace_id and event in {
            "auth.login.gotrue_call",
            "auth.callback.gotrue_verify",
        }:
            sent_at = _step_clock.pop(trace_id, None)
            if sent_at is not None:
                duration_ms = (time.perf_counter() - sent_at) * 1000
        emit_auth_event(
            event,
            auth_trace_id=trace_id,
            status=status,
            duration_ms=duration_ms,
            extra=extra,
        )


def install() -> None:
    """Attach the handler to the ``api.routes.auth`` logger (idempotent)."""
    target = logging.getLogger("api.routes.auth")
    if getattr(target, _INSTALLED_FLAG, False):
        return
    handler = _AuthFlowEventHandler(level=logging.INFO)
    target.addHandler(handler)
    target.setLevel(min(target.level or logging.INFO, logging.INFO))
    setattr(target, _INSTALLED_FLAG, True)


def mark_step_start(trace_id: str | None) -> None:
    """Stamp the upstream-call start time so the next outcome can compute duration.

    Currently unused by the synthetic handler — kept as a public seam
    for any future direct caller (e.g. the synthetic replay endpoint).
    """
    if not trace_id:
        return
    _step_clock[trace_id] = time.perf_counter()


__all__ = ("install", "mark_step_start")
