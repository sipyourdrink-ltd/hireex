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

import os
from typing import Any, Final, Literal
from urllib.parse import urlsplit

import httpx

from core.llm.impersonation import refuse_llm_during_impersonation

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

# Short budget: a local server answers fast or is not running.
PROBE_TIMEOUT: Final = httpx.Timeout(5.0, connect=2.0)
# A test generation may need to load the model first.
TEST_TIMEOUT: Final = httpx.Timeout(60.0, connect=2.0)


class LocalModelError(Exception):
    """The local model server could not be used (bad URL, unreachable, error)."""


def default_local_base_url() -> str:
    """Return the Ollama address used when the user has not set one."""
    return (os.environ.get(LOCAL_BASE_URL_ENV) or "").strip() or DEFAULT_LOCAL_BASE_URL


def normalize_base_url(raw: str | None) -> str:
    """Validate an Ollama address and return it without a trailing ``/v1``.

    Raises:
        LocalModelError: the URL is not ``http``/``https``, has no host,
            or carries credentials, a query or a fragment.
    """
    value = (raw or "").strip()
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"}:
        raise LocalModelError("The address must start with http:// or https://.")
    if not parts.hostname:
        raise LocalModelError("The address has no host name.")
    if parts.username or parts.password:
        raise LocalModelError("The address must not contain a user name or password.")
    if parts.query or parts.fragment:
        raise LocalModelError("The address must not contain a query or fragment.")
    path = parts.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[: -len("/v1")]
    netloc = parts.netloc
    return f"{parts.scheme}://{netloc}{path}"


def openai_base(raw: str | None) -> str:
    """Return the OpenAI-compatible API root (``<base>/v1``) for ``raw``."""
    return normalize_base_url(raw or default_local_base_url()) + "/v1"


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
    url = openai_base(base_url) + "/models"
    owned = client is None
    http = client or _client(PROBE_TIMEOUT)
    try:
        resp = await http.get(url, timeout=PROBE_TIMEOUT)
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
        url = openai_base(base_url) + "/chat/completions"
    except LocalModelError as exc:
        return False, str(exc)
    if not (model or "").strip():
        return False, "Choose a model first."
    payload = {
        "model": model.strip(),
        "messages": [{"role": "user", "content": "Reply with the single word OK."}],
        "max_tokens": 8,
        "stream": False,
    }
    owned = client is None
    http = client or _client(TEST_TIMEOUT)
    try:
        resp = await http.post(url, json=payload, timeout=TEST_TIMEOUT)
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
        choices = resp.json().get("choices") or []
    except (ValueError, AttributeError):
        choices = []
    if not choices:
        return False, f"{model} returned no answer."
    return True, f"{model} answered."


__all__ = [
    "BACKEND_FOR_MODE",
    "DEFAULT_LOCAL_BASE_URL",
    "LOCAL_BASE_URL_ENV",
    "MODE_LOCAL",
    "MODE_NONE",
    "MODE_OWN_KEY",
    "LLMMode",
    "LocalModelError",
    "check_local_model",
    "default_local_base_url",
    "list_local_models",
    "llm_mode",
    "normalize_base_url",
    "openai_base",
]
