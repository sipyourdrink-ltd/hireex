"""Trace-id middleware (MT-192).

Generates or accepts a per-request trace id, binds it to the
``core.observability.tracing.trace_id_var`` contextvar, and stamps the
same value back as the ``X-Request-Id`` response header. Every JSON log
record (MT-193) automatically picks up the contextvar so the operator
can grep one id from caddy → api → worker → DB audit row.

Sentry integration (MT-191): when ``sentry_sdk`` is initialized the
middleware also tags the active scope with the same id, so a stack
trace fingerprint links back to the request log line.

Mounted innermost in ``api/main.py`` so the trace id is available
before rate-limiter and CORS — those layers also benefit from the same
id appearing in their logs.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from core.observability.percentiles import record_sample
from core.observability.tracing import (
    TRACE_ID_HEADER,
    new_trace_id,
    set_trace_id,
)

if TYPE_CHECKING:
    from starlette.requests import Request
    from starlette.responses import Response


class TraceIdMiddleware(BaseHTTPMiddleware):
    """Inject ``X-Request-Id`` into the contextvar + response header."""

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(  # type: ignore[override]
        self,
        request: Request,
        call_next,
    ) -> Response:
        incoming = request.headers.get(TRACE_ID_HEADER) or request.headers.get(
            "x-trace-id",
        )
        tid = incoming.strip() if incoming and incoming.strip() else new_trace_id()
        token = set_trace_id(tid)

        # Sentry breadcrumb — best-effort. Missing SDK is the local-dev
        # path, so we silence import failures.
        try:
            import sentry_sdk

            sentry_sdk.set_tag("trace_id", tid)
        except Exception:
            pass

        t0 = time.perf_counter()
        try:
            response: Response = await call_next(request)
        finally:
            # Reset the contextvar exactly once per dispatch so a long
            # background task spawned by the route does not leak the id.
            from core.observability.tracing import trace_id_var

            trace_id_var.reset(token)

        # MT-197: record the per-route latency for the sliding-window
        # percentile store. The route name + method form the surface
        # key so ``GET /jobs`` is tracked separately from ``GET /admin``.
        try:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            route = request.url.path
            method = request.method
            record_sample(f"http {method} {route}", elapsed_ms)
        except Exception:
            pass

        response.headers[TRACE_ID_HEADER] = tid
        return response


__all__ = ("TraceIdMiddleware",)
