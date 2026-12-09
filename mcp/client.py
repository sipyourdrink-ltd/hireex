"""Validated loopback HTTP client for the already-running Hireex app.

The MCP setup server never configures a database and never sees a host
credential. Every tool that needs durable state talks to the Hireex app the
operator already started, over loopback HTTP only. Construction validates the
base URL once: plain ``http``, a loopback host (``127.0.0.1``, ``::1`` or
``localhost``), no embedded credential, query or fragment. Requests disable
ambient proxies and redirects, carry bounded timeouts, and stream at most
``MAX_RESPONSE_BYTES`` before the body is parsed as JSON. Errors are sanitised
to a status code plus an allowlisted machine code; response bodies, URLs and
credentials never appear in an exception message.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
CONNECT_TIMEOUT_SECONDS = 3.0
REQUEST_TIMEOUT_SECONDS = 10.0
PULL_TIMEOUT_SECONDS = 310.0

_ERROR_CODES = frozenset(
    {
        "profile_version_conflict",
        "profile_invalid",
        "profile_too_large",
        "invalid_request",
        "not_found",
        "forbidden",
        "unauthorized",
        "service_unavailable",
        "bad_request",
    }
)


class AppNotRunning(Exception):
    """The Hireex app did not answer at the configured loopback address."""


class AppApiError(Exception):
    """The app answered with a non-success status; safe to show the code."""

    def __init__(self, status_code: int, code: str = "app_error") -> None:
        super().__init__(f"the Hireex app refused the call (status {status_code})")
        self.status_code = status_code
        self.code = code


def validate_api_url(raw: str) -> str:
    """Return the normalised loopback base URL or raise ``ValueError``."""

    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("HIREEX_MCP_API_URL must be a loopback http URL")
    candidate = raw.strip()
    if any(character.isspace() for character in candidate):
        raise ValueError("HIREEX_MCP_API_URL must be a loopback http URL")
    try:
        parts = urlsplit(candidate)
        port = parts.port
    except ValueError:
        raise ValueError("HIREEX_MCP_API_URL must be a loopback http URL") from None
    host = (parts.hostname or "").lower()
    if parts.scheme != "http" or host not in LOOPBACK_HOSTS:
        raise ValueError("HIREEX_MCP_API_URL must be a loopback http URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError("HIREEX_MCP_API_URL must not contain a credential")
    if parts.query or parts.fragment:
        raise ValueError("HIREEX_MCP_API_URL must not contain a query or fragment")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("HIREEX_MCP_API_URL must be a loopback http URL")
    path = parts.path.rstrip("/") or "/"
    if path not in ("/", "/api"):
        raise ValueError("HIREEX_MCP_API_URL must be the app root or its /api prefix")
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority = f"{authority}:{port}"
    # The app serves every API route under ``/api`` (so
    # ``HIREEX_MCP_API_URL=http://127.0.0.1:8080/api`` is the documented
    # default); the client speaks that prefix directly.
    return f"http://{authority}/api"


def _error_code(payload: Any) -> str:
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, dict):
            code = detail.get("error")
            if isinstance(code, str) and code in _ERROR_CODES:
                return code
        elif isinstance(detail, str) and detail in _ERROR_CODES:
            return detail
    return "app_error"


class HireexApiClient:
    """One loopback connection to the running Hireex app."""

    def __init__(
        self,
        api_url: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = validate_api_url(api_url)
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        timeout: float | None = None,
    ) -> Any:
        if not path.startswith("/") or "//" in path or ".." in path.split("/"):
            raise ValueError("api path is invalid")
        try:
            async with self._http.stream(method, path, json=json, timeout=timeout) as response:
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        raise AppApiError(response.status_code, "response_too_large")
                    chunks.append(chunk)
                body = b"".join(chunks)
        except httpx.TransportError as error:
            raise AppNotRunning(
                "the Hireex app is not running at the configured loopback address; "
                "start the app and retry"
            ) from error
        except httpx.TimeoutException as error:
            raise AppNotRunning(
                "the Hireex app did not answer in time at the configured loopback address"
            ) from error
        except httpx.HTTPError as error:
            raise AppNotRunning(
                "the Hireex app could not be reached at the configured loopback address"
            ) from error
        if response.status_code < 200 or response.status_code >= 300:
            code = "app_error"
            if body:
                try:
                    code = _error_code(httpx.Response(response.status_code, content=body).json())
                except ValueError:
                    code = "app_error"
            raise AppApiError(response.status_code, code)
        if not body:
            return {}
        try:
            return httpx.Response(response.status_code, content=body).json()
        except ValueError:
            raise AppApiError(response.status_code, "invalid_response") from None

    # -- settings ------------------------------------------------------- #

    async def _document(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        payload: Any = await self.request(*args, **kwargs)
        if not isinstance(payload, dict):
            raise AppApiError(200, "invalid_response")
        return payload

    async def read_settings(self) -> dict[str, Any]:
        return await self._document("GET", "/settings")

    async def choose_sources(self, sources: Mapping[str, bool]) -> dict[str, Any]:
        return await self._document("PUT", "/settings", json={"sources": dict(sources)})

    # -- setup / health ------------------------------------------------- #

    async def setup_status(self) -> dict[str, Any]:
        return await self._document("GET", "/setup/status")

    async def health(self) -> dict[str, Any]:
        return await self._document("GET", "/api/healthz")

    # -- discovery ------------------------------------------------------- #

    async def start_discovery(self, mode: str) -> dict[str, Any]:
        return await self._document("POST", "/discovery/runs", json={"mode": mode})

    async def discovery_history(self) -> dict[str, Any]:
        return await self._document("GET", "/discovery/runs?page=1&page_size=1")

    # -- model config ---------------------------------------------------- #

    async def llm_settings(self) -> dict[str, Any]:
        return await self._document("GET", "/llm/settings")

    async def local_recommendations(self) -> dict[str, Any]:
        return await self._document("GET", "/llm/local/recommendations")

    async def pull_model(self, model: str, confirm: bool) -> dict[str, Any]:
        return await self._document(
            "POST",
            "/llm/local/pull",
            json={"model": model, "confirm": confirm},
            timeout=PULL_TIMEOUT_SECONDS,
        )

    # -- profile --------------------------------------------------------- #

    async def extract_profile(
        self,
        *,
        files: list[dict[str, Any]] | None = None,
        text: str | None = None,
        confirm_remote_cv: bool = False,
    ) -> dict[str, Any]:
        """Extract via the app's onboarding endpoint.

        The response is the ``OnboardingStatus`` document: the sanitized
        profile (when present) lives under ``draft.extracted`` and raw CV text
        is never returned there. ``confirm_remote_cv`` is the per-request
        consent contract (default false) and is always sent so the app can
        enforce it against the resolved provider.
        """

        payload: dict[str, Any] = {"confirm_remote_cv": bool(confirm_remote_cv)}
        if files:
            payload["files"] = files
        if text is not None:
            payload["text"] = text
        return await self._document("POST", "/onboarding/extract", json=payload)

    async def commit_profile(
        self, profile: dict[str, Any], expected_version: int | None
    ) -> dict[str, Any]:
        return await self._document(
            "POST",
            "/profile/import/commit",
            json={"profile": profile, "expected_version": expected_version},
        )


__all__ = [
    "AppApiError",
    "AppNotRunning",
    "HireexApiClient",
    "MAX_RESPONSE_BYTES",
    "validate_api_url",
]
