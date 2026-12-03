"""User-chosen model client for posting-text structuring.

Invariant (Spec items 3 & 7):
- Runs ONLY on a model explicitly chosen by the user (their own API key or
  their local model). Never uses any operator key, default key, or default paid
  endpoint.
- Sends ONLY the posting's own text. Nothing about the user (CV, profile,
  email, notes) ever enters the request.
- Validates user-supplied ``base_url`` values against SSRF (scheme, credentials,
  cloud metadata, and private-range policy) and never follows HTTP redirects.
- A local model is reached under the rules of :mod:`core.llm.local`: the
  operator's address in a multi-user install (the user's only in single-user
  mode), checked by ``ensure_safe_target`` right before the call; local mode
  never falls back to a hosted provider.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
import ipaddress
import json
import os
import socket
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from core.llm.local import (
    LocalModelError,
    default_local_base_url,
    effective_base_url,
    ensure_safe_target,
    ollama_chat_body,
    ollama_chat_url,
    openai_shape,
    users_set_base_url,
)
from core.settings_store import load_user_settings

SYSTEM_PROMPT = (
    "Extract structured fields from the job posting text below. "
    "Return a JSON object with two keys: 'fields' and 'evidence'. "
    "Allowed field names: role_title, company_title, role_location, work_type "
    "(one of remote, hybrid, onsite, unknown), salary_min (number), "
    "salary_max (number), salary_currency (3-letter ISO code), "
    "keywords_extracted (list of short skill strings). "
    "Never invent values. Leave unsupported fields as null. "
    "For every non-null field, put a short verbatim excerpt copied directly "
    "from the posting text under evidence.<field_name>."
)

_BLOCKED_METADATA_HOSTS: frozenset[str] = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "169.254.169.254",
        "100.100.100.200",
    }
)


class InvalidModelBaseUrlError(ValueError):
    """Raised when a user-configured model base URL fails safety validation."""


def _check_resolved_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    permit_private: bool,
) -> None:
    """Validate one resolved or literal IP address against the SSRF policy."""
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        candidates.append(ip.ipv4_mapped)

    for candidate in candidates:
        if (
            str(candidate) in _BLOCKED_METADATA_HOSTS
            or candidate.is_link_local
            or candidate.is_unspecified
            or candidate.is_multicast
        ):
            raise InvalidModelBaseUrlError(
                f"IP address '{candidate}' is blocked by SSRF policy."
            )
        if not permit_private and (
            candidate.is_private or candidate.is_loopback or candidate.is_reserved
        ):
            raise InvalidModelBaseUrlError(
                f"Private/loopback IP '{candidate}' is not allowed for remote model providers."
            )


def validate_model_base_url(
    raw_url: str,
    *,
    allow_private_local: bool = False,
) -> str:
    """Validate and normalize a user-configured model endpoint base URL.

    Security policy:
    - Requires ``http://`` or ``https://`` and a non-empty hostname.
    - Rejects embedded credentials (``user:pass@host``).
    - Normalizes trailing DNS dots (``localhost.`` -> ``localhost``).
    - Always rejects cloud metadata and link-local addresses (``169.254.0.0/16``,
      ``fe80::/10``, ``0.0.0.0``, ``metadata.google.internal``).
    - For own-key remote providers (``allow_private_local=False``), or in
      multi-user deployments with ``HIREEX_MULTI_USER_BLOCK_LOCAL_MODELS=1``,
      rejects single-label internal hostnames (e.g. ``db``, ``redis``),
      loopback, RFC1918 / private IP ranges, and any DNS name that resolves to
      a blocked IP address.
    """
    cleaned = (raw_url or "").strip().rstrip("/")
    if not cleaned:
        raise InvalidModelBaseUrlError("Model base URL is empty.")

    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"}:
        raise InvalidModelBaseUrlError("Model base URL must use http:// or https://.")
    if parsed.username is not None or parsed.password is not None:
        raise InvalidModelBaseUrlError(
            "Model base URL must not contain embedded credentials."
        )
    raw_host = (parsed.hostname or "").strip().lower()
    host = raw_host.rstrip(".")
    if not host:
        raise InvalidModelBaseUrlError("Model base URL is missing a hostname.")
    if host in _BLOCKED_METADATA_HOSTS:
        raise InvalidModelBaseUrlError(
            f"Model base URL host '{host}' is blocked by SSRF policy."
        )

    multi_user_blocks_private = os.environ.get(
        "HIREEX_MULTI_USER_BLOCK_LOCAL_MODELS", ""
    ).strip().lower() in {"1", "true", "yes", "on"}
    permit_private = allow_private_local and not multi_user_blocks_private

    if host in {"localhost", "localhost.localdomain"} and not permit_private:
        raise InvalidModelBaseUrlError(
            "Private/loopback host is not allowed for remote model providers."
        )

    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip = None

    if ip is not None:
        _check_resolved_ip(ip, permit_private=permit_private)
        return cleaned

    if not permit_private and "." not in host:
        raise InvalidModelBaseUrlError(
            f"Single-label internal host '{host}' is not allowed for remote model providers."
        )

    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise InvalidModelBaseUrlError(
            f"Model base URL host '{host}' could not be resolved."
        ) from exc

    if not addr_infos:
        raise InvalidModelBaseUrlError(
            f"Model base URL host '{host}' resolved to no addresses."
        )

    for info in addr_infos:
        sockaddr = info[4]
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        resolved_ip = ipaddress.ip_address(raw_ip)
        _check_resolved_ip(resolved_ip, permit_private=permit_private)

    return cleaned


@dataclass(frozen=True, slots=True)
class UserModelSelection:
    """Resolved model choice belonging exclusively to one user."""

    mode: Literal["none", "local", "own_key"] = "none"
    base_url: str = ""
    model: str = ""
    api_key: str | None = None

    @property
    def is_configured(self) -> bool:
        """True only when the user has configured either a local model or own key."""
        if self.mode == "local":
            return bool(self.base_url.strip() and self.model.strip())
        if self.mode == "own_key":
            return bool(
                self.base_url.strip()
                and self.model.strip()
                and self.api_key
                and self.api_key.strip()
            )
        return False


@dataclass(frozen=True, slots=True)
class ModelCallRequest:
    """Strictly scoped model request containing ONLY the posting text."""

    model: str
    system_prompt: str
    posting_text: str


@dataclass(frozen=True, slots=True)
class ModelCallResponse:
    """Parsed JSON payload and token usage reported by the chosen model."""

    fields: dict[str, Any] = field(default_factory=dict)
    evidence: dict[str, str] = field(default_factory=dict)
    tokens_used: int = 0
    model_used: str = ""


PostingModelCaller = Callable[
    [UserModelSelection, ModelCallRequest],
    Awaitable[ModelCallResponse],
]


def _local_base_url(stored: object) -> str:
    """The Ollama address for a local call (core.llm.local rules).

    The user's stored address counts only in single-user mode; a multi-user
    install always uses the operator's address.
    """
    return effective_base_url({"llm_local_base_url": str(stored or "")})


def _local_selection(stored_url: object, model: object) -> UserModelSelection:
    local_model = str(model or "").strip()
    if not local_model:
        return UserModelSelection(mode="none")
    try:
        base_url = _local_base_url(stored_url)
    except LocalModelError:
        return UserModelSelection(mode="none")
    return UserModelSelection(mode="local", base_url=base_url, model=local_model, api_key=None)


def adapt_stored_llm_settings(
    settings: Mapping[str, Any] | None,
) -> UserModelSelection:
    """Translate stored ``user_settings`` into a :class:`UserModelSelection`.

    Supports the backend's stored LLM settings contract:
    - Local model: ``backend="ollama"`` (or ``"local"``) with
      ``llm_local_model`` (also accepts legacy nested
      ``local_model: {"enabled": True, "base_url": ..., "model": ...}``). The
      address follows the local-model rules of :mod:`core.llm.local`: the
      user's stored address only in single-user (lite) mode, otherwise the
      operator's (``HIREEX_LOCAL_LLM_BASE_URL``). The own-key ``base_url`` is
      never used for a local model, and a local-mode user without a model
      gets ``mode="none"``: local mode never falls back to a hosted provider.
    - Own API key: ``openrouter_api_key`` (or ``llm_api_key``) with
      ``model_default`` and ``base_url``.
    Returns ``mode="none"`` when the user has configured neither.
    """
    if not settings:
        return UserModelSelection(mode="none")

    backend = str(settings.get("backend") or "").strip().lower()
    if backend in {"ollama", "local"}:
        return _local_selection(
            settings.get("llm_local_base_url"), settings.get("llm_local_model")
        )

    local_cfg = settings.get("local_model")
    if isinstance(local_cfg, Mapping) and local_cfg.get("enabled"):
        return _local_selection(local_cfg.get("base_url"), local_cfg.get("model"))

    own_key = str(
        settings.get("openrouter_api_key") or settings.get("llm_api_key") or ""
    ).strip()
    model_name = str(
        settings.get("model_default") or settings.get("llm_model") or ""
    ).strip()
    base_url = str(settings.get("base_url") or "").strip()
    if own_key and model_name and base_url:
        return UserModelSelection(
            mode="own_key",
            base_url=base_url.rstrip("/"),
            model=model_name,
            api_key=own_key,
        )

    return UserModelSelection(mode="none")


def resolve_user_model_selection(user_id: UUID | str) -> UserModelSelection:
    """Resolve the user's own model configuration; returns mode='none' if unset."""
    try:
        settings = load_user_settings(user_id)
    except Exception:
        return UserModelSelection(mode="none")
    return adapt_stored_llm_settings(settings)


