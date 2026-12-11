"""Local models: Ollama through its OpenAI-compatible ``/v1`` API.

A user picks one LLM mode in settings (stored in ``user_settings.backend``):

* ``local``   — every LLM call goes to the user's own Ollama server
  (``llm_local_base_url`` + ``llm_local_model``). No key is needed and no
  other provider is ever called.
* ``own_key`` — the user's own OpenRouter key (bring-your-own-key).
* ``none``    — AI features are off.

The Ollama address defaults to ``http://localhost:11434``. The image and
``compose.lite.yml`` set ``HIREEX_LOCAL_LLM_BASE_URL`` to
``http://host.docker.internal:11434`` so a container reaches Ollama on the
host; there is no hard-coded container check.

The probe helpers below fetch a user-supplied URL. They accept only
``http``/``https`` URLs without credentials, never follow redirects and
time out after a few seconds. On a self-hosted or lite install they are
expected to reach the user's own machine.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from dataclasses import dataclass
from typing import Any, Final, Literal
from urllib.parse import urlsplit

import httpx
from core.llm.impersonation import refuse_llm_during_impersonation

#: Never a model server: IPv4/IPv6 link-local (cloud metadata lives at
#: 169.254.169.254) and the AWS IPv6 metadata address.
BLOCKED_NETWORKS: Final = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fd00:ec2::254/128"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("192.0.0.192/32"),
)
_BLOCKED_MESSAGE: Final = (
    "The address points to a link-local or cloud-metadata address, "
    "which is never a model server."
)

LLMMode = Literal["local", "own_key", "none"]

MODE_LOCAL: Final = "local"
MODE_OWN_KEY: Final = "own_key"
MODE_NONE: Final = "none"

# Values stored in ``user_settings.backend`` for each mode.
BACKEND_FOR_MODE: Final[dict[str, str]] = {
    MODE_LOCAL: "ollama",
    MODE_OWN_KEY: "openrouter",
    MODE_NONE: "none",
}

DEFAULT_LOCAL_BASE_URL: Final = "http://localhost:11434"
LOCAL_BASE_URL_ENV: Final = "HIREEX_LOCAL_LLM_BASE_URL"
LOCAL_NUM_CTX_ENV: Final = "HIREEX_LOCAL_LLM_NUM_CTX"
DEFAULT_LOCAL_NUM_CTX: Final = 8192
NUM_CTX_MIN: Final = 2048
NUM_CTX_MAX: Final = 131072

# Short budget: a local server answers fast or is not running.
PROBE_TIMEOUT: Final = httpx.Timeout(5.0, connect=2.0)
# A test generation may need to load the model first.
TEST_TIMEOUT: Final = httpx.Timeout(60.0, connect=2.0)


class LocalModelError(Exception):
    """The local model server could not be used (bad URL, unreachable, error)."""


class BlockedAddressError(LocalModelError):
    """The address is link-local or cloud metadata (see :data:`BLOCKED_NETWORKS`)."""


def default_local_base_url() -> str:
    """Return the Ollama address used when the user has not set one."""
    return (os.environ.get(LOCAL_BASE_URL_ENV) or "").strip() or DEFAULT_LOCAL_BASE_URL


def _model_url(raw: str | None) -> httpx.URL:
    value = (raw or "").strip()
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        raise LocalModelError("The address must not contain whitespace or control characters.")
    try:
        parts = urlsplit(value)
        port = parts.port
        if port is not None and not 1 <= port <= 65535:
            raise ValueError("invalid port")
        url = httpx.URL(value)
    except (ValueError, httpx.InvalidURL) as exc:
        raise LocalModelError("The address is malformed.") from exc
    if url.scheme not in {"http", "https"}:
        raise LocalModelError("The address must start with http:// or https://.")
    if not url.host:
        raise LocalModelError("The address has no host name.")
    if parts.username is not None or parts.password is not None:
        raise LocalModelError("The address must not contain a user name or password.")
    if parts.query or parts.fragment:
        raise LocalModelError("The address must not contain a query or fragment.")
    return url


def normalize_base_url(raw: str | None) -> str:
    """Validate an Ollama address and return it without a trailing ``/v1``."""
    url = _model_url(raw)
    path = url.raw_path.rstrip(b"/")
    if path.endswith(b"/v1"):
        path = path[:-len(b"/v1")]
    return str(url.copy_with(raw_path=path))


def local_num_ctx() -> int:
    """Context window (tokens) sent with every local model call.

    ``HIREEX_LOCAL_LLM_NUM_CTX`` (default 8192), kept within 2048-131072.
    Ollama's own default (2048 or 4096 tokens, by version) is shorter than a
    scoring prompt; its OpenAI-compatible endpoint cannot change it per
    request, so local calls use the native ``/api/chat`` with
    ``options.num_ctx``.
    """
    raw = (os.environ.get(LOCAL_NUM_CTX_ENV) or "").strip()
    try:
        value = int(raw) if raw else DEFAULT_LOCAL_NUM_CTX
    except ValueError:
        value = DEFAULT_LOCAL_NUM_CTX
    return max(NUM_CTX_MIN, min(NUM_CTX_MAX, value))


def ollama_chat_url(base_url: str) -> str:
    """Ollama's native chat endpoint for ``base_url``."""
    return normalize_base_url(base_url) + "/api/chat"


