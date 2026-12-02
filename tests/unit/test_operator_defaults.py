"""Shipped defaults never point at a particular operator.

A fresh self-hosted deployment has no ultra-admin, a host-only session
cookie, a local dev origin, no outbound attribution and no on-call
recipient until the operator configures them through the environment.
"""

from __future__ import annotations

from pathlib import Path
import tomllib

import pytest

from core.config import (
    AdminSettings,
    AuthSettings,
    ObservabilitySettings,
    OpenRouterSettings,
    Settings,
    WebSettings,
)
from core.filters.stoplists import Stoplists
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import OpenRouterBackend

_SHIPPED_SETTINGS = Path(__file__).resolve().parents[2] / "config" / "settings.toml"

_OPERATOR_ENV = (
    "HIREEX_ADMIN__ULTRA_ADMINS",
    "HIREEX_AUTH__COOKIE_DOMAIN",
    "HIREEX_WEB__PUBLIC_ORIGIN",
    "OPENROUTER_HTTP_REFERER",
    "HIREEX_OBSERVABILITY__ONCALL_EMAIL",
    "HIREEX_COST_CANARY__EMAIL",
)


@pytest.fixture(autouse=True)
def _clean_operator_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _OPERATOR_ENV:
        monkeypatch.delenv(name, raising=False)


def test_ultra_admin_allow_list_is_empty_by_default() -> None:
    assert AdminSettings().ultra_admins == []


def test_ultra_admin_allow_list_comes_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HIREEX_ADMIN__ULTRA_ADMINS", '["ops@example.com"]')
    assert AdminSettings().ultra_admins == ["ops@example.com"]


def test_cookie_is_host_only_by_default() -> None:
    auth = AuthSettings()
    assert auth.cookie_domain is None
    assert auth.cookie_attrs(secure=True)["domain"] is None


def test_public_origin_defaults_to_local_dev() -> None:
    assert WebSettings().public_origin == "http://localhost:3000"


def test_no_oncall_recipient_by_default() -> None:
    assert ObservabilitySettings().oncall_email == ""


def test_cost_canary_has_no_built_in_recipient() -> None:
    from core.maintenance import cost_canary

    assert cost_canary._CANARY_EMAIL_TO == ""


def _backend(monkeypatch: pytest.MonkeyPatch) -> OpenRouterBackend:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-master")
    monkeypatch.setattr(
        backend_mod,
        "load_user_settings",
        lambda *_a, **_kw: {"openrouter_api_key": "sk-user-own"},
    )
    return OpenRouterBackend(Settings(), user_id="u-1")


async def test_openrouter_referer_omitted_when_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert OpenRouterSettings().http_referer == ""
    backend = _backend(monkeypatch)
    try:
        assert "HTTP-Referer" not in backend._client.headers
        assert backend._client.headers["X-Title"] == "HireEx"
    finally:
        await backend.aclose()


async def test_openrouter_referer_from_operator_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENROUTER_HTTP_REFERER", "https://app.example.com")
    backend = _backend(monkeypatch)
    try:
        assert backend._client.headers["HTTP-Referer"] == "https://app.example.com"
    finally:
        await backend.aclose()


def test_shipped_company_stoplist_is_empty(tmp_path: Path) -> None:
    """The shipped settings.toml names no company; operators add their own."""
    with _SHIPPED_SETTINGS.open("rb") as fh:
        raw = tomllib.load(fh)
    assert raw["filters"]["company_blacklist"] == []

    stoplists = Stoplists.load(
        settings_path=_SHIPPED_SETTINGS,
        reject_path=tmp_path / "rejected.json",
    )
    assert stoplists.company_blacklist == set()
