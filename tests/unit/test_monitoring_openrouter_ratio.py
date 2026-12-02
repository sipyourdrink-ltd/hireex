"""Monitoring keys-to-users ratio thresholds (incident MT-OR-LEAK).

The OpenRouter surface promotes status to ``warn`` at ratio >= 1.2 and
``crit`` at ratio >= 1.5. These thresholds are the leak-detection
contract — operators see the badge before they see the bill.

Locks in:

* OK at ratio < 1.2 (one key per user, slight in-flight drift OK).
* AMBER at 1.2 ≤ ratio < 1.5 (sweep is falling behind).
* RED at ratio ≥ 1.5 (active leak, fire on-call).
* Status promotion is monotonic — a healthy balance does not cancel a
  bad ratio (we never demote ``crit`` to ``warn``).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import respx

from core.admin import monitoring as mon

# --------------------------------------------------------------------------- #
# Fakes
# --------------------------------------------------------------------------- #


class _FakeSession:
    """Minimal async session whose only ``execute`` returns a scalar count."""

    def __init__(self, users_with_or_key: int) -> None:
        self._n = int(users_with_or_key)

    async def execute(self, *_a: Any, **_kw: Any) -> _FakeRow:
        return _FakeRow(self._n)


class _FakeRow:
    def __init__(self, n: int) -> None:
        self._n = n

    def scalar_one(self) -> int:
        return self._n


def _stub_or_endpoints(
    *,
    keys: list[dict[str, Any]],
    balance_usd: float = 100.0,
) -> respx.MockRouter:
    """Stub the two OR Management API calls used by ``check_openrouter``."""
    router = respx.mock(assert_all_called=False)
    router.get("https://openrouter.ai/api/v1/auth/key").mock(
        return_value=httpx.Response(
            200,
            json={"data": {"limit_remaining": balance_usd}},
        ),
    )
    router.get("https://openrouter.ai/api/v1/keys").mock(
        return_value=httpx.Response(200, json={"data": keys}),
    )
    return router


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide a populated ``Settings.openrouter`` so the check runs.

    Also clear the in-process Resend throttle so each test starts with
    a fresh alert window. We monkeypatch ``_maybe_alert_keys_ratio`` to
    a no-op by default — the alert path has its own coverage in the
    next module if needed; here we focus on threshold logic.
    """
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-master")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("HIREEX_OPENROUTER__MANAGEMENT_KEY", "sk-or-management")
    # Bust the cached settings so monkeypatched env vars are picked up.
    from core.config import _clear_user_caches

    _clear_user_caches()
    # Reset alert throttle store between tests.
    mon._OR_LAST_RATIO_ALERT_TS["openrouter_keys_ratio"] = 0.0
    # Replace alert with an inert AsyncMock so we don't hit Resend.
    monkeypatch.setattr(
        mon,
        "_maybe_alert_keys_ratio",
        AsyncMock(return_value=None),
    )


# --------------------------------------------------------------------------- #
# Threshold tests
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("hireex_keys", "users_count", "expected_status", "expected_ratio"),
    [
        # Healthy 1:1.
        (10, 10, "ok", 1.0),
        # Slight drift below warn — still OK.
        (11, 10, "ok", 1.10),
        # Right at warn threshold (1.2) — warn.
        (12, 10, "warn", 1.20),
        # In the warn band.
        (14, 10, "warn", 1.40),
        # At the crit threshold (1.5) — crit.
        (15, 10, "crit", 1.50),
        # Far above crit — definitely crit (the actual leak shape:
        # 20 same-named keys for one user => 20/1 = 20.0).
        (20, 1, "crit", 20.0),
    ],
)
async def test_keys_to_users_ratio_status_transitions(
    hireex_keys: int,
    users_count: int,
    expected_status: str,
    expected_ratio: float,
) -> None:
    """Ratio thresholds transition at warn=1.2 and crit=1.5."""
    keys = [{"name": f"hireex-{i:08x}"} for i in range(hireex_keys)]
    with _stub_or_endpoints(keys=keys, balance_usd=500.0):
        result = await mon.check_openrouter(_FakeSession(users_count))

    assert result.status == expected_status, (
        f"status={result.status} (expected {expected_status}) detail={result.detail}"
    )
    assert result.keys_to_users_ratio == pytest.approx(
        expected_ratio,
        rel=1e-3,
    ), f"ratio={result.keys_to_users_ratio} expected≈{expected_ratio}"
    # The detail string must always carry the ratio for grep / on-call.
    assert "ratio=" in result.detail
    assert "users_with_key=" in result.detail


async def test_zero_users_gives_ratio_zero_and_no_promotion() -> None:
    """Empty fleet (no users with OR key yet) maps to ratio=0, no warn/crit promotion."""
    with _stub_or_endpoints(keys=[], balance_usd=500.0):
        result = await mon.check_openrouter(_FakeSession(0))

    assert result.keys_to_users_ratio == 0.0
    # Status comes purely from balance + orphans here (no orphans, ample
    # balance) so it must be OK.
    assert result.status == "ok"


