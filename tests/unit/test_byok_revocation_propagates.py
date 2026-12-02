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
* BYOK→master transition fires when the user_settings row clears the
  BYOK key.
* Plan downgrade (Pro→Plus) clears the BYOK in the same refresh.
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
    """Pin ``load_user_settings`` + ``_user_plan_for_byok`` to a fixed shape."""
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
    monkeypatch.setattr(
        backend_mod,
        "_user_plan_for_byok",
        lambda _uid: plan,
    )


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
    """User clears BYOK; next ``_resolve_bearer`` after TTL falls back to master.

    Simulates the prod incident: a Pro user clicks "Disconnect BYOK",
    the row is nulled, a long-running scoring subprocess must fall
    back to the master key on its next call (within TTL).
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
        bearer = await backend._resolve_bearer()
        assert bearer == "sk-master-key", (
            f"BYOK revocation must fall back to master after TTL; got {bearer!r}"
        )
        assert backend._bearer_kind_cached == "master"
    finally:
        await backend.aclose()


@pytest.mark.asyncio
async def test_plan_downgrade_propagates_after_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pro→Plus downgrade clears the BYOK on next refresh.

    A user who was Pro at ctor time and dropped to Plus while the
    daemon was still scoring must lose their BYOK header within TTL.
    """
    user_id = uuid4()
    _patch_ctor_state(monkeypatch, byok_key="sk-or-pro-byok", plan="pro")
    backend = OpenRouterBackend(Settings(), user_id=user_id)
    try:
        assert backend._bearer_kind_cached == "byok"

        # Plan downgraded; BYOK is still in user_settings (the user has
        # not touched their settings — only their plan churned).
        _patch_ctor_state(monkeypatch, byok_key="sk-or-pro-byok", plan="plus")
        backend._bearer_cached_at = time.monotonic() - _BYOK_BEARER_TTL_S - 1
        bearer = await backend._resolve_bearer()
        assert bearer == "sk-master-key", (
            f"plan downgrade must clear BYOK; got {bearer!r}"
        )
        assert backend._bearer_kind_cached == "master"
    finally:
        await backend.aclose()


@pytest.mark.asyncio
async def test_ttl_reuses_cached_bearer_on_hot_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two resolves inside the TTL window do NOT round-trip the DB."""
    user_id = uuid4()
    call_counter = {"plan": 0, "settings": 0}

    def _counting_settings(*_a: Any, **_kw: Any) -> dict[str, Any]:
        call_counter["settings"] += 1
        return {
            "openrouter_api_key": "sk-or-pro-byok",
            "model_default": "openai/gpt-oss-120b:free",
            "model_fallback": "openai/gpt-oss-20b:free",
            "base_url": "https://openrouter.ai/api/v1",
        }

    def _counting_plan(_uid: Any) -> str:
        call_counter["plan"] += 1
        return "pro"

    monkeypatch.setattr(backend_mod, "load_user_settings", _counting_settings)
    monkeypatch.setattr(backend_mod, "_user_plan_for_byok", _counting_plan)
    backend = OpenRouterBackend(Settings(), user_id=user_id)
    try:
        # Capture the post-ctor counts; the ctor itself consults each
        # helper exactly once.
        ctor_settings = call_counter["settings"]
        ctor_plan = call_counter["plan"]
        # Three back-to-back resolves inside the TTL.
        for _ in range(3):
            await backend._resolve_bearer()
        assert call_counter["settings"] == ctor_settings, (
            "load_user_settings must not be re-called inside the TTL window"
        )
        assert call_counter["plan"] == ctor_plan, (
            "_user_plan_for_byok must not be re-called inside the TTL window"
        )
    finally:
        await backend.aclose()


@pytest.mark.asyncio
async def test_user_id_less_backend_keeps_master_key(
    monkeypatch: pytest.MonkeyPatch,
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
