"""Auth-flow trace-id middleware (T-509).

Contract:

* For every ``/auth/login`` POST and every ``/auth/callback`` (GET / POST)
  hit, mint a per-flow ``auth_trace_id`` (UUID v4 hex) and bind it to
  the :data:`core.observability.auth_events.auth_trace_id_var`
  contextvar. The id is stamped on the response as the
  ``x-auth-trace-id`` header so the operator can grep one id end-to-end.
* The id is **not** placed in any client-readable cookie — it rides
  the response header, the structured-log contextvar, and (for the
  GET→POST callback handoff) a hidden form field rewritten into the
  HTML body.
* For the GET→POST handoff: the GET response body has a placeholder
  ``<input type="hidden" name="auth_trace_id" value="">`` injected
  before ``</form>`` (the existing form already lives in
  :mod:`api.routes.auth`). On the POST we sniff the form field and
  re-bind the contextvar so the entire callback flow shares one id.
* This module is observability-only: it does not change auth
  semantics, cookie attrs, or any other auth-flow code path.

Design notes:

* Lives in middleware so :mod:`api.routes.auth` stays untouched
  (T-509 scope: "DO NOT TOUCH the actual auth flow code").
* Body rewriting is gated on ``content-type == text/html`` so
  ``302`` redirects, JSON responses, and any other shape stays
  byte-for-byte identical.
* :func:`emit_auth_event` is called pre-route for ``received``-class
  events and post-route for ``outcome``-class events; the inner steps
  (``gotrue_call``, ``gotrue_verify``, ``session_set``) are emitted
  by :mod:`core.observability.auth_log_handler` which sniffs the
  existing ``logger.warning("auth.callback gotrue_verify_failed …")``
  emissions on the auth logger.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from starlette.types import ASGIApp

from core.observability.auth_events import (
    AUTH_TRACE_ID_HEADER,
    auth_trace_id_var,
    emit as emit_auth_event,
    new_auth_trace_id,
    set_auth_trace_id,
)

if TYPE_CHECKING:
    from starlette.requests import Request

logger = logging.getLogger(__name__)

# Tracked auth surfaces. Anything not in this set passes through
# unchanged so the middleware is a no-op on the rest of the API.
_LOGIN_PATH = "/auth/login"
_CALLBACK_PATH = "/auth/callback"

# The HTML form rendered by ``GET /auth/callback`` lives in
# :mod:`api.routes.auth` (the static ``_CALLBACK_HTML`` template). We
# inject the hidden ``auth_trace_id`` field by splicing one ``<input>``
# tag right before each ``</form>`` close-tag — both the JS-driven
# form and the ``<noscript>`` fallback. This is observability-only:
# ``api/routes/auth.py::callback_post`` does not require the field
# (we read it from the form body via the middleware), so a stale
# template still works.
_FORM_CLOSE_RE = re.compile(rb"</form>", re.IGNORECASE)


def _inject_trace_field(body: bytes, trace_id: str) -> bytes:
    """Splice a hidden ``auth_trace_id`` input before every ``</form>``.

    Args:
        body: The original HTML response body (bytes).
        trace_id: The trace id to embed; assumed UUID v4 hex (32 chars,
            attribute-safe) so no escaping is necessary.

    Returns:
        ``body`` with one ``<input type="hidden" name="auth_trace_id"
        value="<trace_id>">`` inserted before each ``</form>`` close
        tag, or the original body unchanged when no form was found
        (defensive — keeps the middleware no-op on shapes that don't
        carry our continuation form).
    """
    if not trace_id or (b"</form>" not in body and b"</FORM>" not in body):
        return body
    # ``re.sub`` works on bytes when both pattern and replacement are
    # bytes; use a lambda so multiple ``</form>`` instances each get
    # their own injection (JS path + <noscript> fallback path).
    field = (f'<input type="hidden" name="auth_trace_id" value="{trace_id}">').encode(
        "ascii"
    )
    return _FORM_CLOSE_RE.sub(field + b"</form>", body)


# ---------------------------------------------------------------------------
# Outcome bucketing for the response-status inference path. The
# logging-handler emits more granular outcomes when the inner step
# logger surfaces a known marker (e.g. ``gotrue_5xx``); the middleware
# is a fallback so even a code path without a recognised inner log
# still rolls up into a sensible bucket.
# ---------------------------------------------------------------------------


def _outcome_for(path: str, status_code: int) -> str:
    """Return a coarse outcome bucket from path + final status."""
    if 200 <= status_code < 300:
        return "accepted"
    if status_code == 429:
        return "rate_limited"
    if status_code == 403 and path == _CALLBACK_PATH:
        return "state_mismatch"
    if status_code == 401:
        return "token_expired"
    if status_code == 502:
        return "gotrue_5xx"
    if 500 <= status_code < 600:
        return "gotrue_5xx"
    return "unknown"


class AuthTraceMiddleware(BaseHTTPMiddleware):
    """Mint/propagate ``auth_trace_id`` + stamp response header (T-509)."""

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(  # type: ignore[override]
        self,
        request: Request,
        call_next,
    ) -> Response:
        path = request.url.path
        method = request.method.upper()
        is_login = path == _LOGIN_PATH and method == "POST"
        is_callback = path == _CALLBACK_PATH and method in ("GET", "POST")
        if not (is_login or is_callback):
            return await call_next(request)

        # --- Resolve / mint trace id ---------------------------------
        # MT-507: NEVER honour an inbound x-auth-trace-id header. Pre-fix
        # any caller could pin the same id on every probe and pollute
        # the in-memory ring buffer with collision rows (step_count
        # jumps, mismatched email_hash) — operators trying to grep one
        # id end-to-end during incident triage saw nonsense. The
        # operator-replay use-case is served by the read-only
        # ``?auth_trace_id=…`` query param on
        # ``/admin/auth-monitoring/events`` which already exists.
        trace_id: str | None = None
        if is_callback and method == "POST":
            # Re-bind from the hidden form field so GET → POST shares
            # one id. The form field is double-submit-protected by the
            # ``__hx_state`` cookie pair, so it cannot be forged from a
            # cross-origin context.
            trace_id = await _read_form_trace_id(request)
        if not trace_id:
            trace_id = new_auth_trace_id()
        token = set_auth_trace_id(trace_id)

        # --- Pre-route emit (received / posted) ----------------------
        ip = request.client.host if request.client else None
        if is_login:
            emit_auth_event(
                "auth.login.received",
                auth_trace_id=trace_id,
                ip=ip,
            )
        elif is_callback and method == "GET":
            emit_auth_event(
                "auth.callback.received",
                auth_trace_id=trace_id,
                ip=ip,
                extra={"qs_keys": ",".join(sorted(request.query_params.keys()))},
            )
        elif is_callback and method == "POST":
            # ``state_match`` cannot be observed without consuming the
            # form body twice; the auth.py route's structured log line
            # ``auth.callback invalid_state has_form=… has_cookie=…``
            # is converted by the auth_log_handler. We surface the
            # ``posted`` step itself here so the timeline is complete
            # even when the route raises before logging.
            emit_auth_event(
                "auth.callback.posted",
                auth_trace_id=trace_id,
                ip=ip,
            )

        # --- Run the route ------------------------------------------
        try:
            response: Response = await call_next(request)
        finally:
            auth_trace_id_var.reset(token)

        # --- Body rewrite for callback HTML --------------------------
        # Only the GET callback returns text/html (the Continue page).
        # We splice the hidden auth_trace_id field into the form so the
        # POST middleware path can re-bind to the same id without
        # touching auth.py's template.
        if (
            is_callback
            and method == "GET"
            and response.headers.get("content-type", "").startswith("text/html")
        ):
            response = await _rewrite_html_response(response, trace_id)
            emit_auth_event(
                "auth.callback.continue_rendered",
                auth_trace_id=trace_id,
                status=response.status_code,
            )

        # --- Stamp response header ----------------------------------
        response.headers[AUTH_TRACE_ID_HEADER] = trace_id

        # --- Post-route outcome rollup ------------------------------
        outcome_event: str | None
        if is_login:
            outcome_event = "auth.login.outcome"
        elif is_callback and method == "POST":
            # Only the POST callback actually sets the session cookie.
            # The GET callback returns the Continue HTML; emitting
            # ``session_set`` there would falsely roll up as a "logged
            # in" event in the panel.
            if 200 <= response.status_code < 400:
                emit_auth_event(
                    "auth.callback.session_set",
                    auth_trace_id=trace_id,
                    status=response.status_code,
                )
            outcome_event = "auth.callback.outcome"
        elif is_callback:
            # GET callback — no outcome rollup; the POST that follows
            # carries the user-visible outcome bucket.
            outcome_event = None
        else:
            outcome_event = None
        if outcome_event:
            emit_auth_event(
                outcome_event,  # type: ignore[arg-type]
                auth_trace_id=trace_id,
                outcome=_outcome_for(path, response.status_code),  # type: ignore[arg-type]
                status=response.status_code,
            )

        return response


async def _read_form_trace_id(request: Request) -> str | None:
    """Read the hidden ``auth_trace_id`` field from a callback POST.

    Starlette's ``request.form()`` consumes the body — once consumed
    the route handler downstream cannot re-read it. We work around by
    caching the parsed form on ``request.state`` and patching
    :meth:`Request._receive` to replay the bytes for the route. This
    is the same pattern used by Starlette's CSRF middlewares.

    Returns ``None`` when the body is not form-encoded or the field
    is absent.
    """
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/x-www-form-urlencoded" not in content_type and (
        "multipart/form-data" not in content_type
    ):
        return None
    try:
        body = await request.body()
    except Exception as exc:
        logger.debug("auth_trace.body_read_failed err=%s", exc)
        return None

    # Replay the body so the downstream route handler still sees it.
    async def _replay() -> dict:
        return {"type": "http.request", "body": body, "more_body": False}

    request._receive = _replay  # type: ignore[attr-defined]

    # Cheap urlencoded scan — avoids importing the multipart parser
    # for the dominant case (our form is x-www-form-urlencoded). For
    # multipart we just bail; the field still rides the form, the
    # route handler reads it directly via Form(...) when wired.
    if "application/x-www-form-urlencoded" in content_type:
        try:
            from urllib.parse import parse_qs

            decoded = parse_qs(body.decode("utf-8", errors="replace"))
        except Exception:
            return None
        candidates = decoded.get("auth_trace_id") or []
        if candidates and candidates[0]:
            value = candidates[0].strip()
            if value and len(value) <= 64 and value.replace("-", "").isalnum():
                return value
    return None


async def _rewrite_html_response(
    response: Response,
    trace_id: str,
) -> Response:
    """Return a copy of ``response`` with the trace_id field injected.

    Starlette's ``StreamingResponse`` / ``Response`` body is read once
    via the ASGI send. We materialise the body, splice in the field,
    rebuild content-length, and return a fresh ``Response``. Headers
    other than ``content-length`` are preserved verbatim.
    """
    raw = b""
    body_iter = getattr(response, "body_iterator", None)
    if body_iter is not None:
        async for chunk in body_iter:
            raw += chunk if isinstance(chunk, bytes) else chunk.encode("utf-8")
    else:
        raw = getattr(response, "body", b"") or b""
    spliced = _inject_trace_field(raw, trace_id)
    headers = dict(response.headers)
    headers.pop("content-length", None)
    return Response(
        content=spliced,
        status_code=response.status_code,
        headers=headers,
        media_type=response.media_type,
    )


__all__ = ("AuthTraceMiddleware",)
