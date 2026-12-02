"""MT-566: BYOK gate is fail-closed at backend init.

Pre-fix the gate silently zeroed the BYOK key for non-Pro users and
fell through to the master key. The user's settings UI showed "BYOK
active" while every wire call billed our master pool. Now the ctor
raises :class:`BYOKNotAllowed` so the route surfaces a 4xx and the
user sees that their key was rejected.
"""

from __future__ import annotations

from typing import Any

import pytest

from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import BYOKNotAllowed, OpenRouterBackend


@pytest.fixture(autouse=True)
def _settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-master")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")


def _patch_user(
    monkeypatch: pytest.MonkeyPatch,
    *,
    byok_key: str,
    plan: str,
    plan_lookup_raises: bool = False,
) -> None:
    """Pin ``load_user_settings`` to return a row with the pasted BYOK key.

    The plan lookup is patched separately because it lives behind a
    sync function reference (``_user_plan_for_byok``).
    """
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

    if plan_lookup_raises:

        def _raise(_uid: Any) -> str:
            raise RuntimeError("DB blip")

        monkeypatch.setattr(backend_mod, "_user_plan_for_byok", _raise)
    else:
        monkeypatch.setattr(
            backend_mod,
            "_user_plan_for_byok",
            lambda _uid: plan,
        )


def test_byok_for_free_user_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """Free user with a pasted BYOK key cannot construct the backend."""
    _patch_user(monkeypatch, byok_key="sk-user-free", plan="free")
    with pytest.raises(BYOKNotAllowed):
        OpenRouterBackend(Settings(), user_id="alice@x.io")


def test_byok_for_plus_user_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plus user with a pasted BYOK key cannot construct the backend."""
    _patch_user(monkeypatch, byok_key="sk-user-plus", plan="plus")
    with pytest.raises(BYOKNotAllowed):
        OpenRouterBackend(Settings(), user_id="bob@x.io")


def test_byok_for_pro_user_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pro user with a pasted BYOK key boots cleanly (master fallback OK)."""
    _patch_user(monkeypatch, byok_key="sk-user-pro", plan="pro")
    backend = OpenRouterBackend(Settings(), user_id="carol@x.io")
    # No exception → ctor accepted the BYOK; smoke-check the resolved
    # bearer that the per-call refresh hook will inject (MT-898 — the
    # legacy ``self._client.headers["Authorization"]`` assertion no
    # longer applies because the client default header is intentionally
    # bare so revocation lands within the TTL).
    assert "sk-user-pro" in backend._bearer_cached
    assert backend._bearer_kind_cached == "byok"


def test_byok_plan_lookup_failure_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A DB blip on plan lookup must NOT silently demote to master.

    Pre-fix the fail-closed default of ``_user_plan_for_byok`` was
    ``"free"``, so any RLS deny / SELECT timeout looked like a Free
    user with BYOK and silently zeroed the key — the real Pro user
    paid our master pool. Now any exception during lookup raises
    :class:`BYOKNotAllowed` so the route surfaces a 503 and the user
    can retry rather than silently riding the master key.
    """
    _patch_user(
        monkeypatch,
        byok_key="sk-user-pro",
        plan="pro",
        plan_lookup_raises=True,
    )
    with pytest.raises(BYOKNotAllowed):
        OpenRouterBackend(Settings(), user_id="dave@x.io")


def test_no_byok_does_not_consult_plan_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty BYOK → ctor never asks ``_user_plan_for_byok``.

    A raised plan lookup must not crash users who did NOT paste a key.
    """
    monkeypatch.setattr(
        backend_mod,
        "load_user_settings",
        lambda *_a, **_kw: {"openrouter_api_key": ""},
    )

    def _explode(_uid: Any) -> str:
        raise AssertionError("plan lookup should not be called")

    monkeypatch.setattr(backend_mod, "_user_plan_for_byok", _explode)
    # No exception means we never consulted the plan lookup.
    OpenRouterBackend(Settings(), user_id="erin@x.io")
