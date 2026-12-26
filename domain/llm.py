"""Model clients, routing, and the write-only per-user secret store.

Providers have explicit, separate trust boundaries:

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
* ``apple_local`` uses the bundled native Foundation Models executable, or an
  explicitly configured private Mac companion when Hireex runs in Docker. The
  executable and companion address are administrator configuration, never
  per-request selections. The versioned protocol supports arbitrary task output
  and reports runtime availability without performing a generation.
* ``huggingface`` and ``cloudflare_workers_ai`` use their fixed HTTPS endpoints,
  exact requested models and credentials bound to that provider/account. Custom
  OpenAI-compatible and Anthropic-compatible endpoints bind credentials to the
  selected protocol and canonical URL. Every compatible request resolves and
  pins its destination, rejects redirects and ambient proxies, and bounds both
  the complete operation and the streamed response. No fallback or retry occurs.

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
import errno
import fcntl
import hashlib
import ipaddress
import json
import math
import os
import re
import shutil
import socket
import stat
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, field_validator

ProviderName = Literal[
    "none",
    "local",
    "own_key",
    "apple_local",
    "openai_compatible",
    "anthropic_compatible",
    "huggingface",
    "cloudflare_workers_ai",
]
CUSTOM_PROVIDER_NAMES: frozenset[ProviderName] = frozenset(
    {"openai_compatible", "anthropic_compatible"}
)
COMPATIBLE_PROVIDER_NAMES: frozenset[ProviderName] = CUSTOM_PROVIDER_NAMES | {
    "huggingface",
    "cloudflare_workers_ai",
}
REMOTE_PROVIDER_NAMES: frozenset[ProviderName] = COMPATIBLE_PROVIDER_NAMES | {"own_key"}
ReasoningEffort = Literal["off", "low", "medium", "high"]
MessageRole = Literal["system", "user", "assistant"]

OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
# Route only to providers that do not collect prompts. The service default is
# "allow". https://openrouter.ai/docs/guides/routing/provider-selection
OPENROUTER_PROVIDER_PREFERENCES: Mapping[str, str] = {"data_collection": "deny"}
HUGGINGFACE_ENDPOINT = "https://router.huggingface.co/v1/chat/completions"
CLOUDFLARE_API_BASE = "https://api.cloudflare.com/client/v4/accounts"
# Explicit provider names from HF's routing/provider documentation, reviewed 2026-12-09.
# Selection policies (auto/fastest/cheapest/preferred) are deliberately absent.
HF_UPSTREAMS = frozenset(
    {
        "amazon-bedrock",
        "baseten",
        "cerebras",
        "cohere",
        "coreweave",
        "deepinfra",
        "digitalocean",
        "featherless",
        "fireworks",
        "liquid",
        "mistral",
        "moonshotai",
        "nebius",
        "novita",
        "parasail",
        "perplexity",
        "primeintellect",
        "reka",
        "tencent",
        "together",
        "z-ai",
    }
)
# Workers AI's documented non-streaming JSON Mode model set, reviewed 2026-12-09.
CLOUDFLARE_JSON_MODELS = frozenset(
    {
        "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        "@cf/meta/llama-3-8b-instruct",
        "@cf/meta/llama-3.1-8b-instruct",
        "@hf/nousresearch/hermes-2-pro-mistral-7b",
        "@hf/thebloke/deepseek-coder-6.7b-instruct-awq",
        "@cf/deepseek-ai/deepseek-r1-distill-qwen-32b",
    }
)
DEFAULT_OWN_KEY_MODEL = "deepseek/deepseek-v4.1-flash-1017"
OWN_KEY_MODEL_ALIAS = "deepseek/deepseek-v4.1-flash-20261017"

DEFAULT_APPLE_LOCAL_MODEL = "apple-foundation-model"
APPLE_LOCAL_BIN_ENV = "HIREEX_APPLE_LOCAL_BIN"
APPLE_LOCAL_BIN_NAME = "hireex-apple-foundation"
APPLE_LOCAL_BIN_ROOT = (
    Path(__file__).resolve().parents[1] / "native" / "apple-foundation" / ".build"
)
APPLE_LOCAL_URL_ENV = "HIREEX_APPLE_LOCAL_URL"
APPLE_LOCAL_TOKEN_ENV = "HIREEX_APPLE_LOCAL_TOKEN"
APPLE_PROTOCOL_VERSION = 1
APPLE_UNAVAILABLE_REASONS = frozenset(
    {
        "device_not_eligible",
        "intelligence_disabled",
        "model_not_ready",
        "unsupported_platform",
        "model_unavailable",
    }
)

MAX_OUTPUT_TOKENS = 8192
MIN_NUM_CTX = 512
MAX_NUM_CTX = 131072
MAX_TIMEOUT_SECONDS = 300.0
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_MESSAGES = 64
MAX_MESSAGE_CHARS = 200_000
_LOCAL_REQUEST_PATHS = {
    ("POST", "/api/chat"): "/api/chat",
    ("GET", "/api/tags"): "/api/tags",
    ("POST", "/api/pull"): "/api/pull",
}

FILE_NAME = "llm.json"
_METADATA_ADDRESSES = frozenset(
    {
        "169.254.169.254",
        "fd00:ec2::254",
        "100.100.100.200",
        "192.0.0.192",
    }
)
_MODEL_PATTERN = re.compile(r"(?:@(?:cf|hf)/)?[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}")
_CONTROL_CHARS = frozenset(chr(code) for code in range(32)) | {chr(127)}


class ModelError(Exception):
    """Base error whose message is safe to return to the caller."""


class ModelConfigurationError(ModelError):
    """The provider, endpoint, model, or key is missing or invalid (422)."""


class BackgroundConsentConflict(ModelConfigurationError):
    """The request did not confirm the current background scoring destination."""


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
    if not isinstance(value, str) or len(value) > 120 or not _MODEL_PATTERN.fullmatch(value):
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
    """Completion surface; callers validate provider content against their schema."""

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
    # IPv6 loopback (::1) is also classified as reserved by ipaddress.
    if address.is_loopback:
        return True
    if address.is_unspecified or address.is_reserved:
        return False
    return address.is_private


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
    validated: list[str] = []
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
        validated.append(str(address))
    return validated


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
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": _message_payload(request),
            "stream": False,
            "options": {
                "num_ctx": request.num_ctx,
                "num_predict": request.max_output_tokens,
                "temperature": request.temperature,
            },
        }
        if request.json_object_mode:
            payload["format"] = "json"
        if request.reasoning != "off":
            payload["think"] = True

        started = time.monotonic()
        response = await self._request("POST", "/api/chat", payload)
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
            endpoint=str(response.request.url),
        )

    async def installed_models(self) -> dict[str, int]:
        response = await self._request("GET", "/api/tags")
        _require_ok_response(response)
        payload = _response_json(response)
        models = payload.get("models")
        if not isinstance(models, list):
            raise ModelResponseError("Ollama returned an invalid model list")
        result: dict[str, int] = {}
        for item in models:
            if not isinstance(item, dict):
                continue
            try:
                name = _validate_model_name(item.get("name") or item.get("model"))
            except ValueError:
                continue
            if name:
                result[name] = _safe_int(item.get("size")) or 0
        return result

    async def pull_model(self, model: str) -> None:
        try:
            name = _validate_model_name(model)
        except ValueError:
            raise ModelConfigurationError("local model name is malformed") from None
        if not name:
            raise ModelConfigurationError("a local model name is required")
        response = await self._request("POST", "/api/pull", {"model": name, "stream": False})
        _require_ok_response(response)
        payload = _response_json(response)
        if payload.get("error") or payload.get("status") != "success":
            raise ModelResponseError("Ollama did not complete the model download")

    async def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> httpx.Response:
        fixed_path = _LOCAL_REQUEST_PATHS.get((method, path))
        if fixed_path is None:
            raise ModelConfigurationError("unsupported local model operation")
        scheme, host, port = _split_local_base(self._base_url)
        address = _local_destination(host, port, self._resolver)[0]
        url = httpx.URL(scheme=scheme, host=address, port=port, path=fixed_path)
        headers = {"Host": f"{_format_host(host)}:{port}"}
        client = httpx.AsyncClient(
            transport=self._transport,
            timeout=httpx.Timeout(self._timeout, connect=min(5.0, self._timeout)),
            trust_env=False,
            follow_redirects=False,
        )
        try:
            return await client.request(
                method,
                url,
                json=payload,
                headers=headers,
                extensions={"sni_hostname": host},
            )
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
        payload["provider"] = dict(OPENROUTER_PROVIDER_PREFERENCES)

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


def validate_custom_base_url(value: object, *, resolver: Resolver | None = None) -> str:
    """Validate configuration shape only; DNS is awaited at the request boundary.

    ``resolver`` is retained for callers from the earlier compatible-provider
    interface. Construction and saving must not block an event loop on DNS.
    """

    if (
        not isinstance(value, str)
        or not value
        or any(character.isspace() or character in _CONTROL_CHARS for character in value)
    ):
        raise ModelConfigurationError("custom base URL is malformed")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ModelConfigurationError("custom base URL is malformed") from None
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or parts.path.rstrip("/") not in {"", "/v1"}
        or "%" in parts.hostname
    ):
        raise ModelConfigurationError("custom base URL must name a host and optional /v1 path")
    if parts.hostname.lower() in {"models.github.ai", "models.inference.ai.azure.com"}:
        raise ModelConfigurationError("GitHub Models is retired")
    if port is not None and not 1 <= port <= 65535:
        raise ModelConfigurationError("custom base URL port is out of range")
    suffix = f":{port}" if port and port != (443 if parts.scheme == "https" else 80) else ""
    return f"{parts.scheme}://{_format_host(parts.hostname)}{suffix}{parts.path.rstrip('/')}"


def _require_api_key(api_key: object) -> str:
    if not isinstance(api_key, str) or not api_key:
        raise ModelConfigurationError("an API key is required")
    if (
        api_key != api_key.strip()
        or not api_key.isascii()
        or len(api_key) > 4096
        or any(character in _CONTROL_CHARS for character in api_key)
    ):
        raise ModelConfigurationError("the API key is malformed")
    return api_key


def _cloudflare_endpoint(account_id: object) -> str:
    if not isinstance(account_id, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", account_id):
        raise ModelConfigurationError("a 32-character Cloudflare account ID is required")
    return f"{CLOUDFLARE_API_BASE}/{account_id}/ai/v1/chat/completions"


def _validate_huggingface_model(model: str) -> None:
    name, separator, upstream = model.rpartition(":")
    if not separator or "/" not in name or ":" in name or upstream not in HF_UPSTREAMS:
        raise ModelConfigurationError(
            "Hugging Face requires an exact model with a named provider suffix"
        )


def _validate_cloudflare_model(model: str) -> None:
    if not re.fullmatch(r"@(?:cf|hf)/[A-Za-z0-9][A-Za-z0-9._/-]*", model):
        raise ModelConfigurationError(
            "a Workers AI model ID beginning with @cf/ or @hf/ is required"
        )


def _compatible_destination(
    host: str, port: int, resolver: Resolver | None, *, allow_private: bool, scheme: str
) -> str:
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    try:
        addresses = [str(literal)] if literal else list((resolver or _system_resolver)(host, port))
    except (OSError, ValueError, ModelError):
        raise ModelConfigurationError("model host could not be resolved") from None
    if not addresses:
        raise ModelConfigurationError("model host could not be resolved")
    kinds: set[bool] = set()
    validated: list[str] = []
    for raw in addresses:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            raise ModelConfigurationError("model host resolved to an invalid address") from None
        local = _allowed_local_address(address)
        mapped = getattr(address, "ipv4_mapped", None)
        if (
            str(address) in _METADATA_ADDRESSES
            or (mapped is not None and str(mapped) in _METADATA_ADDRESSES)
            or address.is_multicast
            or address.is_link_local
            or address.is_unspecified
            or (address.is_reserved and not address.is_loopback)
            or (not local and not address.is_global)
            or (local and not allow_private)
        ):
            raise ModelConfigurationError("model host resolved to a disallowed address")
        kinds.add(local)
        validated.append(str(address))
    if len(kinds) != 1 or (scheme == "http" and kinds != {True}):
        raise ModelConfigurationError("model host must resolve entirely to an allowed destination")
    return validated[0]


async def _bounded_compatible_post(
    endpoint: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    *,
    transport: httpx.AsyncBaseTransport | None,
    resolver: Resolver | None,
    timeout: float,
    allow_private: bool,
) -> dict[str, Any]:
    """One attempt, pinned DNS/TLS, bounded bytes and time, resources owned by this loop."""

    parts = urlsplit(endpoint)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(encoded) > MAX_RESPONSE_BYTES:
        raise ModelConfigurationError("model request is too large")
    try:
        async with asyncio.timeout(timeout):
            address = await asyncio.to_thread(
                _compatible_destination,
                host,
                port,
                resolver,
                allow_private=allow_private,
                scheme=parts.scheme,
            )
            url = f"{parts.scheme}://{_format_host(address)}:{port}{parts.path}"
            headers = {
                **headers,
                "Host": parts.netloc,
                "Content-Type": "application/json",
                "Accept-Encoding": "identity",
            }
            async with (
                httpx.AsyncClient(
                    transport=transport,
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx.Timeout(timeout, connect=min(5.0, timeout)),
                ) as client,
                client.stream(
                    "POST",
                    url,
                    content=encoded,
                    headers=headers,
                    extensions={"sni_hostname": host},
                ) as response,
            ):
                if 300 <= response.status_code < 400:
                    raise ModelResponseError("model endpoint redirected the request")
                if response.status_code != 200:
                    # Provider bodies can echo credentials or CV text: never surface them.
                    raise ModelResponseError(
                        f"model endpoint returned status {response.status_code}"
                    )
                # Bound the bytes read before any untrusted decompression can run.
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ModelResponseError("model endpoint returned an unsupported encoding")
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise ModelResponseError("model response is too large")
                    body.extend(chunk)
                try:
                    data = json.loads(body, parse_constant=_reject_apple_json_constant)
                except (ValueError, UnicodeError):
                    raise ModelResponseError("model endpoint returned invalid JSON") from None
                if not isinstance(data, dict):
                    raise ModelResponseError("model endpoint returned an invalid response")
                return data
    except (TimeoutError, httpx.TimeoutException):
        raise ModelUnavailable("model request timed out") from None
    except httpx.HTTPError:
        raise ModelUnavailable("model endpoint is unreachable") from None


class OpenAiCompatibleClient:
    """Non-streaming text/JSON chat; unsupported controls fail before any request."""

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
        allow_private: bool = False,
    ) -> None:
        self._api_key = _require_api_key(api_key)
        self._base_url = validate_custom_base_url(base_url)
        self._endpoint = self._base_url + "/chat/completions"
        self._model = _validate_model_name(model)
        self._transport, self._resolver = transport, resolver
        self._timeout = _bounded_timeout(timeout)
        self._allow_private = allow_private
        if urlsplit(self._base_url).hostname == "router.huggingface.co" and (
            self.provider not in {"huggingface", "openai_compatible"}
            or self._base_url != "https://router.huggingface.co/v1"
        ):
            raise ModelConfigurationError("Hugging Face requires its fixed chat endpoint")
        if urlsplit(self._base_url).scheme == "http" and not allow_private:
            raise ModelConfigurationError("remote model endpoints must use HTTPS")

    def _payload(self, request: ModelRequest, model: str) -> dict[str, Any]:
        if request.reasoning != "off":
            raise ModelConfigurationError("this provider does not support reasoning controls")
        host = urlsplit(self._endpoint).hostname
        if self.provider == "huggingface" or host == "router.huggingface.co":
            if self._endpoint != HUGGINGFACE_ENDPOINT:
                raise ModelConfigurationError("Hugging Face requires its fixed chat endpoint")
            _validate_huggingface_model(model)
        if self.provider == "cloudflare_workers_ai":
            _validate_cloudflare_model(model)
            if request.json_object_mode and model not in CLOUDFLARE_JSON_MODELS:
                raise ModelConfigurationError("this Workers AI model does not support JSON mode")
        payload: dict[str, Any] = {
            "model": model,
            "messages": _message_payload(request),
            "stream": False,
            "temperature": request.temperature,
            "max_tokens": request.max_output_tokens,
        }
        if request.json_object_mode:
            payload["response_format"] = {"type": "json_object"}
        return payload

    def _result(self, data: dict[str, Any], model: str, latency_ms: float) -> ModelResult:
        if data.get("error") is not None or data.get("success") is False:
            raise ModelResponseError("model endpoint refused the request")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
            raise ModelResponseError("model endpoint returned no choices")
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, Mapping):
            raise ModelResponseError("model endpoint returned no assistant message")
        if message.get("refusal") or choice.get("finish_reason") == "content_filter":
            raise ModelResponseError("model endpoint refused the request")
        if message.get("tool_calls") or choice.get("finish_reason") == "tool_calls":
            raise ModelResponseError("model endpoint returned unsupported tool calls")
        if choice.get("finish_reason") != "stop":
            raise ModelResponseError("model endpoint returned an incomplete answer")
        content = _join_content(message.get("content"))
        if not content.strip():
            raise ModelResponseError("model endpoint returned an empty answer")
        reported = data.get("usage")
        if reported is not None and not isinstance(reported, Mapping):
            raise ModelResponseError("model endpoint returned invalid usage")
        usage = (
            Usage()
            if reported is None
            else _tokens_usage(
                reported.get("prompt_tokens"),
                reported.get("completion_tokens"),
                reported.get("total_tokens"),
                reported.get("cost"),
            )
        )
        # Keep the selected routing suffix in provenance; upstream model aliases
        # must never replace the user's saved selection.
        return ModelResult(
            provider=self.provider,
            model=model,
            content=content,
            usage=usage,
            reasoning=_reasoning_text(message),
            finish_reason="stop",
            latency_ms=latency_ms,
            endpoint=self._endpoint,
        )

    async def complete(self, request: ModelRequest) -> ModelResult:
        model = request.model or self._model
        if not model:
            raise ModelConfigurationError("a model name is required")
        payload = self._payload(request, model)
        started = time.monotonic()
        data = await _bounded_compatible_post(
            self._endpoint,
            payload,
            self._headers(),
            transport=self._transport,
            resolver=self._resolver,
            timeout=self._timeout,
            allow_private=self._allow_private,
        )
        result = self._result(data, model, (time.monotonic() - started) * 1000)
        if request.json_object_mode:
            try:
                parsed = json.loads(result.content, parse_constant=_reject_apple_json_constant)
            except ValueError:
                raise ModelResponseError("model endpoint returned an invalid JSON object") from None
            if not isinstance(parsed, dict):
                raise ModelResponseError("model endpoint returned an invalid JSON object")
        return result

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._api_key}"}

    async def aclose(self) -> None:
        return None


class HuggingFaceClient(OpenAiCompatibleClient):
    provider: ProviderName = "huggingface"

    def __init__(
        self,
        api_key: str,
        *,
        model: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver | None = None,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(
            api_key,
            "https://router.huggingface.co/v1",
            model=model,
            transport=transport,
            resolver=resolver,
            timeout=timeout,
        )


class CloudflareWorkersAiClient(OpenAiCompatibleClient):
    provider: ProviderName = "cloudflare_workers_ai"

    def __init__(
        self,
        api_key: str,
        account_id: str,
        *,
        model: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver | None = None,
        timeout: float = 60.0,
    ) -> None:
        super().__init__(
            api_key,
            "https://api.cloudflare.com",
            model=model,
            transport=transport,
            resolver=resolver,
            timeout=timeout,
        )
        self._endpoint = _cloudflare_endpoint(account_id)


_ANTHROPIC_MESSAGES_VERSION = "2026-10-21"


def _anthropic_api_version(base_url: str) -> str:
    canonical = validate_custom_base_url(base_url)
    if canonical in {"https://api.anthropic.com", "https://api.anthropic.com/v1"}:
        return _ANTHROPIC_MESSAGES_VERSION
    return "2023-06-01"


class AnthropicCompatibleClient(OpenAiCompatibleClient):
    provider: ProviderName = "anthropic_compatible"

    def __init__(self, api_key: str, base_url: str, **kwargs: Any) -> None:
        super().__init__(api_key, base_url, **kwargs)
        self._endpoint = self._base_url.removesuffix("/v1") + "/v1/messages"
        self._api_version = _anthropic_api_version(self._base_url)

    def _payload(self, request: ModelRequest, model: str) -> dict[str, Any]:
        if request.json_object_mode or request.reasoning != "off":
            raise ModelConfigurationError(
                "this provider does not support JSON or reasoning controls"
            )
        payload = {
            "model": model,
            "max_tokens": request.max_output_tokens,
            "stream": False,
            "system": "\n\n".join(m.content for m in request.messages if m.role == "system"),
            "messages": [m.model_dump() for m in request.messages if m.role != "system"],
        }
        if self._api_version == "2023-06-01":
            payload["temperature"] = request.temperature
        return payload

    def _headers(self) -> dict[str, str]:
        return {"x-api-key": self._api_key, "anthropic-version": self._api_version}

    def _result(self, data: dict[str, Any], model: str, latency_ms: float) -> ModelResult:
        if data.get("type") == "error" or data.get("error") is not None:
            raise ModelResponseError("model endpoint refused the request")
        if data.get("stop_reason") != "end_turn":
            raise ModelResponseError("model endpoint returned an incomplete answer")
        blocks = data.get("content")
        if not isinstance(blocks, list) or any(
            not isinstance(block, dict) or block.get("type") != "text" for block in blocks
        ):
            raise ModelResponseError("model endpoint returned unsupported content")
        content = _join_content(blocks)
        if not content.strip():
            raise ModelResponseError("model endpoint returned an empty answer")
        reported = data.get("usage")
        if reported is not None and not isinstance(reported, Mapping):
            raise ModelResponseError("model endpoint returned invalid usage")
        usage = (
            Usage()
            if reported is None
            else _tokens_usage(
                reported.get("input_tokens"),
                reported.get("output_tokens"),
                None,
                None,
            )
        )
        return ModelResult(
            provider=self.provider,
            model=model,
            content=content,
            finish_reason="end_turn",
            usage=usage,
            latency_ms=latency_ms,
            endpoint=self._endpoint,
        )


class AppleModelAvailability(BaseModel):
    """Content-free readiness of the configured native model or companion."""

    available: bool
    reason: str | None = None


class AppleLocalModelClient:
    """Apple's on-device model via the bundled native bridge or a Mac companion.

    The companion URL and optional bearer token are administrator configuration,
    never per-user request fields. Both paths use the same versioned protocol.
    """

    provider: ProviderName = "apple_local"

    def __init__(
        self,
        binary: str | os.PathLike[str] | None = None,
        *,
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver | None = None,
        native_only: bool = False,
    ) -> None:
        self._timeout = _bounded_timeout(timeout)
        self._transport = transport
        self._resolver = resolver
        self._base_url = None if native_only else os.environ.get(APPLE_LOCAL_URL_ENV)
        self._token = None if native_only else os.environ.get(APPLE_LOCAL_TOKEN_ENV)
        if self._token and any(character in _CONTROL_CHARS for character in self._token):
            raise ModelConfigurationError("the Apple companion token is malformed")
        self._binary: str | None = None
        if self._base_url:
            self._base_url = validate_local_base_url(self._base_url, resolver=resolver)
            return
        resolved = Path(binary) if binary is not None else _default_apple_local_binary()
        value = str(resolved)
        if not resolved.is_absolute():
            raise ModelConfigurationError("the Apple local model binary path must be absolute")
        if any(character in _CONTROL_CHARS for character in value):
            raise ModelConfigurationError("the Apple local model binary path is malformed")
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            raise ModelConfigurationError("the Apple local model binary is missing")
        self._binary = value

    @classmethod
    async def availability(
        cls,
        *,
        binary: str | os.PathLike[str] | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver | None = None,
        native_only: bool = False,
    ) -> AppleModelAvailability:
        """Probe without generating, and keep unavailable reasons safe for the UI."""

        try:
            client = cls(
                binary,
                timeout=5.0,
                transport=transport,
                resolver=resolver,
                native_only=native_only,
            )
        except ModelConfigurationError:
            reason = (
                "configuration_error"
                if not native_only and os.environ.get(APPLE_LOCAL_URL_ENV)
                else "binary_missing"
            )
            return AppleModelAvailability(available=False, reason=reason)
        try:
            payload = await client._exchange(None)
            if payload.get("version") != APPLE_PROTOCOL_VERSION:
                return AppleModelAvailability(available=False, reason="invalid_response")
            if payload.get("available") is True:
                return AppleModelAvailability(available=True)
            if payload.get("available") is not False:
                return AppleModelAvailability(available=False, reason="invalid_response")
            raw_reason = payload.get("reason")
            return AppleModelAvailability(
                available=False,
                reason=(
                    raw_reason
                    if isinstance(raw_reason, str) and raw_reason in APPLE_UNAVAILABLE_REASONS
                    else "model_unavailable"
                ),
            )
        except ModelUnavailable as exc:
            reason = (
                "bridge_unauthorized"
                if str(exc) == "the Apple companion rejected its token"
                else "bridge_unreachable"
                if client._base_url
                else "model_unavailable"
            )
            return AppleModelAvailability(available=False, reason=reason)
        except ModelError:
            return AppleModelAvailability(available=False, reason="invalid_response")
        finally:
            await client.aclose()

    async def complete(self, request: ModelRequest) -> ModelResult:
        if request.model not in (None, DEFAULT_APPLE_LOCAL_MODEL):
            raise ModelConfigurationError("Apple Foundation Models uses the system model")
        payload = {
            "version": APPLE_PROTOCOL_VERSION,
            "messages": _message_payload(request),
            # Apple's range is 0...1; shared model requests permit 0...2.
            "temperature": min(request.temperature, 1.0),
            "max_output_tokens": request.max_output_tokens,
            "json_object_mode": request.json_object_mode,
        }
        started = time.monotonic()
        response = await self._exchange(payload)
        latency_ms = (time.monotonic() - started) * 1000
        content = _apple_local_content(response, json_object_mode=request.json_object_mode)
        return ModelResult(
            provider="apple_local",
            model=DEFAULT_APPLE_LOCAL_MODEL,
            content=content,
            finish_reason="stop" if response.get("finish_reason") == "stop" else None,
            usage=Usage(),
            latency_ms=latency_ms,
            endpoint=self._base_url or self._binary or "",
        )

    async def _exchange(self, payload: dict[str, Any] | None) -> dict[str, Any]:
        if self._base_url:
            return await self._request_companion(payload)
        return _apple_local_payload(await self._run(payload))

    async def _request_companion(self, payload: dict[str, Any] | None) -> dict[str, Any]:
        scheme, host, port = _split_local_base(self._base_url)
        # Resolve immediately before each connection and connect to that address.
        # SNI keeps certificate verification bound to the original HTTPS hostname.
        address = _local_destination(host, port, self._resolver)[0]
        path = "/health" if payload is None else "/complete"
        url = f"{scheme}://{_format_host(address)}:{port}{path}"
        headers = {"Host": f"{_format_host(host)}:{port}"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=httpx.Timeout(self._timeout, connect=min(3.0, self._timeout)),
                trust_env=False,
                follow_redirects=False,
            ) as client:
                response = await client.request(
                    "GET" if payload is None else "POST",
                    url,
                    json=payload,
                    headers=headers,
                    extensions={"sni_hostname": host},
                )
        except httpx.TimeoutException:
            raise ModelUnavailable("Apple local model request timed out") from None
        except httpx.HTTPError:
            raise ModelUnavailable("the Apple companion is unreachable") from None
        if response.status_code in (401, 403):
            raise ModelUnavailable("the Apple companion rejected its token")
        # Companion failures expose stable codes only; never reflect its body.
        if response.status_code != 200:
            raise ModelUnavailable("the Apple companion could not complete the request")
        return _response_json(response)

    async def _run(self, payload: dict[str, Any] | None) -> bytes:
        assert self._binary is not None
        arguments = (self._binary, "--check") if payload is None else (self._binary,)
        stdin = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            process = await asyncio.create_subprocess_exec(
                *arguments,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError:
            raise ModelUnavailable("the Apple local model binary is unreachable") from None
        try:
            stdout, _ = await asyncio.wait_for(process.communicate(stdin), timeout=self._timeout)
        except (TimeoutError, asyncio.CancelledError) as exc:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise ModelUnavailable("Apple local model request timed out") from None
        if len(stdout) > MAX_RESPONSE_BYTES:
            raise ModelResponseError("Apple local model response is too large")
        if process.returncode != 0:
            raise ModelResponseError("Apple local model exited with an error")
        return stdout

    async def aclose(self) -> None:
        return None


def _default_apple_local_binary() -> Path:
    override = os.environ.get(APPLE_LOCAL_BIN_ENV)
    if override:
        return Path(override)
    found = shutil.which(APPLE_LOCAL_BIN_NAME)
    if found and Path(found).is_absolute():
        return Path(found)
    for configuration in ("release", "debug"):
        candidate = APPLE_LOCAL_BIN_ROOT / configuration / APPLE_LOCAL_BIN_NAME
        if candidate.is_file():
            return candidate
    return APPLE_LOCAL_BIN_ROOT / "release" / APPLE_LOCAL_BIN_NAME


def _apple_local_payload(stdout: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ModelResponseError("Apple local model returned an invalid response") from None
    if not isinstance(payload, dict):
        raise ModelResponseError("Apple local model returned an invalid response")
    return payload


def _apple_local_content(payload: dict[str, Any], *, json_object_mode: bool) -> str:
    if payload.get("version") != APPLE_PROTOCOL_VERSION:
        raise ModelResponseError("Apple local model bridge protocol is incompatible")
    error = payload.get("error")
    if isinstance(error, str) and error in APPLE_UNAVAILABLE_REASONS:
        raise ModelUnavailable("the Apple local model is unavailable")
    if error is not None:
        messages = {
            "context_size_exceeded": "Apple local model context is too small for this input",
            "invalid_json": "Apple local model returned an invalid JSON object",
            "refusal": "Apple local model declined the request",
        }
        detail = messages.get(error) if isinstance(error, str) else None
        raise ModelResponseError(detail or "Apple local model could not generate an answer")
    if payload.get("finish_reason") not in ("stop", "unknown", None):
        raise ModelResponseError("Apple local model returned a truncated answer")
    content = payload.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ModelResponseError("Apple local model returned an empty answer")
    if json_object_mode:
        try:
            document = json.loads(content, parse_constant=_reject_apple_json_constant)
        except ValueError:
            raise ModelResponseError("Apple local model returned an invalid JSON object") from None
        if not isinstance(document, dict):
            raise ModelResponseError("Apple local model returned an invalid JSON object")
    return content


def _reject_apple_json_constant(value: str) -> Any:
    raise ValueError("non-finite JSON constant")


class BackgroundConsentTarget(BaseModel):
    """The non-secret settings snapshot shown beside the consent checkbox."""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["own_key"]
    model: str
    updated_at: datetime | None


class LlmSettingsPatch(BaseModel):
    """Only writable model settings; an omitted field keeps its stored value."""

    model_config = ConfigDict(extra="forbid")

    provider: ProviderName | None = None
    model: str | None = None
    local_base_url: str | None = None
    custom_base_url: str | None = None
    cloudflare_account_id: str | None = None
    num_ctx: int | None = Field(default=None, ge=MIN_NUM_CTX, le=MAX_NUM_CTX)
    reasoning: ReasoningEffort | None = None
    api_key: str | None = None
    background_consent: StrictBool | None = None
    background_consent_for: BackgroundConsentTarget | None = None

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
    cloudflare_account_id: str | None = None
    num_ctx: int = Field(default=4096, ge=MIN_NUM_CTX, le=MAX_NUM_CTX)
    reasoning: ReasoningEffort = "off"
    api_key: str | None = Field(default=None, repr=False)
    api_key_scope: str | None = Field(default=None, repr=False)
    api_keys: dict[str, str] = Field(default_factory=dict, repr=False)
    verified_fingerprint: str | None = Field(default=None, repr=False)
    # The user's yes to unattended sending to the selected remote model.
    background_consent: bool = False
    updated_at: datetime | None = None

    @field_validator("api_key")
    @classmethod
    def _hide_key(cls, value: str | None) -> str | None:
        return value or None

    @property
    def effective_model(self) -> str | None:
        """Older OpenRouter settings may omit the model used by OwnKeyClient."""
        if self.provider == "own_key" and not self.model:
            return DEFAULT_OWN_KEY_MODEL
        return self.model


class LlmSettingsView(BaseModel):
    """The public DTO. It has no field that could carry the secret."""

    model_config = ConfigDict(extra="forbid")

    provider: ProviderName
    model: str | None
    local_base_url: str | None
    custom_base_url: str | None = None
    cloudflare_account_id: str | None = None
    num_ctx: int
    reasoning: ReasoningEffort
    api_key_configured: bool
    background_consent: bool = False
    updated_at: datetime | None

    @classmethod
    def from_stored(cls, stored: LlmStoredSettings) -> LlmSettingsView:
        return cls(
            provider=stored.provider,
            model=stored.effective_model,
            local_base_url=stored.local_base_url,
            custom_base_url=stored.custom_base_url,
            cloudflare_account_id=stored.cloudflare_account_id,
            num_ctx=stored.num_ctx,
            reasoning=stored.reasoning,
            api_key_configured=configured_api_key(stored) is not None,
            background_consent=stored.background_consent,
            updated_at=stored.updated_at,
        )


class RemoteCvConsentTarget(BaseModel):
    """Public destination and revision of the settings used to build a CV client."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: ProviderName
    model: str
    updated_at: AwareDatetime
    custom_base_url: str | None = None
    cloudflare_account_id: str | None = None

    @classmethod
    def from_settings(
        cls, settings: LlmStoredSettings | LlmSettingsView
    ) -> RemoteCvConsentTarget | None:
        if settings.provider not in REMOTE_PROVIDER_NAMES or settings.updated_at is None:
            return None
        model = (
            settings.effective_model if isinstance(settings, LlmStoredSettings) else settings.model
        )
        if not model or settings.updated_at.utcoffset() is None:
            return None
        return cls(
            provider=settings.provider,
            model=model,
            updated_at=settings.updated_at,
            custom_base_url=(
                settings.custom_base_url if settings.provider in CUSTOM_PROVIDER_NAMES else None
            ),
            cloudflare_account_id=(
                settings.cloudflare_account_id
                if settings.provider == "cloudflare_workers_ai"
                else None
            ),
        )


