"""Refuse requests whose ``Host`` header is not an allowed name.

Lite mode serves one person on their own machine with no login. Without a
``Host`` check, a web page the user visits could use DNS rebinding to reach
``http://<attacker-name>:8080`` that resolves to 127.0.0.1, then read the
user's data and change settings (for example point the local-model address
elsewhere). This middleware answers 400 to any request whose ``Host`` is not
loopback (``localhost``, ``127.0.0.1``, ``[::1]``) or a name the operator
lists in ``HIREEX_AUTH__ALLOWED_HOSTS``.

It applies in single-user mode, and in any mode once the operator sets the
list (:meth:`core.config.AuthSettings.host_check_enabled`). It is the
outermost middleware, so a refused request reaches nothing else.
"""

from __future__ import annotations

from typing import Any

from starlette.responses import PlainTextResponse

from core.config import get_settings


def host_name(raw: str) -> str:
    """Return the host part of a ``Host`` header, lower case, without port."""
    value = raw.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else value
    return value.split(":", 1)[0]


class HostAllowlistMiddleware:
    """Pure ASGI middleware enforcing the ``Host`` allowlist."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            auth = get_settings().auth
            if auth.host_check_enabled():
                headers = dict(scope.get("headers") or [])
                host = host_name(headers.get(b"host", b"").decode("latin-1"))
                if host not in auth.allowed_host_names():
                    response = PlainTextResponse("Invalid host header", status_code=400)
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)


__all__ = ["HostAllowlistMiddleware", "host_name"]
