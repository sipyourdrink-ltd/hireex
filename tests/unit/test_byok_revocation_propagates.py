"""MT-898: BYOK key refresh-on-call within a 30-second TTL.

Pre-fix the bearer was baked into the ``httpx.AsyncClient`` default
headers at backend ctor time. A long-lived scoring subprocess (10+ min,
hours, indefinite in daemon mode) kept the OLD bearer until the flow
finished — so a user who clicked "Disconnect BYOK" in /settings still
saw their OR account billed for minutes/hours after the row was nulled.

The fix moves bearer resolution to per-call: a 30-second TTL cache
keeps the DB round-trip out of the hot path while bounding the
revocation lag at half a minute.

These tests pin the contract:

* The default httpx client headers do NOT carry ``Authorization`` —
  every wire call must inject it.
* Clearing the BYOK key in the user_settings row makes the next call
  raise ``UserApiKeyMissingError``; it never falls back to the master key.
* A plan change does NOT clear the BYOK: the key is honoured on
  every plan.
* The TTL is honoured — a refresh inside 30s reuses the cached value.
"""

from __future__ import annotations

import time
from typing import Any
from uuid import uuid4

import pytest

from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import (
    _BYOK_BEARER_TTL_S,
    OpenRouterBackend,
    UserApiKeyMissingError,
)


@pytest.fixture(autouse=True)
def _settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-master-key")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")


def _patch_ctor_state(
    monkeypatch: pytest.MonkeyPatch,
    *,
    byok_key: str | None,
    plan: str,
) -> None:
    """Pin ``load_user_settings`` to a fixed shape (``plan`` is informational)."""
    monkeypatch.setattr(
        backend_mod,
        "load_user_settings",
        lambda *_a, **_kw: {
            "openrouter_api_key": byok_key or "",
            "model_default": "openai/gpt-oss-120b:free",
            "model_fallback": "openai/gpt-oss-20b:free",
            "base_url": "https://openrouter.ai/api/v1",
        },
    )
    del plan  # BYOK no longer depends on the plan.


@pytest.mark.asyncio
async def test_default_client_headers_drop_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The httpx client's default headers must NOT carry ``Authorization``.

    Pre-MT-898 the bearer was baked at ctor; revocation took the
    full flow lifetime to propagate. The fix is to drop it from the
    default headers and inject per-call.
    """
    _patch_ctor_state(monkeypatch, byok_key="sk-or-pro-byok", plan="pro")
    backend = OpenRouterBackend(Settings(), user_id=uuid4())
    try:
        # Default header dict must not have any Authorization key.
        # ``httpx.Headers`` is case-insensitive so we check a few shapes.
        assert "authorization" not in (k.lower() for k in backend._client.headers)
    finally:
        await backend.aclose()


@pytest.mark.asyncio
async def test_byok_revocation_propagates_after_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """User clears BYOK; the next refresh after TTL raises, never uses master.

    Simulates the prod incident: a user clicks "Disconnect BYOK", the
    row is nulled, and a long-running scoring subprocess must stop using
    the old key on its next call (within TTL) without switching to the
    master key.
    """
    user_id = uuid4()
    _patch_ctor_state(monkeypatch, byok_key="sk-or-pro-byok", plan="pro")
    backend = OpenRouterBackend(Settings(), user_id=user_id)
    try:
        # Initial bearer = BYOK (Pro plan honoured).
        assert backend._bearer_cached == "sk-or-pro-byok"
        assert backend._bearer_kind_cached == "byok"

        # User clears BYOK (writes NULL to user_settings.openrouter_api_key).
        _patch_ctor_state(monkeypatch, byok_key=None, plan="pro")
        # Force the TTL window to expire.
        backend._bearer_cached_at = time.monotonic() - _BYOK_BEARER_TTL_S - 1
        with pytest.raises(UserApiKeyMissingError):
            await backend._resolve_bearer()
        assert backend._bearer_kind_cached == "none"
        assert backend._bearer_cached == ""
    finally:
        await backend.aclose()


@pytest.mark.asyncio
async def test_plan_change_keeps_byok_after_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plan change does not clear the BYOK on the next refresh.

    BYOK is honoured on every plan, so only the presence of the key in
    ``user_settings`` decides the bearer.
    """
    user_id = uuid4()
    _patch_ctor_state(monkeypatch, byok_key="sk-or-pro-byok", plan="pro")
    backend = OpenRouterBackend(Settings(), user_id=user_id)
    try:
        assert backend._bearer_kind_cached == "byok"

        _patch_ctor_state(monkeypatch, byok_key="sk-or-pro-byok", plan="free")
        backend._bearer_cached_at = time.monotonic() - _BYOK_BEARER_TTL_S - 1
        bearer = await backend._resolve_bearer()
        assert bearer == "sk-or-pro-byok", (
            f"a plan change must not clear BYOK; got {bearer!r}"
        )
        assert backend._bearer_kind_cached == "byok"
    finally:
        await backend.aclose()