def credential_scope(settings: LlmStoredSettings) -> str | None:
    if settings.provider == "own_key":
        return "own_key"
    if settings.provider == "huggingface":
        return "huggingface"
    if settings.provider == "cloudflare_workers_ai":
        return _cloudflare_endpoint(settings.cloudflare_account_id)
    if settings.provider in CUSTOM_PROVIDER_NAMES and settings.custom_base_url:
        return f"{settings.provider}:{validate_custom_base_url(settings.custom_base_url)}"
    return None


def configured_api_key(settings: LlmStoredSettings) -> str | None:
    """Resolve only a matching credential; a legacy standalone key belongs to OpenRouter."""

    scope = credential_scope(settings)
    if scope is None:
        return None
    bound = settings.api_keys.get(scope)
    if bound:
        return bound
    if settings.api_key_scope == scope or (scope == "own_key" and settings.api_key_scope is None):
        return settings.api_key
    return None


def model_configuration_fingerprint(settings: LlmStoredSettings) -> str:
    """Hash the exact selected route and bound secret; never persist the raw secret in scores."""

    configuration = [
        "hireex-model-configuration-v1",
        settings.provider,
        settings.model,
        settings.local_base_url,
        settings.custom_base_url,
        settings.cloudflare_account_id,
        settings.num_ctx,
        settings.reasoning,
        credential_scope(settings),
        configured_api_key(settings),
    ]
    if settings.provider == "anthropic_compatible" and settings.custom_base_url:
        version = _anthropic_api_version(settings.custom_base_url)
        if version != "2023-06-01":
            configuration.extend(["anthropic-messages-api", version])
    return hashlib.sha256(json.dumps(configuration).encode()).hexdigest()


