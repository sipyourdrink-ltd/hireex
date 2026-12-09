"""Model clients, routing, and the write-only per-user secret store.

Six providers exist and each has a deliberately different trust boundary:

* ``none`` performs no call at all and reports that no model is configured.
* ``local`` talks to an Ollama-compatible ``/api/chat`` endpoint. Only an
  explicitly supplied base URL is used, never an environment default. Every
  request re-validates the URL and resolves its host immediately before
  connecting, so a DNS answer that changes after construction (rebinding) is
  still refused. The host must resolve only to loopback or private addresses;
  link-local metadata services, public addresses, userinfo, query strings,
  fragments and sub-paths are rejected. Redirects are never followed, and an
  HTTP client built for one request never reads ambient proxy environment
  variables.
* ``own_key`` always calls the fixed OpenRouter HTTPS endpoint. The user's key
  travels only in the request's ``Authorization`` header; it is never stored in
  a response DTO, log record, or settings document.
* ``openai_compatible`` and ``anthropic_compatible`` call a user-supplied
  base URL with the exact model they named. Both share one URL policy:
  the base is scheme + host + optional port + optional ``/v1`` path only,
  no userinfo, query or fragment; HTTPS is required unless the host resolves
  only to loopback/private addresses (HTTP to a public host is refused);
  redirects are never followed and ambient proxy environment variables are
  never read. Neither client ever substitutes a default endpoint or model.
* ``apple_local`` shells out to the on-device ``auto-extract-swift`` executable,
  which uses Apple Foundation Models and makes no network calls. The binary path
  is fixed at construction (``HIREEX_APPLE_LOCAL_BIN`` override, else the
  ``auto-extract-swift`` name found on ``PATH``), never caller-supplied per
  request. Message text travels on stdin only; stdout
  must be one compact JSON object, and a ``model_unavailable`` line is reported
  as unavailable rather than as content.

Results are measured, not guessed: token counts and cost are copied only when
the provider reports them, and an empty, malformed, truncated, redirected or
error response raises instead of being reported as a success. Provider error
details surfaced to the caller are sanitized to status/code/message only
(bounded, secrets and prompts never included), so timeouts, truncations and
provider refusals stay distinguishable without leaking request data.

The secret file lives under the application's existing per-user settings data
directory. It is written atomically with mode ``0600`` in a ``0700`` directory,
and only a validated UUID beneath the root can address it. Symlinked roots,
user directories and files are refused. Reads expose the key only to the client
factory; API views expose ``api_key_configured`` instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import math
import os
import re
import shutil
import socket
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

ProviderName = Literal[
    "none", "local", "own_key", "apple_local", "openai_compatible", "anthropic_compatible"
]
CUSTOM_PROVIDER_NAMES = frozenset({"openai_compatible", "anthropic_compatible"})
ReasoningEffort = Literal["off", "low", "medium", "high"]
MessageRole = Literal["system", "user", "assistant"]

OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_OWN_KEY_MODEL = "deepseek/deepseek-v4.1-flash-1017"
OWN_KEY_MODEL_ALIAS = "deepseek/deepseek-v4.1-flash-20261017"

DEFAULT_APPLE_LOCAL_MODEL = "apple-foundation-model"
APPLE_LOCAL_BIN_ENV = "HIREEX_APPLE_LOCAL_BIN"
APPLE_LOCAL_BIN_NAME = "auto-extract-swift"
APPLE_LOCAL_PROFILE_KEYS = frozenset(
    {"full_name", "headline", "role_titles", "locations", "work_modes", "skills", "summary"}
)

MAX_OUTPUT_TOKENS = 8192
MIN_NUM_CTX = 512
MAX_NUM_CTX = 131072
MAX_TIMEOUT_SECONDS = 300.0
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_MESSAGES = 64
MAX_MESSAGE_CHARS = 200_000

FILE_NAME = "llm.json"
_METADATA_ADDRESSES = frozenset(
    {
        "169.254.169.254",
        "fd00:ec2::254",
        "100.100.100.200",
        "192.0.0.192",
    }
)
_MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}")
_CONTROL_CHARS = frozenset(chr(code) for code in range(32)) | {chr(127)}


class ModelError(Exception):
    """Base error whose message is safe to return to the caller."""


class ModelConfigurationError(ModelError):
    """The provider, endpoint, model, or key is missing or invalid (422)."""


class ModelUnavailable(ModelError):
    """The provider is disabled or the endpoint cannot be reached (503)."""


class ModelResponseError(ModelError):
    """The provider answered with an invalid, truncated, or error response (502)."""


class UnsafeLlmPath(RuntimeError):
    """The secret path would leave the data directory or cross a symlink."""


class ModelMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role: MessageRole
    content: str

    @field_validator("content")
    @classmethod
    def _content(cls, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("message content must be non-empty")
        if len(value) > MAX_MESSAGE_CHARS:
            raise ValueError(f"message content must be at most {MAX_MESSAGE_CHARS} characters")
        return value


def _validate_model_name(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not _MODEL_PATTERN.fullmatch(value):
        raise ValueError("model is malformed")
    if value.lower().endswith(":batch"):
        raise ValueError("batch model cannot be used with the chat/completions endpoint")
    return value


class ModelRequest(BaseModel):
    """One bounded completion request; transport details stay with the client."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    messages: list[ModelMessage] = Field(min_length=1, max_length=MAX_MESSAGES)
    model: str | None = None
    num_ctx: int = Field(default=4096, ge=MIN_NUM_CTX, le=MAX_NUM_CTX)
    max_output_tokens: int = Field(default=1024, ge=1, le=MAX_OUTPUT_TOKENS)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0, allow_inf_nan=False)
    reasoning: ReasoningEffort = "off"
    json_object_mode: bool = False

    @field_validator("model")
    @classmethod
    def _model(cls, value: object) -> str | None:
        return _validate_model_name(value)