def ollama_chat_body(
    model: str,
    messages: list[dict[str, Any]],
    *,
    json_mode: bool = False,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """Request body for ``/api/chat``: no streaming, ``num_ctx`` always set."""
    options: dict[str, Any] = {"num_ctx": local_num_ctx()}
    if temperature is not None:
        options["temperature"] = temperature
    if max_tokens is not None:
        options["num_predict"] = max_tokens
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": False,
        "options": options,
    }
    if json_mode:
        body["format"] = "json"
    return body


def openai_shape(body: Any) -> Any:
    """Turn an ``/api/chat`` answer into the chat-completions shape callers parse.

    ``message.content`` becomes ``choices[0].message.content``, the token
    counts become ``usage``, and an ``error`` string becomes an ``error``
    object.
    """
    if not isinstance(body, dict):
        return body
    if body.get("error") is not None:
        return {"error": {"message": str(body["error"])}}
    message = body.get("message")
    if not isinstance(message, dict):
        return {"model": body.get("model"), "choices": []}
    prompt_tokens = int(body.get("prompt_eval_count") or 0)
    completion_tokens = int(body.get("eval_count") or 0)
    return {
        "model": body.get("model"),
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": message.get("role") or "assistant",
                    "content": message.get("content") or "",
                },
                "finish_reason": body.get("done_reason"),
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def openai_base(raw: str | None) -> str:
    """Return the OpenAI-compatible API root (``<base>/v1``) for ``raw``."""
    return normalize_base_url(raw or default_local_base_url()) + "/v1"


def users_set_base_url() -> bool:
    """Whether a user may choose the Ollama address.

    Only in the single-user lite mode (the user is the operator of their
    own machine). In a multi-user install the operator sets it
    (``HIREEX_LOCAL_LLM_BASE_URL``) and users choose a model only.
    """
    from core.config import get_settings

    return bool(get_settings().auth.local_single_user)


def effective_base_url(user: dict[str, Any]) -> str:
    """Return the Ollama address model calls for ``user`` go to."""
    stored = (user.get("llm_local_base_url") or "").strip()
    if stored and users_set_base_url():
        return normalize_base_url(stored)
    return normalize_base_url(default_local_base_url())


def is_blocked_address(address: str) -> bool:
    """Whether ``address`` (an IP literal) is link-local or cloud metadata."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_unspecified or ip.is_multicast or any(ip in net for net in BLOCKED_NETWORKS)


def check_literal_host(base_url: str) -> str:
    """Normalise ``base_url`` and refuse a blocked IP-literal host.

    Raises:
        LocalModelError: invalid URL.
        BlockedAddressError: a link-local / metadata IP literal.
    """
    url = normalize_base_url(base_url)
    if is_blocked_address(urlsplit(url).hostname or ""):
        raise BlockedAddressError(_BLOCKED_MESSAGE)
    return url


@dataclass(frozen=True, slots=True)
class PinnedModelTarget:
    """Prevalidated connection addresses sharing one HTTP/TLS identity."""

    urls: tuple[httpx.URL, ...]
    host_header: str
    sni_hostname: str

    async def request(
        self,
        client: httpx.AsyncClient,
        method: Literal["GET", "POST"],
        *,
        timeout: httpx.Timeout,
        headers: dict[str, str] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Try alternate addresses only when no request has been sent."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout.read if timeout.read is not None else None
        for index, url in enumerate(self.urls):
            try:
                return await client.request(
                    method,
                    url,
                    headers={**(headers or {}), "Host": self.host_header},
                    extensions={"sni_hostname": self.sni_hostname},
                    json=payload,
                    timeout=timeout,
                    follow_redirects=False,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if index + 1 == len(self.urls) or (deadline and loop.time() >= deadline):
                    raise
        raise LocalModelError("No model address available.")


async def pin_model_target(url: str, *, public_only: bool = False) -> PinnedModelTarget:
    """Validate all DNS answers before any connection, without re-resolution."""
    parsed = _model_url(url)
    host = parsed.raw_host.decode("ascii")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if host.rstrip(".") in {"metadata.google.internal", "metadata.goog"}:
        raise BlockedAddressError(_BLOCKED_MESSAGE)
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        addresses = [str(literal)]
    else:
        try:
            infos = await asyncio.to_thread(
                socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM
            )
        except OSError as exc:
            raise LocalModelError(f"Cannot resolve {host}.") from exc
        addresses = [str(info[4][0]) for info in infos]
    if not addresses:
        raise LocalModelError(f"Cannot resolve {host}.")
    validated: list[str] = []
    for raw in addresses:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError as exc:
            raise LocalModelError("The model host resolved to an invalid address.") from exc
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if is_blocked_address(str(address)):
            raise BlockedAddressError(_BLOCKED_MESSAGE)
        if public_only and not address.is_global:
            raise BlockedAddressError("Remote model providers must use public addresses.")
        validated.append(str(address))
    if host.rstrip(".") in {"localhost", "localhost.localdomain"}:
        # Ollama often listens on IPv4 only, even when localhost is dual-stack.
        validated.sort(key=lambda address: ":" in address)
    return PinnedModelTarget(
        urls=tuple(parsed.copy_with(host=ip) for ip in dict.fromkeys(validated)),
        host_header=parsed.netloc.decode("ascii"),
        sni_hostname=host,
    )


async def ensure_safe_target(base_url: str) -> str:
    """Validate an address without changing the caller's stored endpoint."""
    url = check_literal_host(base_url)
    await pin_model_target(url)
    return url


