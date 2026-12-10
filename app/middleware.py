"""Host-header allowlisting for the loopback-bound application.

DNS-rebinding protection is a first-class runtime guarantee, so this module
parses the ``Host`` header itself instead of trusting framework defaults. A
request whose ``Host`` is missing, duplicated, malformed, or not in the
configured allowlist receives ``400 Invalid host header`` with the offending
value never echoed back.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

INVALID_HOST_MESSAGE = "Invalid host header"

_HOSTNAME_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_FORBIDDEN_HOST_CHARACTERS = frozenset(" \t\r\n,/%@")


class InvalidHostHeader(ValueError):
    """Raised when a ``Host`` header cannot be parsed as one authority."""


def _parse_port(raw: str) -> int:
    if not raw or not raw.isascii() or not raw.isdigit():
        raise InvalidHostHeader("port is not numeric")
    port = int(raw)
    if not 1 <= port <= 65535:
        raise InvalidHostHeader("port is out of range")
    return port


def _parse_ipv6(raw: str) -> str:
    if "%" in raw:
        raise InvalidHostHeader("scoped IPv6 addresses are not accepted")
    try:
        return str(ipaddress.IPv6Address(raw))
    except ValueError:
        raise InvalidHostHeader("invalid IPv6 address") from None


def _parse_hostname(raw: str) -> str:
    host = raw.lower()
    if len(host) > 253:
        raise InvalidHostHeader("host name is too long")
    if not all(_HOSTNAME_LABEL.fullmatch(label) for label in host.split(".")):
        raise InvalidHostHeader("host name is malformed")
    return host


def _parse_host(raw: str) -> str:
    if not raw:
        raise InvalidHostHeader("host is empty")
    if raw.startswith("["):
        closing = raw.find("]")
        if closing < 2:
            raise InvalidHostHeader("bracketed host is malformed")
        host = _parse_ipv6(raw[1:closing])
        remainder = raw[closing + 1 :]
        if remainder:
            if not remainder.startswith(":"):
                raise InvalidHostHeader("unexpected characters after bracketed host")
            _parse_port(remainder[1:])
        return host

    if raw.count(":") > 1:
        raise InvalidHostHeader("IPv6 hosts must be bracketed")
    if ":" in raw:
        host_text, _, port_text = raw.partition(":")
        _parse_port(port_text)
    else:
        host_text = raw

    if "[" in host_text or "]" in host_text:
        raise InvalidHostHeader("brackets are only valid around IPv6 hosts")
    try:
        return str(ipaddress.IPv4Address(host_text))
    except ValueError:
        pass
    return _parse_hostname(host_text)


def parse_host_header(value: bytes | str) -> str:
    """Return the normalized host for an allowlist comparison.

    The return value has no port and a canonical form for IP literals, so a
    caller never compares raw attacker-controlled text with its allowlist.
    """

    if isinstance(value, bytes):
        try:
            text = value.decode("ascii")
        except UnicodeDecodeError:
            raise InvalidHostHeader("host is not ASCII") from None
    else:
        text = value
    if not text or any(character in _FORBIDDEN_HOST_CHARACTERS for character in text):
        raise InvalidHostHeader("host contains forbidden characters")
    return _parse_host(text)


class HostAllowlistMiddleware:
    """Reject requests whose ``Host`` header is not explicitly allowed."""

    def __init__(self, app: ASGIApp, allowed_hosts: Sequence[str]) -> None:
        self.app = app
        self.allowed_hosts = frozenset(allowed_hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = scope.get("headers", [])
        host_values = [value for key, value in headers if key.lower() == b"host"]
        if len(host_values) != 1:
            await self._reject(scope, receive, send)
            return
        try:
            host = parse_host_header(host_values[0])
        except InvalidHostHeader:
            await self._reject(scope, receive, send)
            return
        if host not in self.allowed_hosts:
            await self._reject(scope, receive, send)
            return
        await self.app(scope, receive, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = PlainTextResponse(INVALID_HOST_MESSAGE, status_code=400)
        await response(scope, receive, send)