class Usage(BaseModel):
    """Provider-reported usage; absent values stay ``None`` instead of zero."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    prompt_tokens: int | None = Field(default=None, ge=0)
    completion_tokens: int | None = Field(default=None, ge=0)
    total_tokens: int | None = Field(default=None, ge=0)
    cost_usd: Decimal | None = None
    measured: bool = False


class ModelResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: ProviderName
    model: str
    content: str
    reasoning: str | None = None
    finish_reason: str | None = None
    usage: Usage = Field(default_factory=Usage)
    latency_ms: float = Field(ge=0)
    endpoint: str


class ModelClient(Protocol):
    """Completion surface; only OpenRouter (own_key) and OpenAI-compatible
    honour ``json_object_mode``. The local (Ollama), Anthropic-compatible and
    Apple on-device clients ignore the flag and return verbatim content;
    callers must not rely on JSON mode for those providers.
    """

    provider: ProviderName

    async def complete(self, request: ModelRequest) -> ModelResult: ...

    async def aclose(self) -> None: ...


def _bounded_timeout(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("timeout must be a number")
    if not math.isfinite(value) or value <= 0 or value > MAX_TIMEOUT_SECONDS:
        raise ValueError(f"timeout must be a positive finite number up to {MAX_TIMEOUT_SECONDS}")
    return float(value)


def _system_resolver(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise ModelConfigurationError("local model host could not be resolved") from None
    return sorted({str(info[4][0]) for info in infos})


Resolver = Callable[[str, int], Sequence[str]]


def _format_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _allowed_local_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if str(address) in _METADATA_ADDRESSES:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None and str(mapped) in _METADATA_ADDRESSES:
        return False
    if address.is_link_local or address.is_multicast:
        return False
    if address.is_unspecified or address.is_reserved:
        return False
    return address.is_loopback or address.is_private


def _local_destination(host: str, port: int, resolver: Resolver | None) -> list[str]:
    try:
        parsed_literal = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        parsed_literal = None
    if parsed_literal is not None:
        addresses: list[str] = [str(parsed_literal)]
    else:
        try:
            addresses = [str(item) for item in (resolver or _system_resolver)(host, port)]
        except ModelError:
            raise
        except OSError:
            raise ModelConfigurationError("local model host could not be resolved") from None
    if not addresses:
        raise ModelConfigurationError("local model host could not be resolved")
    for raw in addresses:
        try:
            address = ipaddress.ip_address(raw.split("%")[0])
        except ValueError:
            raise ModelConfigurationError(
                "local model host resolved to an invalid address"
            ) from None
        if not _allowed_local_address(address):
            raise ModelConfigurationError(
                "local model host must resolve only to loopback or private addresses"
            )
    return addresses


def _split_local_base(value: object) -> tuple[str, str, int]:
    if not isinstance(value, str) or not value:
        raise ModelConfigurationError("local base URL must be a non-empty string")
    if any(character.isspace() or character in _CONTROL_CHARS for character in value):
        raise ModelConfigurationError(
            "local base URL must not contain whitespace or control characters"
        )
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ModelConfigurationError("local base URL is malformed") from None
    if parts.scheme not in ("http", "https"):
        raise ModelConfigurationError("local base URL must use http or https")
    if not parts.netloc or not parts.hostname:
        raise ModelConfigurationError("local base URL must name a host")
    if parts.username is not None or parts.password is not None:
        raise ModelConfigurationError("local base URL must not embed credentials")
    if parts.query or parts.fragment:
        raise ModelConfigurationError("local base URL must not contain a query or fragment")
    if parts.path not in ("", "/"):
        raise ModelConfigurationError("local base URL must not contain a path")
    host = parts.hostname
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if not 1 <= port <= 65535:
        raise ModelConfigurationError("local base URL port is out of range")
    return parts.scheme, host, port


def validate_local_base_url(value: object, *, resolver: Resolver | None = None) -> str:
    """Validate shape and destination, returning one canonical base URL.

    Resolution runs here and again before every request, so a hostname whose
    answer changes between construction and use is still checked.
    """

    scheme, host, port = _split_local_base(value)
    _local_destination(host, port, resolver)
    default_port = 443 if scheme == "https" else 80
    suffix = "" if port == default_port else f":{port}"
    return f"{scheme}://{_format_host(host)}{suffix}"


_CUSTOM_PATH_PREFIXES = ("", "/v1")


def _split_custom_base(value: object) -> tuple[str, str, int, str]:
    if not isinstance(value, str) or not value:
        raise ModelConfigurationError("custom base URL must be a non-empty string")
    if any(character.isspace() or character in _CONTROL_CHARS for character in value):
        raise ModelConfigurationError(
            "custom base URL must not contain whitespace or control characters"
        )
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ModelConfigurationError("custom base URL is malformed") from None
    if parts.scheme not in ("http", "https"):
        raise ModelConfigurationError("custom base URL must use http or https")
    if not parts.netloc or not parts.hostname:
        raise ModelConfigurationError("custom base URL must name a host")
    if parts.username is not None or parts.password is not None:
        raise ModelConfigurationError("custom base URL must not embed credentials")
    if parts.query or parts.fragment:
        raise ModelConfigurationError("custom base URL must not contain a query or fragment")
    path = parts.path.rstrip("/") or ""
    if path not in _CUSTOM_PATH_PREFIXES:
        raise ModelConfigurationError("custom base URL must not contain a path beyond /v1")
    host = parts.hostname
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    if not 1 <= port <= 65535:
        raise ModelConfigurationError("custom base URL port is out of range")
    return parts.scheme, host, port, path


def _resolve_destination(host: str, port: int, resolver: Resolver | None) -> list[str]:
    try:
        parsed_literal = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        parsed_literal = None
    if parsed_literal is not None:
        return [str(parsed_literal)]
    try:
        addresses = [str(item) for item in (resolver or _system_resolver)(host, port)]
    except ModelError:
        raise
    except OSError:
        raise ModelConfigurationError("custom model host could not be resolved") from None
    if not addresses:
        raise ModelConfigurationError("custom model host could not be resolved")
    for raw in addresses:
        try:
            ipaddress.ip_address(raw.split("%")[0])
        except ValueError:
            raise ModelConfigurationError(
                "custom model host resolved to an invalid address"
            ) from None
    return addresses


def _is_private_destination(addresses: list[str]) -> bool:
    if len(addresses) != 1:
        return False
    try:
        address = ipaddress.ip_address(addresses[0].split("%")[0])
    except ValueError:
        return False
    return _allowed_local_address(address)


def validate_custom_base_url(value: object, *, resolver: Resolver | None = None) -> str:
    """Validate shape and destination, returning one canonical base URL.

    HTTPS is required unless the host resolves only to loopback/private; the
    canonical form keeps the ``/v1`` prefix only when the caller supplied it.
    """

    scheme, host, port, path = _split_custom_base(value)
    addresses = _resolve_destination(host, port, resolver)
    if scheme == "http" and not _is_private_destination(addresses):
        raise ModelConfigurationError(
            "custom base URL must use https unless the host is loopback or private"
        )
    default_port = 443 if scheme == "https" else 80
    suffix = "" if port == default_port else f":{port}"
    return f"{scheme}://{_format_host(host)}{suffix}{path}"


def _message_payload(request: ModelRequest) -> list[dict[str, str]]:
    return [{"role": message.role, "content": message.content} for message in request.messages]


def _response_json(response: httpx.Response) -> dict[str, Any]:
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise ModelResponseError("model response is too large")
    try:
        payload = response.json()
    except ValueError:
        raise ModelResponseError("model endpoint returned an invalid response") from None
    if not isinstance(payload, dict):
        raise ModelResponseError("model endpoint returned an invalid response")
    return payload


MAX_PROVIDER_ERROR_CHARS = 200
MAX_PROVIDER_ERROR_DETAIL_CHARS = 240
_SECRET_PATTERNS = (
    re.compile(r"sk-or-v1-[A-Za-z0-9_-]+"),
    re.compile(r"(?i)bearer\s+\S+"),
    re.compile(r"(?i)authorization\s*:\s*\S+"),
    re.compile(r"(?i)x-api-key\s*[:=]\s*\S+"),
    re.compile(r"(?i)api[_-]?key\s*[:=]\s*\S+"),
)


def _sanitize_provider_detail(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = " ".join(value.split())
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    if len(text) > MAX_PROVIDER_ERROR_CHARS:
        text = text[: MAX_PROVIDER_ERROR_CHARS - 3] + "..."
    return text


def _provider_error_details(payload: object, *, status: int | None = None) -> str:
    """Bounded, secret-free status/code/message for a provider error body.

    Only whitelisted fields are read; request payloads, prompts, headers and
    stack traces are never surfaced.
    """

    parts: list[str] = []
    if status is not None:
        parts.append(f"status {status}")
    if isinstance(payload, Mapping):
        error = payload.get("error")
        if isinstance(error, Mapping):
            code = _sanitize_provider_detail(error.get("code"))
            if code is not None:
                parts.append(f"code {code}")
            message = _sanitize_provider_detail(error.get("message"))
            if message is not None:
                parts.append(message)
        elif isinstance(error, str):
            message = _sanitize_provider_detail(error)
            if message is not None:
                parts.append(message)
    elif isinstance(payload, str):
        message = _sanitize_provider_detail(payload)
        if message is not None:
            parts.append(message)
    if not parts:
        if status is not None:
            return f"model endpoint returned status {status}"
        return "model endpoint reported an error"
    detail = "model endpoint error: " + "; ".join(parts)
    if len(detail) > MAX_PROVIDER_ERROR_DETAIL_CHARS:
        detail = detail[: MAX_PROVIDER_ERROR_DETAIL_CHARS - 3] + "..."
    return detail


def _require_ok_response(response: httpx.Response) -> None:
    status = response.status_code
    if 300 <= status < 400:
        raise ModelResponseError("model endpoint redirected the request")
    if status != 200:
        payload: object | None = None
        try:
            payload = response.json() if len(response.content) <= MAX_RESPONSE_BYTES else None
        except ValueError:
            payload = None
        raise ModelResponseError(_provider_error_details(payload, status=status))


def _safe_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _safe_cost(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        cost = Decimal(str(value))
    except InvalidOperation:
        return None
    if not cost.is_finite() or cost < 0:
        return None
    return cost


def _tokens_usage(prompt: object, completion: object, total: object, cost: object) -> Usage:
    prompt_tokens = _safe_int(prompt)
    completion_tokens = _safe_int(completion)
    total_tokens = _safe_int(total)
    if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
        total_tokens = prompt_tokens + completion_tokens
    cost_usd = _safe_cost(cost)
    measured = prompt_tokens is not None and completion_tokens is not None
    return Usage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cost_usd=cost_usd,
        measured=measured or cost_usd is not None,
    )


def _reasoning_text(message: Mapping[str, Any]) -> str | None:
    parts: list[str] = []
    direct = message.get("reasoning")
    if isinstance(direct, str) and direct.strip():
        parts.append(direct)
    details = message.get("reasoning_details")
    if isinstance(details, list):
        for item in details:
            if isinstance(item, Mapping):
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text)
    return "\n".join(parts) if parts else None


def _join_content(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            item.get("text")
            for item in content
            if isinstance(item, Mapping) and isinstance(item.get("text"), str)
        ]
        return "".join(part for part in parts if isinstance(part, str))
    return ""


class NoneModelClient:
    """An explicit no-model client: it never performs an outbound call."""

    provider: ProviderName = "none"

    async def complete(self, request: ModelRequest) -> ModelResult:
        raise ModelUnavailable("model provider is disabled")

    async def aclose(self) -> None:
        return None


class LocalModelClient:
    """Ollama-compatible local client with per-request destination validation."""

    provider: ProviderName = "local"

    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._base_url = base_url
        self._transport = transport
        self._resolver = resolver
        self._timeout = _bounded_timeout(timeout)

    async def complete(self, request: ModelRequest) -> ModelResult:
        scheme, host, port = _split_local_base(self._base_url)
        addresses = _local_destination(host, port, self._resolver)

        if scheme == "https":
            url = f"https://{_format_host(host)}:{port}/api/chat"
            host_header = f"{_format_host(host)}:{port}"
        else:
            pinned = addresses[0]
            url = f"http://{_format_host(pinned)}:{port}/api/chat"
            host_header = f"{_format_host(host)}:{port}"

        payload: dict[str, Any] = {
            "model": request.model,
            "messages": _message_payload(request),
            "stream": False,
            "options": {"num_ctx": request.num_ctx, "temperature": request.temperature},
        }
        if request.reasoning != "off":
            payload["think"] = True

        started = time.monotonic()
        response = await self._post(url, payload, {"Host": host_header})
        latency_ms = (time.monotonic() - started) * 1000
        _require_ok_response(response)
        data = _response_json(response)

        message = data.get("message")
        if not isinstance(message, Mapping):
            raise ModelResponseError("model endpoint returned no assistant message")
        content = _join_content(message.get("content"))
        if not content.strip():
            raise ModelResponseError("model endpoint returned an empty answer")
        if data.get("done") is not True:
            raise ModelResponseError("model endpoint returned a truncated answer")
        done_reason = data.get("done_reason")
        if done_reason == "length":
            raise ModelResponseError("model endpoint truncated the answer")
        reasoning = message.get("thinking")
        reported_model = data.get("model")
        model_name = (
            reported_model
            if isinstance(reported_model, str) and reported_model
            else (request.model or "local")
        )
        usage = _tokens_usage(data.get("prompt_eval_count"), data.get("eval_count"), None, None)
        return ModelResult(
            provider="local",
            model=model_name,
            content=content,
            reasoning=reasoning if isinstance(reasoning, str) and reasoning.strip() else None,
            finish_reason=done_reason if isinstance(done_reason, str) else None,
            usage=usage,
            latency_ms=latency_ms,
            endpoint=url,
        )

    async def _post(
        self, url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        client = httpx.AsyncClient(
            transport=self._transport,
            timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
            trust_env=False,
            follow_redirects=False,
        )
        try:
            return await client.post(url, json=payload, headers=headers)
        except httpx.TimeoutException:
            raise ModelUnavailable("model request timed out") from None
        except httpx.HTTPError:
            raise ModelUnavailable("model endpoint is unreachable") from None
        finally:
            await client.aclose()

    async def aclose(self) -> None:
        return None


class OwnKeyClient:
    """OpenRouter client pinned to one HTTPS endpoint and one bearer key.

    Scoring requests opt into ``response_format: {"type": "json_object"}``
    via ``ModelRequest.json_object_mode``; plain prompts such as the
    healthcheck probe leave the flag off so they are unaffected.
    """

    provider: ProviderName = "own_key"

    def __init__(
        self,
        api_key: str,
        *,
        model: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 60.0,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ModelConfigurationError("an OpenRouter API key is required")
        if api_key != api_key.strip() or any(character in _CONTROL_CHARS for character in api_key):
            raise ModelConfigurationError("the OpenRouter API key is malformed")
        self._api_key = api_key
        self._model = _validate_model_name(model)
        self._transport = transport
        self._timeout = _bounded_timeout(timeout)

    async def complete(self, request: ModelRequest) -> ModelResult:
        model = request.model or self._model or DEFAULT_OWN_KEY_MODEL
        payload: dict[str, Any] = {
            "model": model,
            "messages": _message_payload(request),
            "stream": False,
            "temperature": request.temperature,
            "max_tokens": request.max_output_tokens,
        }
        if request.reasoning != "off":
            payload["reasoning"] = {"effort": request.reasoning}
        if request.json_object_mode:
            payload["response_format"] = {"type": "json_object"}

        started = time.monotonic()
        response = await self._post(payload)
        latency_ms = (time.monotonic() - started) * 1000
        _require_ok_response(response)
        data = _response_json(response)
        if data.get("error") is not None:
            raise ModelResponseError(_provider_error_details(data))

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
            raise ModelResponseError("model endpoint returned no choices")
        choice = choices[0]
        if choice.get("finish_reason") == "length":
            raise ModelResponseError("model endpoint truncated the answer")
        message = choice.get("message")
        if not isinstance(message, Mapping):
            raise ModelResponseError("model endpoint returned no assistant message")
        content = _join_content(message.get("content"))
        if not content.strip():
            raise ModelResponseError("model endpoint returned an empty answer")

        usage_payload = data.get("usage")
        if usage_payload is None:
            usage = Usage()
        elif isinstance(usage_payload, Mapping):
            usage = _tokens_usage(
                usage_payload.get("prompt_tokens"),
                usage_payload.get("completion_tokens"),
                usage_payload.get("total_tokens"),
                usage_payload.get("cost"),
            )
        else:
            raise ModelResponseError("model endpoint returned invalid usage")

        finish_reason = choice.get("finish_reason")
        reported_model = data.get("model")
        return ModelResult(
            provider="own_key",
            model=reported_model if isinstance(reported_model, str) and reported_model else model,
            content=content,
            reasoning=_reasoning_text(message),
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
            usage=usage,
            latency_ms=latency_ms,
            endpoint=OPENROUTER_ENDPOINT,
        )

    async def _post(self, payload: dict[str, Any]) -> httpx.Response:
        client = httpx.AsyncClient(
            transport=self._transport,
            timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
            trust_env=False,
            follow_redirects=False,
        )
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        try:
            return await client.post(OPENROUTER_ENDPOINT, json=payload, headers=headers)
        except httpx.TimeoutException:
            raise ModelUnavailable("model request timed out") from None
        except httpx.HTTPError:
            raise ModelUnavailable("model endpoint is unreachable") from None
        finally:
            await client.aclose()

    async def aclose(self) -> None:
        return None


def _require_api_key(api_key: object, label: str) -> str:
    if not isinstance(api_key, str) or not api_key.strip():
        raise ModelConfigurationError(f"a {label} API key is required")
    if api_key != api_key.strip() or any(character in _CONTROL_CHARS for character in api_key):
        raise ModelConfigurationError(f"the {label} API key is malformed")
    return api_key


def _custom_request_url(base_url: str, suffix: str) -> tuple[str, str, int]:
    scheme, host, port, path = _split_custom_base(base_url)
    url = f"{scheme}://{_format_host(host)}:{port}{path}{suffix}"
    return url, host, port


def _validate_custom_request(
    base_url: str, resolver: Resolver | None, *, scheme: str, host: str, port: int
) -> None:
    addresses = _resolve_destination(host, port, resolver)
    if scheme == "http" and not _is_private_destination(addresses):
        raise ModelConfigurationError(
            "custom base URL must use https unless the host is loopback or private"
        )


async def _custom_post(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    transport: httpx.AsyncBaseTransport | None,
    timeout: float,
) -> httpx.Response:
    client = httpx.AsyncClient(
        transport=transport,
        timeout=httpx.Timeout(timeout, connect=min(5.0, timeout)),
        trust_env=False,
        follow_redirects=False,
    )
    try:
        return await client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException:
        raise ModelUnavailable("model request timed out") from None
    except httpx.HTTPError:
        raise ModelUnavailable("model endpoint is unreachable") from None
    finally:
        await client.aclose()


class OpenAiCompatibleClient:
    provider: ProviderName = "openai_compatible"

    def __init__(
        self,
        api_key: str,
        base_url: str,
        *,
        model: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._api_key = _require_api_key(api_key, "OpenAI-compatible")
        self._base_url = validate_custom_base_url(base_url, resolver=resolver)
        self._model = _validate_model_name(model)
        self._transport = transport
        self._resolver = resolver
        self._timeout = _bounded_timeout(timeout)

    async def complete(self, request: ModelRequest) -> ModelResult:
        scheme, host, port, path = _split_custom_base(self._base_url)
        _validate_custom_request(
            self._base_url, self._resolver, scheme=scheme, host=host, port=port
        )
        url = f"{scheme}://{_format_host(host)}:{port}{path}/chat/completions"
        model = request.model or self._model
        if not model:
            raise ModelConfigurationError("a model name is required")
        payload: dict[str, Any] = {
            "model": model,
            "messages": _message_payload(request),
            "stream": False,
            "temperature": request.temperature,
            "max_tokens": request.max_output_tokens,
        }
        if request.json_object_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        started = time.monotonic()
        response = await _custom_post(url, payload, headers, self._transport, self._timeout)
        latency_ms = (time.monotonic() - started) * 1000
        _require_ok_response(response)
        data = _response_json(response)
        if data.get("error") is not None:
            raise ModelResponseError(_provider_error_details(data))
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
            raise ModelResponseError("model endpoint returned no choices")
        choice = choices[0]
        if choice.get("finish_reason") == "length":
            raise ModelResponseError("model endpoint truncated the answer")
        message = choice.get("message")
        if not isinstance(message, Mapping):
            raise ModelResponseError("model endpoint returned no assistant message")
        content = _join_content(message.get("content"))
        if not content.strip():
            raise ModelResponseError("model endpoint returned an empty answer")
        usage_payload = data.get("usage")
        if usage_payload is None:
            usage = Usage()
        elif isinstance(usage_payload, Mapping):
            usage = _tokens_usage(
                usage_payload.get("prompt_tokens"),
                usage_payload.get("completion_tokens"),
                usage_payload.get("total_tokens"),
                usage_payload.get("cost"),
            )
        else:
            raise ModelResponseError("model endpoint returned invalid usage")
        finish_reason = choice.get("finish_reason")
        reported_model = data.get("model")
        return ModelResult(
            provider="openai_compatible",
            model=(reported_model if isinstance(reported_model, str) and reported_model else model),
            content=content,
            reasoning=_reasoning_text(message),
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
            usage=usage,
            latency_ms=latency_ms,
            endpoint=url,
        )

    async def aclose(self) -> None:
        return None


def _anthropic_text_content(content: object) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, Mapping):
            continue
        block_type = block.get("type")
        if block_type == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


class AnthropicCompatibleClient:
    provider: ProviderName = "anthropic_compatible"

    def __init__(
        self,
        api_key: str,
        base_url: str,
        *,
        model: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._api_key = _require_api_key(api_key, "Anthropic-compatible")
        self._base_url = validate_custom_base_url(base_url, resolver=resolver)
        self._model = _validate_model_name(model)
        self._transport = transport
        self._resolver = resolver
        self._timeout = _bounded_timeout(timeout)

    async def complete(self, request: ModelRequest) -> ModelResult:
        scheme, host, port, path = _split_custom_base(self._base_url)
        _validate_custom_request(
            self._base_url, self._resolver, scheme=scheme, host=host, port=port
        )
        url = f"{scheme}://{_format_host(host)}:{port}{path}/v1/messages"
        model = request.model or self._model
        if not model:
            raise ModelConfigurationError("a model name is required")
        system_text: list[str] = []
        messages: list[dict[str, str]] = []
        for message in request.messages:
            if message.role == "system":
                system_text.append(message.content)
            elif message.role in ("user", "assistant"):
                messages.append({"role": message.role, "content": message.content})
        payload: dict[str, Any] = {
            "model": model,
            "max_tokens": request.max_output_tokens,
            "messages": messages,
        }
        if system_text:
            payload["system"] = "\n\n".join(system_text)
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        started = time.monotonic()
        response = await _custom_post(url, payload, headers, self._transport, self._timeout)
        latency_ms = (time.monotonic() - started) * 1000
        _require_ok_response(response)
        data = _response_json(response)
        if data.get("type") == "error" or data.get("error") is not None:
            raise ModelResponseError(_provider_error_details(data))
        stop_reason = data.get("stop_reason")
        if stop_reason == "max_tokens":
            raise ModelResponseError("model endpoint truncated the answer")
        content = _anthropic_text_content(data.get("content"))
        if not content.strip():
            raise ModelResponseError("model endpoint returned an empty answer")
        usage_payload = data.get("usage")
        if usage_payload is None:
            usage = Usage()
        elif isinstance(usage_payload, Mapping):
            usage = _tokens_usage(
                usage_payload.get("input_tokens"),
                usage_payload.get("output_tokens"),
                None,
                usage_payload.get("cost"),
            )
        else:
            raise ModelResponseError("model endpoint returned invalid usage")
        reported_model = data.get("model")
        return ModelResult(
            provider="anthropic_compatible",
            model=(reported_model if isinstance(reported_model, str) and reported_model else model),
            content=content,
            finish_reason=stop_reason if isinstance(stop_reason, str) else None,
            usage=usage,
            latency_ms=latency_ms,
            endpoint=url,
        )

    async def aclose(self) -> None:
        return None


class AppleLocalModelClient:
    """On-device Foundation Models client backed by ``auto-extract-swift``."""

    provider: ProviderName = "apple_local"

    def __init__(
        self,
        binary: str | os.PathLike[str] | None = None,
        *,
        timeout: float = 60.0,
    ) -> None:
        resolved = _discovered_apple_local_binary() if binary is None else Path(binary)
        value = str(resolved)
        if not resolved.is_absolute():
            raise ModelConfigurationError("the Apple local model binary path must be absolute")
        if any(character in _CONTROL_CHARS for character in value):
            raise ModelConfigurationError("the Apple local model binary path is malformed")
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            raise ModelConfigurationError("the Apple local model binary is missing")
        self._binary = value
        self._timeout = _bounded_timeout(timeout)

    async def complete(self, request: ModelRequest) -> ModelResult:
        prompt = _apple_local_prompt(request.messages)
        started = time.monotonic()
        stdout = await self._run(prompt)
        latency_ms = (time.monotonic() - started) * 1000
        payload = _apple_local_payload(stdout)
        content = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return ModelResult(
            provider="apple_local",
            model=request.model or DEFAULT_APPLE_LOCAL_MODEL,
            content=content,
            finish_reason="stop",
            usage=Usage(),
            latency_ms=latency_ms,
            endpoint=self._binary,
        )

    async def _run(self, prompt: str) -> bytes:
        try:
            process = await asyncio.create_subprocess_exec(
                self._binary,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            raise ModelUnavailable("the Apple local model binary is unreachable") from None
        try:
            stdout, _ = await asyncio.wait_for(
                process.communicate(prompt.encode("utf-8")), timeout=self._timeout
            )
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            raise ModelUnavailable("Apple local model request timed out") from None
        if len(stdout) > MAX_RESPONSE_BYTES:
            raise ModelResponseError("Apple local model response is too large")
        if process.returncode != 0:
            raise ModelResponseError("Apple local model exited with an error")
        return stdout

    async def aclose(self) -> None:
        return None


def _discovered_apple_local_binary() -> Path:
    """Fixed trusted binary: absolute env override, else ``PATH`` lookup.

    No request input can select the executable. A ``PATH`` hit is accepted
    only when it is already absolute, so a relative ``PATH`` entry (which
    could resolve inside the working directory) is ignored rather than
    silently downgraded. When nothing usable is installed the returned path
    does not exist, so the caller's missing-binary check reports the safe
    configuration error instead of guessing a developer-machine location.
    """

    override = os.environ.get(APPLE_LOCAL_BIN_ENV)
    if override:
        return Path(override)
    found = shutil.which(APPLE_LOCAL_BIN_NAME)
    if found is None:
        return Path(APPLE_LOCAL_BIN_NAME)
    candidate = Path(found)
    if not candidate.is_absolute():
        return Path(APPLE_LOCAL_BIN_NAME)
    return candidate


def _apple_local_prompt(messages: Sequence[ModelMessage]) -> str:
    parts: list[str] = []
    for message in messages:
        if message.role == "system":
            parts.append(f"System instructions:\n{message.content}")
        elif message.role == "user":
            parts.append(f"User:\n{message.content}")
        else:
            parts.append(f"Assistant:\n{message.content}")
    return "\n\n".join(parts)


def _apple_local_payload(stdout: bytes) -> dict[str, Any]:
    try:
        text = stdout.decode("utf-8").strip()
    except UnicodeDecodeError:
        raise ModelResponseError("Apple local model returned an invalid response") from None
    if not text or "\n" in text or "\r" in text:
        raise ModelResponseError("Apple local model returned an invalid response")
    try:
        payload = json.loads(text)
    except ValueError:
        raise ModelResponseError("Apple local model returned an invalid response") from None
    if not isinstance(payload, dict):
        raise ModelResponseError("Apple local model returned an invalid response")
    if "error" in payload:
        if payload.get("error") == "model_unavailable":
            raise ModelUnavailable("the Apple local model is unavailable")
        raise ModelResponseError("Apple local model failed to produce a profile")
    if not payload or not set(payload) <= APPLE_LOCAL_PROFILE_KEYS:
        raise ModelResponseError("Apple local model returned an invalid profile")
    return payload


class LlmSettingsPatch(BaseModel):
    """Only writable model settings; an omitted field keeps its stored value."""

    model_config = ConfigDict(extra="forbid")

    provider: ProviderName | None = None
    model: str | None = None
    local_base_url: str | None = None
    custom_base_url: str | None = None
    num_ctx: int | None = Field(default=None, ge=MIN_NUM_CTX, le=MAX_NUM_CTX)
    reasoning: ReasoningEffort | None = None
    api_key: str | None = None

    @field_validator("model")
    @classmethod
    def _model(cls, value: object) -> str | None:
        return _validate_model_name(value)

    @field_validator("api_key")
    @classmethod
    def _api_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if any(character in _CONTROL_CHARS for character in value):
            raise ValueError("api_key must not contain control characters")
        if len(value) > 4096:
            raise ValueError("api_key is too long")
        return value


class LlmStoredSettings(BaseModel):
    """Persisted model settings; the key is hidden from ``repr`` and views."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: ProviderName = "none"
    model: str | None = None
    local_base_url: str | None = None
    custom_base_url: str | None = None
    num_ctx: int = Field(default=4096, ge=MIN_NUM_CTX, le=MAX_NUM_CTX)
    reasoning: ReasoningEffort = "off"
    api_key: str | None = Field(default=None, repr=False)
    updated_at: datetime | None = None

    @field_validator("api_key")
    @classmethod
    def _hide_key(cls, value: str | None) -> str | None:
        return value or None