def llm_mode(user: dict[str, Any]) -> LLMMode:
    """Return the user's LLM mode from their settings row.

    ``backend = "ollama"`` is ``local`` and ``"none"`` is ``none``. Any
    other value is the own-key mode when a key is stored, else ``none``.
    """
    backend = (user.get("backend") or "").strip().lower()
    if backend == BACKEND_FOR_MODE[MODE_LOCAL]:
        return MODE_LOCAL
    if backend == BACKEND_FOR_MODE[MODE_NONE]:
        return MODE_NONE
    if (user.get("openrouter_api_key") or "").strip():
        return MODE_OWN_KEY
    return MODE_NONE


def _client(timeout: httpx.Timeout) -> httpx.AsyncClient:
    # ``trust_env=False``: the user's own server is reached directly, never
    # through a proxy from the environment.
    return httpx.AsyncClient(timeout=timeout, follow_redirects=False, trust_env=False)


async def list_local_models(
    base_url: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[str]:
    """Return the model names the Ollama server at ``base_url`` offers.

    Raises:
        LocalModelError: invalid URL, unreachable server or bad answer.
    """
    url = normalize_base_url(base_url) + "/v1/models"
    target = await pin_model_target(url)
    owned = client is None
    http = client or _client(PROBE_TIMEOUT)
    try:
        resp = await target.request(http, "GET", timeout=PROBE_TIMEOUT)
    except httpx.TimeoutException as exc:
        raise LocalModelError(f"No answer from {url} within 5 seconds.") from exc
    except httpx.HTTPError as exc:
        raise LocalModelError(
            f"Cannot reach {url}. Is Ollama running and listening on that address?",
        ) from exc
    finally:
        if owned:
            await http.aclose()
    if resp.status_code != 200:
        raise LocalModelError(f"{url} answered HTTP {resp.status_code}.")
    try:
        data = resp.json().get("data") or []
    except (ValueError, AttributeError) as exc:
        raise LocalModelError(f"{url} did not return a model list.") from exc
    names = [
        str(item.get("id"))
        for item in data
        if isinstance(item, dict) and item.get("id")
    ]
    return sorted(set(names))


async def check_local_model(
    base_url: str,
    model: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[bool, str]:
    """Send a one-line prompt to ``model`` and report whether it answered.

    Returns:
        ``(ok, message)``; never raises for server-side failures.

    Raises:
        LLMBlockedDuringImpersonationError: an admin is impersonating the
            user in the current request (the test runs a model for them).
    """
    refuse_llm_during_impersonation()
    try:
        url = ollama_chat_url(base_url)
        target = await pin_model_target(url)
    except LocalModelError as exc:
        return False, str(exc)
    if not (model or "").strip():
        return False, "Choose a model first."
    payload = ollama_chat_body(
        model.strip(),
        [{"role": "user", "content": "Reply with the single word OK."}],
        max_tokens=8,
    )
    owned = client is None
    http = client or _client(TEST_TIMEOUT)
    try:
        resp = await target.request(http, "POST", timeout=TEST_TIMEOUT, payload=payload)
    except httpx.TimeoutException:
        return False, f"{model} did not answer within 60 seconds."
    except httpx.HTTPError:
        return (
            False,
            f"Cannot reach {url}. Is Ollama running and listening on that address?",
        )
    finally:
        if owned:
            await http.aclose()
    if resp.status_code != 200:
        return False, f"{model} failed: HTTP {resp.status_code}."
    try:
        choices = openai_shape(resp.json()).get("choices") or []
    except (ValueError, AttributeError):
        choices = []
    if not choices:
        return False, f"{model} returned no answer."
    return True, f"{model} answered."


__all__ = [
    "BACKEND_FOR_MODE",
    "BLOCKED_NETWORKS",
    "DEFAULT_LOCAL_BASE_URL",
    "DEFAULT_LOCAL_NUM_CTX",
    "LOCAL_BASE_URL_ENV",
    "LOCAL_NUM_CTX_ENV",
    "MODE_LOCAL",
    "MODE_NONE",
    "MODE_OWN_KEY",
    "BlockedAddressError",
    "LLMMode",
    "LocalModelError",
    "check_literal_host",
    "check_local_model",
    "default_local_base_url",
    "effective_base_url",
    "ensure_safe_target",
    "is_blocked_address",
    "list_local_models",
    "llm_mode",
    "local_num_ctx",
    "normalize_base_url",
    "ollama_chat_body",
    "ollama_chat_url",
    "openai_base",
    "openai_shape",
    "pin_model_target",
    "users_set_base_url",
]
