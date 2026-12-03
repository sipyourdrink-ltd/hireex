"""Client for the local Hireex API the setup server drives.

The address is ``HIREEX_MCP_API_URL`` (default ``http://127.0.0.1:8080/api``,
the lite image published on loopback) and must be a loopback address: the
setup server never talks to a remote Hireex. Lite mode has one local user and
no login, so no credential is sent. Requests ignore proxy settings from the
environment and never follow redirects.
"""

from __future__ import annotations

import ipaddress
import os
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

DEFAULT_API_URL: Final = "http://127.0.0.1:8080/api"
API_URL_ENV: Final = "HIREEX_MCP_API_URL"


class HireexUnavailableError(Exception):
    """The local Hireex API did not answer."""


class HireexAPIError(Exception):
    """The local Hireex API answered with an error."""

    def __init__(self, status: int, detail: Any) -> None:
        self.status = status
        self.detail = detail
        super().__init__(f"Hireex answered {status}: {detail}")


def local_api_url(raw: str | None = None) -> str:
    """Validate the API address: http(s), loopback host, no credentials."""
    value = (raw or os.environ.get(API_URL_ENV) or DEFAULT_API_URL).strip().rstrip("/")
    parts = urlsplit(value)
    host = parts.hostname or ""
    if parts.scheme not in {"http", "https"} or parts.username or parts.password:
        raise ValueError(
            f"{API_URL_ENV} must be an http:// address without credentials."
        )
    if host != "localhost":
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError(f"{API_URL_ENV} must point to this computer (localhost).")
    return value


def ui_url(api_url: str) -> str:
    """The web address the user opens (the API URL without ``/api``)."""
    base = api_url[: -len("/api")] if api_url.endswith("/api") else api_url
    return base.replace("127.0.0.1", "localhost", 1)


class HireexAPI:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = local_api_url(base_url)
        self._transport = transport

    async def request(
        self, method: str, path: str, *, read_timeout: float = 15.0, **kwargs: Any
    ) -> Any:
        try:
            async with httpx.AsyncClient(
                base_url=self.base_url,
                transport=self._transport,
                timeout=httpx.Timeout(read_timeout, connect=3.0),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                resp = await client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise HireexUnavailableError(str(exc)) from exc
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("detail")
            except ValueError:
                detail = resp.text[:200]
            raise HireexAPIError(resp.status_code, detail)
        return resp.json() if resp.content else None

    async def setup_status(self) -> dict[str, Any]:
        result: dict[str, Any] = await self.request("GET", "/setup/status")
        return result

    async def llm_status(self) -> dict[str, Any]:
        result: dict[str, Any] = await self.request("GET", "/local-models/status")
        return result

    async def use_local_model(self, model: str) -> dict[str, Any]:
        result: dict[str, Any] = await self.request(
            "PUT", "/settings/llm", json={"mode": "local", "local": {"model": model}}
        )
        return result

    async def set_sources(self, enabled: dict[str, bool]) -> dict[str, Any]:
        settings: dict[str, Any] = await self.request("GET", "/settings")
        settings["source_enabled"] = enabled
        result: dict[str, Any] = await self.request("POST", "/settings", json=settings)
        return result

    async def draft_profile(self, filename: str, content: bytes) -> dict[str, Any]:
        # Local generation of a profile from a CV can take minutes.
        result: dict[str, Any] = await self.request(
            "POST",
            "/settings/auto_profile",
            files=[("files", (filename, content, "application/octet-stream"))],
            read_timeout=900.0,
        )
        return result

    async def commit_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = await self.request(
            "POST",
            "/settings/commit_profile",
            json={"profile": profile},
            read_timeout=60.0,
        )
        return result

    async def discovery_state(self) -> dict[str, Any]:
        result: dict[str, Any] = await self.request("GET", "/procs/ingest")
        return result

    async def start_discovery(self) -> dict[str, Any]:
        result: dict[str, Any] = await self.request(
            "POST", "/procs/ingest/action", json={"action": "start"}
        )
        return result


__all__ = [
    "DEFAULT_API_URL",
    "HireexAPI",
    "HireexAPIError",
    "HireexUnavailableError",
    "local_api_url",
    "ui_url",
]
