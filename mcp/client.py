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

import asyncio
import math
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
CONNECT_TIMEOUT_SECONDS = 3.0
REQUEST_TIMEOUT_SECONDS = 10.0
PULL_TIMEOUT_SECONDS = 310.0
DEFAULT_OLLAMA_URL = "http://localhost:11434"

_ERROR_CODES = frozenset(
    {
        "profile_version_conflict",
        "remote_cv_consent_required",
        "remote_cv_destination_changed",
        "profile_invalid",
        "profile_too_large",
        "invalid_request",
        "not_found",
        "run_not_found",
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
        self._loop: asyncio.AbstractEventLoop | None = None
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            transport=transport,
            follow_redirects=False,
            trust_env=False,
            timeout=httpx.Timeout(REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS),
        )

    async def close(self) -> None:
        self._check_loop()
        await self._http.aclose()

    def _check_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        elif self._loop is not loop:
            raise RuntimeError("the Hireex app client must be used and closed on its owning loop")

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
        self._check_loop()
        # None means retain the client's bounded default, not HTTPX's explicit
        # timeout=None (which disables every timeout).
        options: dict[str, Any] = {"json": json}
        if timeout is not None:
            if not math.isfinite(timeout) or not 0 < timeout <= PULL_TIMEOUT_SECONDS:
                raise ValueError("api timeout is invalid")
            options["timeout"] = httpx.Timeout(
                timeout, connect=min(CONNECT_TIMEOUT_SECONDS, timeout)
            )
        try:
            async with self._http.stream(method, path, **options) as response:
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        raise AppApiError(response.status_code, "response_too_large")
                    chunks.append(chunk)
                body = b"".join(chunks)
        except httpx.TimeoutException as error:
            raise AppNotRunning(
                "the Hireex app did not answer in time at the configured loopback address"
            ) from error
        except httpx.TransportError as error:
            raise AppNotRunning(
                "the Hireex app is not running at the configured loopback address; "
                "start the app and retry"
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
        return await self._document("GET", "/settings?include_cv_target=true")

    async def choose_sources(self, sources: Mapping[str, bool]) -> dict[str, Any]:
        return await self._document("PUT", "/settings", json={"sources": dict(sources)})

    # -- setup / health ------------------------------------------------- #

    async def setup_status(self) -> dict[str, Any]:
        return await self._document("GET", "/setup/status")

    async def health(self) -> dict[str, Any]:
        return await self._document("GET", "/healthz")

    # -- discovery ------------------------------------------------------- #

    async def start_discovery(self, mode: str) -> dict[str, Any]:
        return await self._document("POST", "/discovery/runs", json={"mode": mode})

    async def discovery_history(self, *, page: int = 1, page_size: int = 1) -> dict[str, Any]:
        query = urlencode({"page": page, "page_size": page_size})
        return await self._document("GET", f"/discovery/runs?{query}")

    async def read_shortlist(
        self, *, page: int, page_size: int, q: str | None = None,
        run_id: str | None = None, company_exact: str | None = None,
        sort: str = "adjusted", closed: bool | None = None,
    ) -> dict[str, Any]:
        params: dict[str, str | int] = {
            "page": page, "page_size": page_size,
            "action": "open", "archived": "false", "sort": sort,
        }
        if closed is not None:
            params["closed"] = str(closed).lower()
        if run_id is not None:
            params["run_id"] = run_id
        if q is not None:
            params["q"] = q
        if company_exact is not None:
            params["company_exact"] = company_exact
        return await self._document("GET", f"/jobs?{urlencode(params)}")

    # -- model config ---------------------------------------------------- #

    async def card_item(
        self, posting_id: str, claim_fingerprint: str | None = None
    ) -> dict[str, Any]:
        from uuid import UUID

        params = {"archived": "false"}
        if claim_fingerprint is not None:
            params["claim_fingerprint"] = claim_fingerprint
        return await self._document("GET", f"/jobs/{UUID(posting_id)}?{urlencode(params)}")

    async def llm_settings(self) -> dict[str, Any]:
        return await self._document("GET", "/llm/settings")

    async def local_recommendations(self) -> dict[str, Any]:
        base_url = await self._local_base_url()
        query = urlencode({"base_url": base_url})
        return await self._document("GET", f"/llm/local/options?{query}")

    async def _local_base_url(self) -> str:
        settings = await self.llm_settings()
        base_url = settings.get("local_base_url")
        if base_url is None:
            return DEFAULT_OLLAMA_URL
        if not isinstance(base_url, str) or not base_url:
            raise AppApiError(200, "invalid_response")
        return base_url

    async def pull_model(self, model: str, confirm: bool) -> dict[str, Any]:
        if confirm is not True:
            raise ValueError("model download requires explicit confirmation")
        base_url = await self._local_base_url()
        return await self._document(
            "POST",
            "/llm/local/pull",
            json={"base_url": base_url, "model": model, "consent": True},
            timeout=PULL_TIMEOUT_SECONDS,
        )

    # -- profile --------------------------------------------------------- #

    async def extract_profile(
        self,
        *,
        files: list[dict[str, Any]] | None = None,
        text: str | None = None,
        confirm_remote_cv: bool = False,
        remote_cv_consent_for: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Extract via the app's onboarding endpoint.

        The app saves a temporary onboarding draft. The response can contain
        the sanitized profile in ``draft.extracted`` or recovery text in
        ``draft.paste_text``. Forward the caller's confirmed destination
        unchanged so the app can compare it to the client it will use.
        """

        payload: dict[str, Any] = {"confirm_remote_cv": bool(confirm_remote_cv)}
        if remote_cv_consent_for is not None:
            payload["remote_cv_consent_for"] = remote_cv_consent_for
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
