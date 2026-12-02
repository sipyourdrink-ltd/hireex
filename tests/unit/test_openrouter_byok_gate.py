"""Bring-your-own-key is honoured on every plan.

A user who pastes their own OpenRouter key into ``/settings`` gets that
key as the bearer for their calls, whatever their plan. There is no plan
lookup on the BYOK path; an empty key falls back to the deployment's
master key.
"""

from __future__ import annotations

import pytest

from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import OpenRouterBackend


@pytest.fixture(autouse=True)
def _settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-master")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")


def _patch_user(monkeypatch: pytest.MonkeyPatch, *, byok_key: str) -> None:
    """Pin ``load_user_settings`` to return a row with ``byok_key``."""
    monkeypatch.setattr(
        backend_mod,
        "load_user_settings",
        lambda *_a, **_kw: {
            "openrouter_api_key": byok_key,
            "model_default": "x",
            "model_fallback": "y",
            "base_url": "https://openrouter.ai/api/v1",
        },
    )


@pytest.mark.parametrize("user_id", ["free-user", "plus-user", "pro-user"])
def test_byok_used_as_bearer_on_any_plan(
    monkeypatch: pytest.MonkeyPatch,
    user_id: str,
) -> None:
    """A pasted key becomes the bearer; no plan gate is consulted."""
    _patch_user(monkeypatch, byok_key="sk-user-own")
    backend = OpenRouterBackend(Settings(), user_id=user_id)
    assert backend._bearer_cached == "sk-user-own"
    assert backend._bearer_kind_cached == "byok"


def test_no_plan_lookup_helper_remains() -> None:
    """The Pro-only plan lookup and its cache are gone from the backend."""
    assert not hasattr(backend_mod, "_user_plan_for_byok")
    assert not hasattr(backend_mod, "_BYOK_PLAN_CACHE")
    assert not hasattr(backend_mod, "BYOKNotAllowed")


def test_empty_byok_uses_master_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """No pasted key → the master key is the bearer."""
    _patch_user(monkeypatch, byok_key="")
    backend = OpenRouterBackend(Settings(), user_id="erin")
    assert backend._bearer_cached == "sk-master"
    assert backend._bearer_kind_cached == "master"


async def test_bearer_refresh_keeps_byok_without_plan_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The per-call refresh keeps the user's key once the TTL expires."""
    _patch_user(monkeypatch, byok_key="sk-user-own")
    backend = OpenRouterBackend(Settings(), user_id="frank")
    backend._bearer_cached_at = 0.0  # force the cold path
    assert await backend._resolve_bearer() == "sk-user-own"
    assert backend._bearer_kind_cached == "byok"