class LlmSettingsView(BaseModel):
    """The public DTO. It has no field that could carry the secret."""

    model_config = ConfigDict(extra="forbid")

    provider: ProviderName
    model: str | None
    local_base_url: str | None
    custom_base_url: str | None
    num_ctx: int
    reasoning: ReasoningEffort
    api_key_configured: bool
    updated_at: datetime | None


def _validate_user_id(user_id: object) -> UUID:
    if not isinstance(user_id, UUID):
        raise UnsafeLlmPath("user id must be a UUID")
    return user_id


class LlmSettingsStore:
    """Atomic ``0600`` per-user model settings beneath the settings data dir."""

    def __init__(self, data_dir: Path) -> None:
        self._root = Path(os.path.abspath(data_dir))
        if self._root.is_symlink():
            raise UnsafeLlmPath("data directory must not be a symlink")

    def path(self, user_id: UUID) -> Path:
        return self._directory(user_id, create=False) / FILE_NAME

    def read(self, user_id: UUID) -> LlmStoredSettings:
        identifier = _validate_user_id(user_id)
        directory = self._directory(identifier, create=False)
        target = directory / FILE_NAME
        if target.is_symlink():
            raise UnsafeLlmPath("model settings file must not be a symlink")
        if not target.is_file():
            return LlmStoredSettings()
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
            return LlmStoredSettings.model_validate(payload)
        except (OSError, ValueError, TypeError):
            raise ModelConfigurationError("stored model settings are unreadable") from None

    def view(self, user_id: UUID) -> LlmSettingsView:
        stored = self.read(user_id)
        return LlmSettingsView(
            provider=stored.provider,
            model=stored.model,
            local_base_url=stored.local_base_url,
            custom_base_url=stored.custom_base_url,
            num_ctx=stored.num_ctx,
            reasoning=stored.reasoning,
            api_key_configured=stored.api_key is not None,
            updated_at=stored.updated_at,
        )

    def write(self, user_id: UUID, patch: LlmSettingsPatch) -> LlmStoredSettings:
        identifier = _validate_user_id(user_id)
        current = self.read(identifier)
        changes = patch.model_dump(exclude_unset=True)

        document: dict[str, Any] = current.model_dump(mode="python")
        if "provider" in changes and changes["provider"] is not None:
            document["provider"] = changes["provider"]
        if "model" in changes:
            document["model"] = changes["model"]
        if "local_base_url" in changes:
            document["local_base_url"] = changes["local_base_url"]
        if "custom_base_url" in changes:
            document["custom_base_url"] = changes["custom_base_url"]
        if "num_ctx" in changes and changes["num_ctx"] is not None:
            document["num_ctx"] = changes["num_ctx"]
        if "reasoning" in changes and changes["reasoning"] is not None:
            document["reasoning"] = changes["reasoning"]
        if "api_key" in changes:
            document["api_key"] = changes["api_key"] or None

        provider = document["provider"]
        if provider == "none":
            document["model"] = None
            document["local_base_url"] = None
            document["custom_base_url"] = None
            document["api_key"] = None
        elif provider == "local":
            document["custom_base_url"] = None
            if not document["local_base_url"]:
                raise ModelConfigurationError("a local base URL is required")
            if not document["model"]:
                raise ModelConfigurationError("a local model name is required")
        elif provider == "own_key":
            document["custom_base_url"] = None
            explicit_clear = "api_key" in changes and not changes["api_key"]
            if not document["api_key"] and not explicit_clear:
                raise ModelConfigurationError("an OpenRouter API key is required")
            if not document["model"]:
                document["model"] = DEFAULT_OWN_KEY_MODEL
        elif provider in CUSTOM_PROVIDER_NAMES:
            document["local_base_url"] = None
            explicit_clear = "api_key" in changes and not changes["api_key"]
            if not document["custom_base_url"]:
                raise ModelConfigurationError("a custom base URL is required")
            if not document["model"]:
                raise ModelConfigurationError("a model name is required")
            if not document["api_key"] and not explicit_clear:
                raise ModelConfigurationError("an API key is required")
        elif provider == "apple_local":
            document["local_base_url"] = None
            document["custom_base_url"] = None
            document["api_key"] = None
            if "model" not in changes or not document["model"]:
                document["model"] = DEFAULT_APPLE_LOCAL_MODEL

        document["updated_at"] = datetime.now(UTC)
        updated = LlmStoredSettings.model_validate(document)
        self._atomic_write(identifier, updated.model_dump(mode="json"))
        return updated

    def _directory(self, user_id: object, *, create: bool) -> Path:
        identifier = _validate_user_id(user_id)
        base = self._root
        if base.is_symlink():
            raise UnsafeLlmPath("data directory must not be a symlink")
        if create:
            base.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = base / str(identifier)
        if directory.is_symlink():
            raise UnsafeLlmPath("model settings directory must not be a symlink")
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
        if not directory.is_dir():
            return directory
        if os.path.commonpath([str(base.resolve()), str(directory.resolve())]) != str(
            base.resolve()
        ):
            raise UnsafeLlmPath("model settings path leaves the data directory")
        return directory

    def _atomic_write(self, user_id: UUID, payload: Mapping[str, Any]) -> None:
        directory = self._directory(user_id, create=True)
        target = directory / FILE_NAME
        if target.is_symlink():
            raise UnsafeLlmPath("model settings file must not be a symlink")
        encoded = (
            json.dumps(dict(payload), sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        ).encode("utf-8")
        descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".llm-", suffix=".tmp")
        try:
            handle = os.fdopen(descriptor, "wb")
        except BaseException:
            os.close(descriptor)
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)
            raise
        try:
            with handle:
                os.fchmod(handle.fileno(), 0o600)
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
            os.chmod(target, 0o600)
            directory_descriptor = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)
            raise


__all__ = [
    "APPLE_LOCAL_BIN_ENV",
    "CUSTOM_PROVIDER_NAMES",
    "DEFAULT_APPLE_LOCAL_MODEL",
    "DEFAULT_OWN_KEY_MODEL",
    "MAX_NUM_CTX",
    "MAX_TIMEOUT_SECONDS",
    "MIN_NUM_CTX",
    "OPENROUTER_ENDPOINT",
    "OWN_KEY_MODEL_ALIAS",
    "AnthropicCompatibleClient",
    "AppleLocalModelClient",
    "LlmSettingsPatch",
    "LlmSettingsStore",
    "LlmSettingsView",
    "LlmStoredSettings",
    "LocalModelClient",
    "ModelClient",
    "ModelConfigurationError",
    "ModelError",
    "ModelMessage",
    "ModelRequest",
    "ModelResponseError",
    "ModelResult",
    "ModelUnavailable",
    "NoneModelClient",
    "OpenAiCompatibleClient",
    "OwnKeyClient",
    "ProviderName",
    "ReasoningEffort",
    "UnsafeLlmPath",
    "Usage",
    "validate_custom_base_url",
    "validate_local_base_url",
]