def model_configuration_verified(settings: LlmStoredSettings) -> bool:
    return settings.verified_fingerprint == model_configuration_fingerprint(settings)


def supports_json_mode(provider: ProviderName, model: str | None = None) -> bool:
    """Declared request capability; a model test remains necessary for custom servers."""

    if provider in {"none", "anthropic_compatible"}:
        return False
    if provider == "cloudflare_workers_ai":
        return model in CLOUDFLARE_JSON_MODELS
    return True


def build_configured_client(
    settings: LlmStoredSettings,
    *,
    local_single_user: bool,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Resolver | None = None,
) -> ModelClient:
    """One selected configuration shared by scoring, CV import and the explicit test."""

    provider = settings.provider
    if provider == "none":
        raise ModelConfigurationError("no model provider is configured")
    if provider in {"local", "apple_local"} and not local_single_user:
        raise ModelConfigurationError("a remote deployment cannot use a local model")
    if provider == "apple_local":
        return AppleLocalModelClient(transport=transport, resolver=resolver)
    if provider == "local":
        if not settings.local_base_url or not settings.model:
            raise ModelConfigurationError("a local base URL and model name are required")
        return LocalModelClient(settings.local_base_url, transport=transport, resolver=resolver)
    key = configured_api_key(settings)
    if not key:
        raise ModelConfigurationError("an API key for the selected provider is required")
    if provider == "own_key":
        return OwnKeyClient(key, model=settings.model, transport=transport)
    if not settings.model:
        raise ModelConfigurationError("a model name is required")
    if provider == "huggingface":
        _validate_huggingface_model(settings.model)
        return HuggingFaceClient(key, model=settings.model, transport=transport, resolver=resolver)
    if provider == "cloudflare_workers_ai":
        _validate_cloudflare_model(settings.model)
        return CloudflareWorkersAiClient(
            key,
            settings.cloudflare_account_id or "",
            model=settings.model,
            transport=transport,
            resolver=resolver,
        )
    if not settings.custom_base_url:
        raise ModelConfigurationError("a custom base URL is required")
    client_type = (
        AnthropicCompatibleClient if provider == "anthropic_compatible" else OpenAiCompatibleClient
    )
    return client_type(
        key,
        settings.custom_base_url,
        model=settings.model,
        transport=transport,
        resolver=resolver,
        allow_private=local_single_user,
    )


