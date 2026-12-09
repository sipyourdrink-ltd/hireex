"""Posting-field extraction follows PR #5's local-model address and key rules.

- Multi-user install: the address is the operator's
  (``HIREEX_LOCAL_LLM_BASE_URL``); a user-supplied ``base_url`` or
  ``llm_local_base_url`` is ignored. Single-user (lite): the user's address.
- Link-local / metadata addresses are refused, also after DNS resolution.
- Local mode never falls back to a hosted provider; own-key mode needs the
  user's own key.

Offline: Ollama and any provider are ``respx`` routes that record calls.
"""

from __future__ import annotations

from collections.abc import Iterator
import json
import socket
from typing import Any

import httpx
import pytest
import respx

from core.config import _SETTINGS_CACHE
from core.llm import local
from core.posting_fields import model_client
from core.posting_fields.model_client import (
    ModelCallRequest,
    UserModelSelection,
    adapt_stored_llm_settings,
    invoke_user_model,
)

OPERATOR = "http://localhost:11434"
REQUEST = ModelCallRequest(
    model="m", system_prompt="Extract.", posting_text="A posting."
)
# Ollama's native chat answer (local calls use /api/chat with num_ctx).
CHAT = "/api/chat"
ANSWER = {
    "message": {
        "role": "assistant",
        "content": json.dumps({"fields": {"role_title": "Engineer"}, "evidence": {}}),
    },
    "prompt_eval_count": 2,
    "eval_count": 1,
}


def _mode(monkeypatch: pytest.MonkeyPatch, *, single_user: bool) -> None:
    monkeypatch.setenv(
        "HIREEX_AUTH__LOCAL_SINGLE_USER", "true" if single_user else "false"
    )
    monkeypatch.setenv(local.LOCAL_BASE_URL_ENV, OPERATOR)
    _SETTINGS_CACHE.clear()


@pytest.fixture(autouse=True)
def _clear_cache() -> Iterator[None]:
    _SETTINGS_CACHE.clear()
    yield
    _SETTINGS_CACHE.clear()


@pytest.mark.parametrize(
    "row",
    [
        {
            "backend": "ollama",
            "base_url": "http://10.1.2.3:6379",
            "llm_local_model": "m",
        },
        {
            "backend": "ollama",
            "llm_local_base_url": "http://10.1.2.3:6379",
            "llm_local_model": "m",
        },
        {
            "local_model": {
                "enabled": True,
                "base_url": "http://10.1.2.3:6379",
                "model": "m",
            }
        },
    ],
)
def test_multi_user_ignores_a_user_supplied_address(
    monkeypatch: pytest.MonkeyPatch, row: dict[str, Any]
) -> None:
    _mode(monkeypatch, single_user=False)
    selection = adapt_stored_llm_settings(row)
    assert selection.mode == "local"
    assert selection.base_url == OPERATOR


def test_single_user_keeps_the_users_address(monkeypatch: pytest.MonkeyPatch) -> None:
    _mode(monkeypatch, single_user=True)
    selection = adapt_stored_llm_settings(
        {
            "backend": "ollama",
            "llm_local_base_url": "http://192.168.1.20:11434/v1/",
            "llm_local_model": "m",
        }
    )
    assert selection.base_url == "http://192.168.1.20:11434"


@pytest.mark.asyncio
async def test_multi_user_call_goes_to_the_operator_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mode(monkeypatch, single_user=False)
    # Even a selection that carries another address is sent to the operator's.
    forged = UserModelSelection(
        mode="local", base_url="http://10.1.2.3:6379", model="m"
    )
    with respx.mock(assert_all_mocked=True) as router:
        ok = router.post(f"{OPERATOR}{CHAT}").mock(
            return_value=httpx.Response(200, json=ANSWER)
        )
        response = await invoke_user_model(forged, REQUEST)
    assert ok.call_count == 1
    assert json.loads(ok.calls[0].request.content)["options"]["num_ctx"] == 8192
    assert response.fields == {"role_title": "Engineer"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "address",
    [
        "http://169.254.169.254",
        "http://[fe80::1]:11434",
        "http://meta.example.com:11434",
    ],
)
async def test_metadata_address_is_refused(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    _mode(monkeypatch, single_user=True)
    real = socket.getaddrinfo

    def resolve(host: str, *args: Any, **kwargs: Any) -> Any:
        if host == "meta.example.com":
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 11434))
            ]
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    selection = adapt_stored_llm_settings(
        {"backend": "ollama", "llm_local_base_url": address, "llm_local_model": "m"}
    )
    with respx.mock(assert_all_mocked=True) as router:
        with pytest.raises(local.BlockedAddressError):
            await invoke_user_model(selection, REQUEST)
        assert router.calls.call_count == 0


@pytest.mark.asyncio
async def test_operator_metadata_address_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mode(monkeypatch, single_user=False)
    monkeypatch.setenv(local.LOCAL_BASE_URL_ENV, "http://169.254.169.254")
    selection = adapt_stored_llm_settings({"backend": "ollama", "llm_local_model": "m"})
    with respx.mock(assert_all_mocked=True) as router:
        with pytest.raises(local.BlockedAddressError):
            await invoke_user_model(selection, REQUEST)
        assert router.calls.call_count == 0


@pytest.mark.parametrize("single_user", [True, False])
def test_local_mode_never_falls_back_to_a_hosted_provider(
    monkeypatch: pytest.MonkeyPatch, single_user: bool
) -> None:
    _mode(monkeypatch, single_user=single_user)
    # Local mode, no model chosen, an own key and provider base stored: nothing runs.
    selection = adapt_stored_llm_settings(
        {
            "backend": "ollama",
            "openrouter_api_key": "sk-or-user",
            "model_default": "vendor/model",
            "base_url": "https://provider.example.com/api/v1",
        }
    )
    assert selection.mode == "none"
    # Local mode with a model: the provider base_url is never the address.
    chosen = adapt_stored_llm_settings(
        {
            "backend": "ollama",
            "llm_local_model": "m",
            "base_url": "https://provider.example.com/api/v1",
        }
    )
    assert chosen.base_url == OPERATOR


@pytest.mark.asyncio
async def test_no_hosted_call_without_the_users_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _mode(monkeypatch, single_user=False)
    selection = adapt_stored_llm_settings(
        {
            "backend": "openrouter",
            "model_default": "vendor/model",
            "base_url": "https://provider.example.com/api/v1",
        }
    )
    assert selection.mode == "none"
    with respx.mock(assert_all_mocked=True) as router:
        with pytest.raises(RuntimeError, match="No user model"):
            await invoke_user_model(selection, REQUEST)
        assert router.calls.call_count == 0


@pytest.mark.asyncio
async def test_redirects_are_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    _mode(monkeypatch, single_user=False)
    selection = adapt_stored_llm_settings({"backend": "ollama", "llm_local_model": "m"})
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        router.post(f"{OPERATOR}{CHAT}").mock(
            return_value=httpx.Response(
                307, headers={"location": "http://169.254.169.254/x"}
            )
        )
        target = router.post("http://169.254.169.254/x").mock(
            return_value=httpx.Response(200)
        )
        with pytest.raises(httpx.HTTPStatusError):
            await invoke_user_model(selection, REQUEST)
    assert target.call_count == 0


def test_module_uses_the_local_model_resolver() -> None:
    assert model_client.effective_base_url is local.effective_base_url
    assert model_client.ensure_safe_target is local.ensure_safe_target