async def invoke_user_model(
    selection: UserModelSelection,
    request: ModelCallRequest,
) -> ModelCallResponse:
    """Invoke the user's configured local or own-key OpenAI-compatible endpoint."""
    if not selection.is_configured:
        raise RuntimeError("No user model is configured.")

    local = selection.mode == "local"
    if local:
        # PR #5's local-model rules: operator-only address in a multi-user
        # install (re-applied here, whatever the selection carries), then
        # http/https only and link-local / metadata addresses refused after
        # DNS resolution, right before the call.
        base = selection.base_url if users_set_base_url() else default_local_base_url()
        safe_base = await ensure_safe_target(base)
    else:
        safe_base = validate_model_base_url(selection.base_url, allow_private_local=False)

    headers: dict[str, str] = {"Content-Type": "application/json"}
    if selection.mode == "own_key" and selection.api_key:
        headers["Authorization"] = f"Bearer {selection.api_key}"

    messages = [
        {"role": "system", "content": request.system_prompt},
        {"role": "user", "content": request.posting_text},
    ]
    if local:
        # Ollama's native endpoint: the only one that takes a per-request
        # context window (``options.num_ctx``, see core.llm.local).
        endpoint = ollama_chat_url(safe_base)
        payload = ollama_chat_body(request.model, messages, json_mode=True, temperature=0)
    else:
        endpoint = f"{safe_base}/chat/completions"
        payload = {
            "model": request.model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": messages,
        }

    # No redirects; a local server is reached directly (no proxy from the
    # environment), with a short connect timeout.
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, connect=5.0),
        follow_redirects=False,
        trust_env=not local,
    ) as client:
        resp = await client.post(endpoint, headers=headers, json=payload)
        resp.raise_for_status()
        data = openai_shape(resp.json()) if local else resp.json()

    content = (
        data.get("choices", [{}])[0]
        .get("message", {})
        .get("content", "{}")
    )
    parsed = json.loads(content) if isinstance(content, str) else content
    usage = data.get("usage") or {}
    total_tokens = int(
        usage.get("total_tokens")
        or (
            int(usage.get("prompt_tokens") or 0)
            + int(usage.get("completion_tokens") or 0)
        )
    )
    return ModelCallResponse(
        fields=dict(parsed.get("fields") or {}),
        evidence={
            str(k): str(v)
            for k, v in (parsed.get("evidence") or {}).items()
            if v is not None
        },
        tokens_used=max(0, total_tokens),
        model_used=str(data.get("model") or selection.model),
    )