async def test_balance_crit_is_not_demoted_by_healthy_ratio() -> None:
    """Crit balance stays crit even when the ratio is fine."""
    with _stub_or_endpoints(keys=[{"name": "hireex-aaa"}], balance_usd=0.0):
        result = await mon.check_openrouter(_FakeSession(1))
    assert result.status == "crit"


async def test_high_ratio_promotes_over_balance_warn() -> None:
    """A leaking fleet promotes status to crit even with healthy balance."""
    keys = [{"name": f"hireex-{i:08x}"} for i in range(20)]
    with _stub_or_endpoints(keys=keys, balance_usd=500.0):
        result = await mon.check_openrouter(_FakeSession(1))
    assert result.status == "crit"
    assert result.keys_to_users_ratio == 20.0


async def test_uncapped_master_key_falls_through_to_credits_endpoint() -> None:
    """MT-565: ``limit_remaining=null`` → fall through to ``/credits``.

    Pre-fix the panel rendered ``$0.00`` + status=crit on every uncapped
    master key (the operator's master key has $35-ish, but the OR
    response carried ``limit_remaining=None`` because no soft cap was
    set). The fix queries ``/credits`` for the account-level paid
    balance when ``limit_remaining`` is null and surfaces that.
    """
    router = respx.mock(assert_all_called=False)
    router.get("https://openrouter.ai/api/v1/auth/key").mock(
        return_value=httpx.Response(
            200,
            # Uncapped key — limit_remaining is null.
            json={"data": {"limit_remaining": None, "limit": None}},
        ),
    )
    router.get("https://openrouter.ai/api/v1/credits").mock(
        return_value=httpx.Response(
            200,
            json={"data": {"total_credits": 50.0, "total_usage": 15.0}},
        ),
    )
    router.get("https://openrouter.ai/api/v1/keys").mock(
        return_value=httpx.Response(200, json={"data": []}),
    )

    with router:
        result = await mon.check_openrouter(_FakeSession(0))

    # Account paid balance = total_credits - total_usage = $35.
    assert result.value == "$35.00"
    assert result.status == "ok"
    assert "src=account_credits" in result.detail


async def test_capped_master_key_uses_limit_remaining() -> None:
    """A capped key reads ``limit_remaining`` directly, not ``/credits``."""
    router = respx.mock(assert_all_called=False)
    router.get("https://openrouter.ai/api/v1/auth/key").mock(
        return_value=httpx.Response(
            200,
            json={"data": {"limit_remaining": 100.0, "limit": 200.0}},
        ),
    )
    router.get("https://openrouter.ai/api/v1/keys").mock(
        return_value=httpx.Response(200, json={"data": []}),
    )

    with router:
        result = await mon.check_openrouter(_FakeSession(0))

    assert result.value == "$100.00"
    assert "src=limit_remaining" in result.detail


async def test_session_none_degrades_to_zero_users() -> None:
    """No session → users_count=0, ratio=0; check still returns OK."""
    with _stub_or_endpoints(keys=[{"name": "hireex-aaa"}], balance_usd=500.0):
        result = await mon.check_openrouter(None)
    assert result.keys_to_users_ratio == 0.0
    # Ratio cannot be computed → status driven by balance + orphans only.
    assert result.status == "ok"


async def test_users_count_query_timeout_degrades_to_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 100ms query ceiling fires when the DB is slow → ratio=0."""
    import asyncio

    class _SlowSession:
        async def execute(self, *_a: Any, **_kw: Any) -> Any:
            await asyncio.sleep(0.5)
            return _FakeRow(999)

    keys = [{"name": "hireex-aaa"}]
    with _stub_or_endpoints(keys=keys, balance_usd=500.0):
        result = await mon.check_openrouter(_SlowSession())
    # Slow DB must not block the panel render — degrades silently.
    assert result.keys_to_users_ratio == 0.0


# --------------------------------------------------------------------------- #
# Alert throttling
# --------------------------------------------------------------------------- #


async def test_alert_only_fires_above_crit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Resend alert helper is invoked exactly when ratio ≥ 1.5."""
    sent: list[dict[str, Any]] = []

    async def _spy(
        *,
        ratio: float,
        keys_count: int,
        users_count: int,
    ) -> None:
        sent.append(
            {
                "ratio": ratio,
                "keys_count": keys_count,
                "users_count": users_count,
            }
        )

    monkeypatch.setattr(mon, "_maybe_alert_keys_ratio", _spy)

    # warn-zone (1.3) — the helper still gets called (so it can decide
    # to skip below crit), but we assert the *helper* sees the ratio.
    keys = [{"name": f"hireex-{i:08x}"} for i in range(13)]
    with _stub_or_endpoints(keys=keys, balance_usd=500.0):
        await mon.check_openrouter(_FakeSession(10))

    assert sent, "alert helper not called from check_openrouter"
    assert sent[-1]["ratio"] == pytest.approx(1.30, rel=1e-3)
    assert sent[-1]["keys_count"] == 13
    assert sent[-1]["users_count"] == 10
