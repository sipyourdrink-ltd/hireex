"""The user's local Ollama server, as seen from the setup server on the same machine.

Only a loopback address is accepted, after the same checks the API applies
to any model-server address (:func:`core.llm.local.ensure_safe_target`:
``http``/``https`` only, no credentials, query or fragment, link-local and
metadata addresses refused). Requests never use proxy settings from the
environment and never follow redirects.

Hireex sets the context window on every local call itself
(:func:`core.llm.local.local_num_ctx`), so a pulled model is used as is.
Optionally, :meth:`OllamaClient.create_variant` registers ``hireex-<model>``:
the same weights with ``num_ctx`` stored as a model parameter, for other
tools that reach the model through Ollama's OpenAI-compatible endpoint,
which cannot set the window per request. The variant shares the model's
files, so it takes no extra disk.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import ipaddress
import json
import os
import re
import socket
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

from core.llm.local import DEFAULT_LOCAL_NUM_CTX, LocalModelError, ensure_safe_target

DEFAULT_OLLAMA_URL: Final = "http://127.0.0.1:11434"
#: Where the setup server reaches Ollama (on the host, not in the container).
OLLAMA_URL_ENV: Final = "HIREEX_MCP_OLLAMA_URL"
#: Context window of the optional ``hireex-<model>`` variant (the same
#: default Hireex sends per call).
HIREEX_NUM_CTX: Final = DEFAULT_LOCAL_NUM_CTX
VARIANT_PREFIX: Final = "hireex-"

_MODEL_NAME = re.compile(
    r"^(?:[a-z0-9][a-z0-9._-]{0,62}/)?[a-z0-9][a-z0-9._-]{0,62}(?::[A-Za-z0-9][A-Za-z0-9._-]{0,62})?$"
)

ProgressCallback = Callable[[int, int | None, str], Awaitable[None]]


class NotLocalError(LocalModelError):
    """The Ollama address is not on this machine (loopback)."""


class OllamaError(LocalModelError):
    """Ollama answered with an error or could not be reached."""


def valid_model_name(name: str) -> bool:
    """Whether ``name`` looks like an Ollama model reference (``family:tag``)."""
    return bool(_MODEL_NAME.match(name or ""))


def variant_name(model: str) -> str:
    """``hireex-<model>`` (unchanged when it already is a variant)."""
    if model.startswith(VARIANT_PREFIX):
        return model
    return VARIANT_PREFIX + (model if ":" in model else f"{model}:latest")


def base_model(name: str) -> str:
    """The model a ``hireex-`` variant was made from."""
    return name[len(VARIANT_PREFIX) :] if name.startswith(VARIANT_PREFIX) else name


def _is_loopback(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


async def local_ollama_url(raw: str | None = None) -> str:
    """Validate the Ollama address and require it to be loopback.

    Raises:
        LocalModelError: invalid address (existing model-server rules).
        BlockedAddressError: link-local or metadata address.
        NotLocalError: an address that is not on this machine.
    """
    candidate = (raw or os.environ.get(OLLAMA_URL_ENV) or DEFAULT_OLLAMA_URL).strip()
    url = await ensure_safe_target(candidate)
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM
        )
    except OSError as exc:
        raise LocalModelError(f"Cannot resolve {host}.") from exc
    if not infos or not all(_is_loopback(str(info[4][0])) for info in infos):
        raise NotLocalError(
            "Only an Ollama server on this computer (localhost / 127.0.0.1) can be used here."
        )
    return url


class OllamaClient:
    """Minimal client for the local Ollama API (``/api/*``)."""

    def __init__(
        self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._transport = transport

    def _client(self, timeout: float | None = 30.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            transport=self._transport,
            timeout=httpx.Timeout(timeout, connect=3.0),
            follow_redirects=False,
            trust_env=False,
        )

    async def installed(self) -> dict[str, int]:
        """Installed model names and their sizes in bytes."""
        try:
            async with self._client() as client:
                resp = await client.get("/api/tags")
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise OllamaError(f"Ollama is not reachable at {self.base_url}.") from exc
        models = resp.json().get("models") or []
        return {
            str(m.get("name") or m.get("model")): int(m.get("size") or 0)
            for m in models
        }

    async def pull(self, model: str, progress: ProgressCallback | None = None) -> None:
        """Download ``model`` from the Ollama registry, streaming progress."""
        try:
            async with (
                self._client(timeout=None) as client,
                client.stream(
                    "POST", "/api/pull", json={"model": model, "stream": True}
                ) as resp,
            ):
                if resp.status_code != 200:
                    body = (await resp.aread()).decode("utf-8", "replace")[:200]
                    raise OllamaError(
                        f"Ollama refused the download ({resp.status_code}): {body}"
                    )
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    event: dict[str, Any] = json.loads(line)
                    if event.get("error"):
                        raise OllamaError(f"Download failed: {event['error']}")
                    if progress is not None:
                        total = event.get("total")
                        await progress(
                            int(event.get("completed") or 0),
                            int(total) if total else None,
                            str(event.get("status") or ""),
                        )
        except httpx.HTTPError as exc:
            raise OllamaError(f"Ollama is not reachable at {self.base_url}.") from exc

    async def create_variant(self, model: str, num_ctx: int = HIREEX_NUM_CTX) -> str:
        """Register ``hireex-<model>`` with a ``num_ctx`` parameter; return its name."""
        name = variant_name(model)
        payload = {
            "model": name,
            "from": base_model(model),
            "parameters": {"num_ctx": num_ctx},
            "stream": False,
        }
        try:
            async with self._client(timeout=120.0) as client:
                resp = await client.post("/api/create", json=payload)
        except httpx.HTTPError as exc:
            raise OllamaError(f"Ollama is not reachable at {self.base_url}.") from exc
        if resp.status_code != 200:
            raise OllamaError(f"Ollama could not register {name}: {resp.text[:200]}")
        return name


__all__ = [
    "DEFAULT_OLLAMA_URL",
    "HIREEX_NUM_CTX",
    "NotLocalError",
    "OllamaClient",
    "OllamaError",
    "base_model",
    "local_ollama_url",
    "valid_model_name",
    "variant_name",
]