def _validate_user_id(user_id: object) -> UUID:
    if not isinstance(user_id, UUID):
        raise UnsafeLlmPath("user id must be a UUID")
    return user_id


class LlmSettingsStore:
    """Atomic ``0600`` settings, with per-user serialization across workers."""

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
        return LlmSettingsView.from_stored(self.read(user_id))

    def write(self, user_id: UUID, patch: LlmSettingsPatch) -> LlmStoredSettings:
        identifier = _validate_user_id(user_id)
        with self._mutation_lock(identifier):
            return self._write_locked(identifier, patch)

    def _write_locked(self, identifier: UUID, patch: LlmSettingsPatch) -> LlmStoredSettings:
        current = self.read(identifier)
        changes = patch.model_dump(exclude_unset=True)

        # Confirm the displayed snapshot under the same lock that protects the
        # write. A grant cannot also select a new model or change its endpoint.
        if patch.background_consent is True:
            target = patch.background_consent_for
            if (
                target is None
                or changes.keys() - {"background_consent", "background_consent_for"}
                or current.provider != target.provider
                or current.model != target.model
                or not target.model.endswith(":free")
                or current.updated_at != target.updated_at
            ):
                raise BackgroundConsentConflict(
                    "Reload model settings and confirm the current model for background scoring."
                )

        document: dict[str, Any] = current.model_dump(mode="python")
        keys = dict(current.api_keys)
        if current.api_key:
            # Files written before endpoint bindings existed only had an
            # admitted OpenRouter key. Never migrate that key to another host.
            previous_scope = current.api_key_scope
            if previous_scope is None and current.provider in {"own_key", "local", "apple_local"}:
                previous_scope = "own_key"
            if previous_scope is not None:
                keys.setdefault(previous_scope, current.api_key)
        if "provider" in changes and changes["provider"] is not None:
            document["provider"] = changes["provider"]
            if changes["provider"] != current.provider and "model" not in changes:
                document["model"] = None
            if changes["provider"] != current.provider and "reasoning" not in changes:
                document["reasoning"] = "off"
        if "model" in changes:
            document["model"] = changes["model"]
        if "local_base_url" in changes:
            document["local_base_url"] = changes["local_base_url"]
        if "custom_base_url" in changes:
            document["custom_base_url"] = changes["custom_base_url"]
        if "cloudflare_account_id" in changes:
            document["cloudflare_account_id"] = changes["cloudflare_account_id"]
        if "num_ctx" in changes and changes["num_ctx"] is not None:
            document["num_ctx"] = changes["num_ctx"]
        if "reasoning" in changes and changes["reasoning"] is not None:
            document["reasoning"] = changes["reasoning"]
        provider = document["provider"]
        if provider not in CUSTOM_PROVIDER_NAMES:
            document["custom_base_url"] = None
        if provider != "cloudflare_workers_ai":
            document["cloudflare_account_id"] = None
        if provider == "none":
            document["model"] = None
            document["local_base_url"] = None
            document["api_key"] = None
            document["api_key_scope"] = None
        elif provider == "local":
            if not document["local_base_url"]:
                raise ModelConfigurationError("a local base URL is required")
            if not document["model"]:
                raise ModelConfigurationError("a local model name is required")
        elif provider == "own_key":
            document["local_base_url"] = None
            if not document["model"]:
                document["model"] = DEFAULT_OWN_KEY_MODEL
        elif provider == "apple_local":
            document["local_base_url"] = None
            document["model"] = DEFAULT_APPLE_LOCAL_MODEL
        elif provider in COMPATIBLE_PROVIDER_NAMES:
            document["local_base_url"] = None
            if not document["model"]:
                raise ModelConfigurationError("a model name is required")
            if document["reasoning"] != "off":
                raise ModelConfigurationError("this provider does not support reasoning controls")
            if provider in CUSTOM_PROVIDER_NAMES:
                document["custom_base_url"] = validate_custom_base_url(document["custom_base_url"])
                if urlsplit(document["custom_base_url"]).hostname == "router.huggingface.co":
                    if (
                        provider != "openai_compatible"
                        or document["custom_base_url"] != "https://router.huggingface.co/v1"
                    ):
                        raise ModelConfigurationError(
                            "Hugging Face requires its fixed chat endpoint"
                        )
                    _validate_huggingface_model(document["model"])
            elif provider == "huggingface":
                _validate_huggingface_model(document["model"])
            elif provider == "cloudflare_workers_ai":
                _cloudflare_endpoint(document["cloudflare_account_id"])
                _validate_cloudflare_model(document["model"])

        if provider in REMOTE_PROVIDER_NAMES:
            scope = credential_scope(LlmStoredSettings.model_validate(document))
            assert scope is not None
            if "api_key" in changes:
                if changes["api_key"]:
                    keys[scope] = _require_api_key(changes["api_key"])
                else:
                    keys.pop(scope, None)
            document["api_key"] = keys.get(scope)
            document["api_key_scope"] = scope
            if not document["api_key"] and "api_key" not in changes:
                raise ModelConfigurationError("an API key for the selected provider is required")
        document["api_keys"] = keys

        # A yes covers one destination. Another one needs a new yes, even if
        # the user later switches back.
        if any(
            document[field] != getattr(current, field)
            for field in (
                "provider",
                "model",
                "local_base_url",
                "custom_base_url",
                "cloudflare_account_id",
            )
        ):
            document["background_consent"] = False
        if changes.get("background_consent") is not None:
            document["background_consent"] = changes["background_consent"]

        document["updated_at"] = datetime.now(UTC)
        updated = LlmStoredSettings.model_validate(document)
        self._atomic_write(identifier, updated.model_dump(mode="json"))
        return updated

    def mark_verified(self, user_id: UUID, tested: LlmStoredSettings) -> None:
        """Record only the explicit test's unchanged configuration, never a saved-key claim."""

        identifier = _validate_user_id(user_id)
        with self._mutation_lock(identifier):
            current = self.read(identifier)
            fingerprint = model_configuration_fingerprint(tested)
            if fingerprint != model_configuration_fingerprint(current):
                return
            self._atomic_write(
                identifier,
                current.model_copy(update={"verified_fingerprint": fingerprint}).model_dump(
                    mode="json"
                ),
            )

    @contextlib.contextmanager
    def _mutation_lock(self, user_id: UUID) -> Iterator[None]:
        """Keep read/check/replace in one critical section, including other processes.

        The separate lock inode stays in place when llm.json is atomically
        replaced. Never unlink it: waiters must continue to share that inode.
        No network/model operation takes place while this lock is held.
        """

        directory = self._directory(user_id, create=True)
        flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            descriptor = os.open(directory / ".llm.lock", flags, 0o600)
        except OSError as error:
            if error.errno in {errno.ELOOP, errno.EISDIR, errno.ENOTDIR}:
                raise UnsafeLlmPath("model settings lock must be a regular file") from None
            raise ModelConfigurationError("model settings lock is unavailable") from None
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise UnsafeLlmPath("model settings lock must be a regular file")
            os.fchmod(descriptor, 0o600)
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)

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
    "DEFAULT_APPLE_LOCAL_MODEL",
    "DEFAULT_OWN_KEY_MODEL",
    "MAX_NUM_CTX",
    "MAX_TIMEOUT_SECONDS",
    "MIN_NUM_CTX",
    "OPENROUTER_ENDPOINT",
    "OWN_KEY_MODEL_ALIAS",
    "AppleLocalModelClient",
    "AnthropicCompatibleClient",
    "BackgroundConsentConflict",
    "BackgroundConsentTarget",
    "CloudflareWorkersAiClient",
    "HuggingFaceClient",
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
    "OwnKeyClient",
    "OpenAiCompatibleClient",
    "ProviderName",
    "ReasoningEffort",
    "UnsafeLlmPath",
    "Usage",
    "build_configured_client",
    "configured_api_key",
    "model_configuration_fingerprint",
    "model_configuration_verified",
    "supports_json_mode",
    "validate_custom_base_url",
    "validate_local_base_url",
]
