"""Request-scoped trace id contextvar (MT-192).

Single ``ContextVar`` shared by FastAPI middleware, RQ workers, the
APScheduler maintenance loop, and the JSON log formatter. The id is
generated once per inbound request (or once per cron tick / RQ job)
and propagated through every async hop in the same task tree.

Why a contextvar and not Sentry's hub-bound scope: Sentry already
captures its own ``trace_id`` for distributed tracing, but we want a
project-defined id that lands in:

* the ``X-Request-Id`` response header (so caddy / clients can echo it),
* every JSON log record (so Loki ``| json | trace_id="…"`` works),
* the ``model_calls.trace_id`` / ``admin_audit.trace_id`` /
  ``maintenance_runs.trace_id`` columns once those are wired,
* Sentry events as a tag (so ``trace_id:abcd`` filters Glitchtip too).

The contextvar default is ``None`` so loggers tolerate code paths that
never set it (CLI scripts, ad-hoc REPLs).
"""

from __future__ import annotations

import contextvars
from typing import Final
import uuid

# Conventional header name. ``X-Request-Id`` matches the Caddy fragment
# referenced in MT-192; ``X-Trace-Id`` is the W3C-influenced sibling.
# We accept either inbound and stamp ``X-Request-Id`` outbound.
TRACE_ID_HEADER: Final[str] = "X-Request-Id"

trace_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "trace_id",
    default=None,
)


def new_trace_id() -> str:
    """Return a fresh 32-char hex trace id."""
    return uuid.uuid4().hex


def get_trace_id() -> str | None:
    """Return the current trace id, or ``None`` outside any request scope."""
    return trace_id_var.get()


def set_trace_id(value: str | None) -> contextvars.Token[str | None]:
    """Bind ``value`` to the contextvar; return a token for ``reset``.

    Callers should call :py:meth:`ContextVar.reset` in a ``finally``
    branch to keep the ambient task tree clean.
    """
    return trace_id_var.set(value)


__all__ = (
    "TRACE_ID_HEADER",
    "get_trace_id",
    "new_trace_id",
    "set_trace_id",
    "trace_id_var",
)