@pytest.mark.asyncio
async def test_ttl_reuses_cached_bearer_on_hot_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two resolves inside the TTL window do NOT round-trip the DB."""
    user_id = uuid4()
    call_counter = {"settings": 0}

    def _counting_settings(*_a: Any, **_kw: Any) -> dict[str, Any]:
        call_counter["settings"] += 1
        return {
            "openrouter_api_key": "sk-or-pro-byok",
            "model_default": "openai/gpt-oss-120b:free",
            "model_fallback": "openai/gpt-oss-20b:free",
            "base_url": "https://openrouter.ai/api/v1",
        }

    monkeypatch.setattr(backend_mod, "load_user_settings", _counting_settings)
    backend = OpenRouterBackend(Settings(), user_id=user_id)
    try:
        # Capture the post-ctor counts; the ctor itself consults each
        # helper exactly once.
        ctor_settings = call_counter["settings"]
        # Three back-to-back resolves inside the TTL.
        for _ in range(3):
            await backend._resolve_bearer()
        assert call_counter["settings"] == ctor_settings, (
            "load_user_settings must not be re-called inside the TTL window"
        )
    finally:
        await backend.aclose()


@pytest.mark.asyncio
async def test_settings_lookup_error_keeps_users_last_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A settings lookup error keeps the user's last key, not the master key."""
    _patch_ctor_state(monkeypatch, byok_key="sk-or-pro-byok", plan="pro")
    backend = OpenRouterBackend(Settings(), user_id=uuid4())
    try:

        def _explode(*_a: Any, **_kw: Any) -> dict[str, Any]:
            raise RuntimeError("settings store down")

        monkeypatch.setattr(backend_mod, "load_user_settings", _explode)
        backend._bearer_cached_at = time.monotonic() - _BYOK_BEARER_TTL_S - 1
        assert await backend._resolve_bearer() == "sk-or-pro-byok"
        assert backend._bearer_kind_cached == "byok"
    finally:
        await backend.aclose()


@pytest.mark.asyncio
async def test_settings_lookup_error_after_key_removal_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No cached user key and a lookup error → raise, never the master key."""
    _patch_ctor_state(monkeypatch, byok_key="sk-or-pro-byok", plan="pro")
    backend = OpenRouterBackend(Settings(), user_id=uuid4())
    try:
        _patch_ctor_state(monkeypatch, byok_key=None, plan="pro")
        backend._bearer_cached_at = time.monotonic() - _BYOK_BEARER_TTL_S - 1
        with pytest.raises(UserApiKeyMissingError):
            await backend._resolve_bearer()

        def _explode(*_a: Any, **_kw: Any) -> dict[str, Any]:
            raise RuntimeError("settings store down")

        monkeypatch.setattr(backend_mod, "load_user_settings", _explode)
        with pytest.raises(UserApiKeyMissingError) as excinfo:
            await backend._resolve_bearer()
        assert excinfo.value.lookup_failed is True
    finally:
        await backend.aclose()


@pytest.mark.asyncio
async def test_user_id_less_backend_keeps_master_key(
    monkeypatch: pytest.MonkeyPatch,
    operator_cli: None,
) -> None:
    """Daemons / boot probes (no user_id) cannot refresh — master stays.

    A backend constructed without ``user_id`` has no DB row to refresh
    against; the helper short-circuits and keeps whatever bearer the
    ctor resolved. This protects daemon paths from a phantom DB hit.
    """
    monkeypatch.setattr(
        backend_mod,
        "load_user_settings",
        lambda *_a, **_kw: {
            "openrouter_api_key": "",
            "model_default": "openai/gpt-oss-120b:free",
            "model_fallback": "openai/gpt-oss-20b:free",
            "base_url": "https://openrouter.ai/api/v1",
        },
    )
    backend = OpenRouterBackend(Settings(), user_id=None)
    try:
        # Force TTL expiry; the helper must NOT consult the DB.
        backend._bearer_cached_at = time.monotonic() - _BYOK_BEARER_TTL_S - 1

        def _explode(*_a: Any, **_kw: Any) -> dict[str, Any]:
            raise AssertionError(
                "load_user_settings must not run for user_id-less backends",
            )

        monkeypatch.setattr(backend_mod, "load_user_settings", _explode)
        bearer = await backend._resolve_bearer()
        assert bearer == "sk-master-key"
    finally:
        await backend.aclose()
