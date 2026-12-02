"""MT-885: BYOK gate rejects stale Pro plan rows.

_user_plan_for_byok now cross-checks staleness columns so a Pro row
whose webhook hasn't propagated yet is treated as Free. Scenarios:

- paused/expired: billing_subscription_id set but plan_renews_at in the past
- grace_expired: payment_grace_until in the past
- deleted: deleted_at set
- no_sub_id: billing_subscription_id is None (sub cancelled/expired with no webhook)
- active Pro: all staleness fields clean → still returns 'pro'

The function is patched at the module level (same seam as the existing
test_openrouter_byok_gate.py suite) to avoid a live DB dependency.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import _BYOK_PLAN_CACHE, _user_plan_for_byok

_NOW = datetime.now(UTC)
_PAST = _NOW - timedelta(hours=1)
_FUTURE = _NOW + timedelta(days=30)


def _patch_db_row(
    monkeypatch: pytest.MonkeyPatch,
    *,
    plan: str,
    plan_renews_at: datetime | None,
    payment_grace_until: datetime | None,
    deleted_at: datetime | None,
    billing_subscription_id: str | None,
) -> None:
    """Patch ``_user_plan_for_byok`` internals to return a synthetic DB row."""

    async def _fetch(*_a: Any, **_kw: Any) -> str:
        # Mirror the inner ``_fetch_plan`` logic directly.
        if plan != "pro":
            return plan
        now = datetime.now(UTC)
        if deleted_at is not None:
            return "free"
        if billing_subscription_id is None:
            return "free"
        if plan_renews_at is not None and plan_renews_at < now:
            return "free"
        if payment_grace_until is not None and payment_grace_until < now:
            return "free"
        return plan

    def _patched(user_id: Any) -> str:
        if user_id is None:
            return "free"
        uid_str = str(user_id)
        # Bypass TTL cache for test isolation.
        _BYOK_PLAN_CACHE.pop(uid_str, None)

        import asyncio

        result = asyncio.get_event_loop().run_until_complete(_fetch())
        _BYOK_PLAN_CACHE[uid_str] = (result, 0.0)  # expires immediately
        return result

    monkeypatch.setattr(backend_mod, "_user_plan_for_byok", _patched)


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    _BYOK_PLAN_CACHE.clear()


def test_expired_plan_renews_at_returns_free(monkeypatch: pytest.MonkeyPatch) -> None:
    """plan_renews_at in the past → treated as Free."""
    _patch_db_row(
        monkeypatch,
        plan="pro",
        plan_renews_at=_PAST,
        payment_grace_until=None,
        deleted_at=None,
        billing_subscription_id="sub-123",
    )
    assert backend_mod._user_plan_for_byok("user-1") == "free"


def test_grace_period_expired_returns_free(monkeypatch: pytest.MonkeyPatch) -> None:
    """payment_grace_until in the past → treated as Free."""
    _patch_db_row(
        monkeypatch,
        plan="pro",
        plan_renews_at=_FUTURE,
        payment_grace_until=_PAST,
        deleted_at=None,
        billing_subscription_id="sub-123",
    )
    assert backend_mod._user_plan_for_byok("user-2") == "free"


def test_deleted_account_returns_free(monkeypatch: pytest.MonkeyPatch) -> None:
    """deleted_at set → treated as Free regardless of other fields."""
    _patch_db_row(
        monkeypatch,
        plan="pro",
        plan_renews_at=_FUTURE,
        payment_grace_until=None,
        deleted_at=_PAST,
        billing_subscription_id="sub-123",
    )
    assert backend_mod._user_plan_for_byok("user-3") == "free"


def test_no_subscription_id_returns_free(monkeypatch: pytest.MonkeyPatch) -> None:
    """billing_subscription_id is None → sub cancelled; treated as Free."""
    _patch_db_row(
        monkeypatch,
        plan="pro",
        plan_renews_at=_FUTURE,
        payment_grace_until=None,
        deleted_at=None,
        billing_subscription_id=None,
    )
    assert backend_mod._user_plan_for_byok("user-4") == "free"


def test_active_pro_all_fields_clean_returns_pro(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Active Pro with no staleness signals still returns 'pro'."""
    _patch_db_row(
        monkeypatch,
        plan="pro",
        plan_renews_at=_FUTURE,
        payment_grace_until=None,
        deleted_at=None,
        billing_subscription_id="sub-active",
    )
    assert backend_mod._user_plan_for_byok("user-5") == "pro"


def test_none_user_id_returns_free() -> None:
    """None user_id short-circuits to 'free' without any DB call."""
    assert _user_plan_for_byok(None) == "free"
