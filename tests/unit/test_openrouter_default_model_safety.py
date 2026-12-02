"""MT-897: warn loudly when ``OPENROUTER_MODEL_DEFAULT`` pins a paid slug.

Pre-fix an absent-minded env override on prod silently broke every Free
user — quote_call raised ``PlanGated``, the scoring flow logged once
per cycle, and the user's queue stayed empty for the rest of time.

The fix is to log a structured warning at backend ctor time so the
operator notices the misconfiguration on the first request. The warning
fires once per (slug, plan) combo per process so a legitimate Pro
override does not spam logs.

Captures are taken via :func:`structlog.testing.capture_logs` because
the warnings ride structlog's binder, not stdlib ``logging`` (so
``pytest.caplog`` would miss them).
"""

from __future__ import annotations

from typing import Any

import pytest
from structlog.testing import capture_logs

from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import (
    _DEFAULT_MODEL_PAID_WARNED,
    OpenRouterBackend,
)


@pytest.fixture(autouse=True)
def _settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin a master OR key + reset the per-process dedup set per-test."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-master")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    _DEFAULT_MODEL_PAID_WARNED.clear()


def _stub_user(
    monkeypatch: pytest.MonkeyPatch,
    *,
    model_default: str,
    plan: str,
) -> None:
    """Pin ``load_user_settings`` + ``_user_plan_for_byok`` for the ctor."""
    monkeypatch.setattr(
        backend_mod,
        "load_user_settings",
        lambda *_a, **_kw: {
            "openrouter_api_key": "",
            "model_default": model_default,
            "model_fallback": "openai/gpt-oss-120b:free",
            "base_url": "https://openrouter.ai/api/v1",
        },
    )
    monkeypatch.setattr(
        backend_mod,
        "_user_plan_for_byok",
        lambda _uid: plan,
    )


def _events_with_key(events: list[dict[str, Any]], event_name: str) -> list[dict[str, Any]]:
    """Return every captured structlog event whose ``event`` equals ``event_name``."""
    return [e for e in events if e.get("event") == event_name]


def test_paid_default_for_free_user_logs_structured_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Free user + paid default → ``openrouter.default_model_paid`` warning."""
    _stub_user(
        monkeypatch,
        model_default="anthropic/claude-sonnet-4.6",
        plan="free",
    )

    with capture_logs() as events:
        OpenRouterBackend(Settings(), user_id="alice@x.io")

    paid_events = _events_with_key(events, "openrouter.default_model_paid")
    assert paid_events, (
        f"expected at least one openrouter.default_model_paid event; "
        f"captured: {[e.get('event') for e in events]!r}"
    )
    paid = paid_events[0]
    assert paid.get("model") == "anthropic/claude-sonnet-4.6"
    assert paid.get("tier_min") == "pro"
    assert paid.get("plan") == "free"


def test_paid_default_warning_dedupes_per_combo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two ctors with the same (slug, plan) emit only one warning."""
    _stub_user(
        monkeypatch,
        model_default="anthropic/claude-sonnet-4.6",
        plan="free",
    )

    with capture_logs() as events:
        OpenRouterBackend(Settings(), user_id="alice@x.io")
        OpenRouterBackend(Settings(), user_id="bob@x.io")

    paid_events = _events_with_key(events, "openrouter.default_model_paid")
    # Exactly one warning across the two ctors — the dedup is keyed on
    # (slug, plan) so a legitimate Pro override (different plan) would
    # still emit. Same-combo repetition must NOT spam logs.
    assert len(paid_events) == 1, (
        f"expected exactly 1 dedup'd warning; got {len(paid_events)}: {paid_events!r}"
    )


def test_free_default_does_not_warn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Free default → no ``default_model_paid`` warning (the happy path)."""
    _stub_user(
        monkeypatch,
        model_default="inclusionai/ling-2.6-flash:free",
        plan="free",
    )
    with capture_logs() as events:
        OpenRouterBackend(Settings(), user_id="carol@x.io")

    paid_events = _events_with_key(events, "openrouter.default_model_paid")
    assert paid_events == [], (
        f"free-tier default must not trip the paid warning; got: {paid_events!r}"
    )


def test_unknown_default_logs_unknown_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default model not in CATALOG logs ``openrouter.default_model_unknown``.

    A typo (``anthropic/claude-sonnet-46`` vs ``-4.6``) silently broke
    every paid call pre-fix; the structured log now surfaces the gap.
    """
    _stub_user(
        monkeypatch,
        model_default="totally-made-up/model:1234",
        plan="pro",
    )
    with capture_logs() as events:
        OpenRouterBackend(Settings(), user_id="dave@x.io")

    unknown_events = _events_with_key(events, "openrouter.default_model_unknown")
    assert unknown_events, (
        f"expected an openrouter.default_model_unknown event; "
        f"captured: {[e.get('event') for e in events]!r}"
    )
    assert unknown_events[0].get("model") == "totally-made-up/model:1234"
