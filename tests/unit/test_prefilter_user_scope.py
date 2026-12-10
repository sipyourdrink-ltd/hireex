"""MT-111 unit tests: prefilter resolves model + key per tenant.

`LLMPrefilter()` zero-arg fell through to admin defaults so every
tenant's prefilter call billed the operator's master OpenRouter key.
The fix threads `user_id` from the ctor down to the OpenRouter backend.
"""

from __future__ import annotations

from typing import Any

import pytest

import core.filters.llm_prefilter as prefilter_mod


class _FakeBackend:
    """Captures ctor kwargs so we can assert what reached the backend."""

    last_kwargs: dict[str, Any] | None = None

    def __init__(self, settings, **kwargs) -> None:  # type: ignore[no-untyped-def]
        _FakeBackend.last_kwargs = {"settings": settings, **kwargs}


@pytest.fixture(autouse=True)
def _swap_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace ``OpenRouterBackend`` with a capturing stub."""
    _FakeBackend.last_kwargs = None
    monkeypatch.setattr(prefilter_mod, "OpenRouterBackend", _FakeBackend)


@pytest.fixture
def _stub_settings_for_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make ``get_settings_for_user`` return a per-user prefilter block."""

    class _PrefilterCfg:
        mode = "cloud"
        model = "anthropic/claude-haiku-4.5"
        fallback_model = None
        base_url = None
        enabled = True
        threshold = 0.45

    class _OpenRouterCfg:
        model_prefilter = "openai/gpt-oss-20b:free"
        model_default = "x"
        model_fallback = "y"
        base_url = "https://or"
        api_key = "admin-key"

    class _AgentLLM:
        fallback_chain = ()

    class _AgentCfg:
        llm = _AgentLLM()

    class _Settings:
        prefilter = _PrefilterCfg()
        openrouter = _OpenRouterCfg()
        agent = _AgentCfg()

    monkeypatch.setattr(
        prefilter_mod,
        "get_settings_for_user",
        lambda uid: _Settings(),
    )
    monkeypatch.setattr(
        prefilter_mod,
        "_default_user_id",
        lambda: "admin@example.com",
    )


def test_user_id_reaches_openrouter_backend(_stub_settings_for_user) -> None:
    """The resolved `user_id` must be forwarded to the backend ctor."""
    uid = "alice@example.com"
    prefilter_mod.LLMPrefilter(user_id=uid)
    assert _FakeBackend.last_kwargs is not None
    assert _FakeBackend.last_kwargs["user_id"] == uid


def test_zero_arg_user_id_falls_back_to_admin(_stub_settings_for_user) -> None:
    """Zero-arg falls back to the admin email so legacy CLI keeps working."""
    prefilter_mod.LLMPrefilter()
    assert _FakeBackend.last_kwargs is not None
    assert _FakeBackend.last_kwargs["user_id"] == "admin@example.com"


def test_user_a_does_not_leak_to_user_b(_stub_settings_for_user) -> None:
    """Two prefilters with different `user_id` must not share state."""
    prefilter_mod.LLMPrefilter(user_id="alice@example.com")
    a_kwargs = dict(_FakeBackend.last_kwargs or {})
    prefilter_mod.LLMPrefilter(user_id="bob@example.com")
    b_kwargs = dict(_FakeBackend.last_kwargs or {})
    assert a_kwargs["user_id"] == "alice@example.com"
    assert b_kwargs["user_id"] == "bob@example.com"
