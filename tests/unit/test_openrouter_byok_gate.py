"""Bring-your-own-key is honoured on every plan and is the only user key.

A user who pastes their own OpenRouter key into ``/settings`` gets that
key as the bearer for their calls, whatever their plan. There is no plan
lookup on the BYOK path. A user without a key never runs on the
deployment's master key: building the backend, or a call after the key
is removed, raises ``UserApiKeyMissingError``. Only a backend built
without a user (daemons, boot probes) uses the master key.
"""

from __future__ import annotations

from pydantic import BaseModel
import pytest
import respx

from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import OpenRouterBackend, UserApiKeyMissingError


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


def test_keyless_user_backend_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """No pasted key → building the backend asks for the user's key."""
    _patch_user(monkeypatch, byok_key="")
    with pytest.raises(UserApiKeyMissingError) as excinfo:
        OpenRouterBackend(Settings(), user_id="user-without-key")
    assert "add your model-provider API key in settings" in str(excinfo.value)
    assert excinfo.value.user_id == "user-without-key"
    assert excinfo.value.lookup_failed is False


def test_settings_lookup_failure_does_not_use_master_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed settings lookup for a user raises instead of using the master key."""

    def _explode(*_a: object, **_kw: object) -> dict[str, str]:
        raise RuntimeError("settings store down")

    monkeypatch.setattr(backend_mod, "load_user_settings", _explode)
    with pytest.raises(UserApiKeyMissingError) as excinfo:
        OpenRouterBackend(Settings(), user_id="user-lookup-fails")
    assert excinfo.value.lookup_failed is True
    assert "add your model-provider API key in settings" in str(excinfo.value)


class _Reply(BaseModel):
    ok: bool


async def test_llm_call_after_key_removal_fails_before_the_wire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An LLM call after the user removed their key raises and sends nothing."""
    _patch_user(monkeypatch, byok_key="sk-user-own")
    backend = OpenRouterBackend(Settings(), user_id="user-removes-key")
    try:
        _patch_user(monkeypatch, byok_key="")
        backend._bearer_cached_at = 0.0  # force the cold path
        with respx.mock(assert_all_called=False) as router:
            route = router.post(url__regex=r".*/chat/completions")
            with pytest.raises(UserApiKeyMissingError):
                await backend.complete(prompt="p-unique-keyless", response_model=_Reply)
            assert route.call_count == 0
    finally:
        await backend.aclose()


async def test_removed_user_key_does_not_fall_back_to_master(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A key removed after construction raises on the next refresh."""
    _patch_user(monkeypatch, byok_key="sk-user-own")
    backend = OpenRouterBackend(Settings(), user_id="user-removes-key")
    try:
        assert await backend._resolve_bearer() == "sk-user-own"
        _patch_user(monkeypatch, byok_key="")
        backend._bearer_cached_at = 0.0  # force the cold path
        with pytest.raises(UserApiKeyMissingError):
            await backend._resolve_bearer()
        assert backend._bearer_kind_cached == "none"
    finally:
        await backend.aclose()


async def test_operator_backend_without_user_uses_master_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backend without a user runs on the master key only in an opted-in CLI.

    Review round 2: outside the CLI opt-in (the API process, any
    user-facing path) the installation-wide key is never used, and neither
    is the admin-default user's stored key.
    """
    from core.llm import operator_key

    _patch_user(monkeypatch, byok_key="sk-admin-default-user")
    with pytest.raises(operator_key.OperatorKeyNotAllowedError):
        OpenRouterBackend(Settings(), user_id=None)

    operator_key.allow_for_cli()
    backend = OpenRouterBackend(Settings(), user_id=None)
    try:
        assert await backend._resolve_bearer() == "sk-master"
        assert backend._bearer_kind_cached == "master"
    finally:
        await backend.aclose()


async def test_bearer_refresh_keeps_byok_without_plan_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The per-call refresh keeps the user's key once the TTL expires."""
    _patch_user(monkeypatch, byok_key="sk-user-own")
    backend = OpenRouterBackend(Settings(), user_id="frank")
    backend._bearer_cached_at = 0.0  # force the cold path
    assert await backend._resolve_bearer() == "sk-user-own"
    assert backend._bearer_kind_cached == "byok"
