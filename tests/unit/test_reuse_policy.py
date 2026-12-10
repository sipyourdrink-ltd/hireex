"""Donor-reuse policy (:func:`core.scoring.per_user.reuse_policy`).

The policy is the same for every user: an audit-clean donor score is
reused and no shadow re-check is sampled. Two cases always run the
model instead: admin runs and the ``HIREEX_REUSE_FORCE_DISABLE`` kill
switch.

These tests pin that table so a regression surfaces as a failed
assertion instead of a silent change in model spend.
"""

from __future__ import annotations

import random

import pytest

from core.scoring.per_user import ReusePolicy, reuse_policy


@pytest.fixture(autouse=True)
def _clear_force_disable_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ensure the kill-switch is unset for every test.

    Tests that exercise the env override re-set it explicitly. The
    fixture clears any operator-side env leakage so the policy starts
    from the documented defaults.
    """
    monkeypatch.delenv("HIREEX_REUSE_FORCE_DISABLE", raising=False)


def test_policy_returns_dataclass_shape() -> None:
    """The return type carries the documented two-field contract."""
    policy = reuse_policy()
    assert isinstance(policy, ReusePolicy)
    # Frozen dataclass → attribute access only, no mutation.
    assert isinstance(policy.allow_reuse, bool)
    assert isinstance(policy.shadow_rate, float)
    with pytest.raises((AttributeError, TypeError)):
        policy.allow_reuse = False  # type: ignore[misc]


def test_default_policy_reuses_with_zero_shadow() -> None:
    """A regular user reuses donor scores with no shadow re-check."""
    policy = reuse_policy()
    assert policy.allow_reuse is True
    assert policy.shadow_rate == 0.0
    assert reuse_policy(is_admin=False) == policy


def test_admin_forces_llm_path() -> None:
    """Admins always exercise the live model for debug visibility."""
    policy = reuse_policy(is_admin=True)
    assert policy.allow_reuse is False
    assert policy.shadow_rate == 0.0


def test_policy_takes_no_positional_arguments() -> None:
    """The policy has no per-user input other than ``is_admin``."""
    with pytest.raises(TypeError):
        reuse_policy("pro")  # type: ignore[misc]
    with pytest.raises(TypeError):
        reuse_policy(plan="pro")  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# Env kill-switch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("truthy", ["true", "TRUE", "1", "yes", "on", "y", "t"])
def test_force_disable_env_overrides_everyone(
    monkeypatch: pytest.MonkeyPatch,
    truthy: str,
) -> None:
    """``HIREEX_REUSE_FORCE_DISABLE=true`` neutralises reuse for everyone."""
    monkeypatch.setenv("HIREEX_REUSE_FORCE_DISABLE", truthy)
    for admin in (False, True):
        policy = reuse_policy(is_admin=admin)
        assert policy.allow_reuse is False, f"force_disable did not gate admin={admin}"
        assert policy.shadow_rate == 0.0


@pytest.mark.parametrize("falsy", ["", "false", "0", "no", "off"])
def test_force_disable_falsy_values_keep_policy_active(
    monkeypatch: pytest.MonkeyPatch,
    falsy: str,
) -> None:
    """``HIREEX_REUSE_FORCE_DISABLE`` with a falsy value does NOT gate.

    Pins the narrow truthy parser — only the documented affirmative
    strings count, so a stray ``=0`` cannot silently turn the
    kill-switch on.
    """
    monkeypatch.setenv("HIREEX_REUSE_FORCE_DISABLE", falsy)
    policy = reuse_policy()
    assert policy.allow_reuse is True


# ---------------------------------------------------------------------------
# Shadow-rate sampling — the call-site contract
# ---------------------------------------------------------------------------


def test_zero_shadow_rate_never_samples() -> None:
    """``shadow_rate=0.0`` means ``random.random() < 0.0`` is always False."""
    rng = random.Random(0xDEADBEEF)
    policy = reuse_policy()
    assert policy.shadow_rate == 0.0
    for _ in range(1000):
        assert (rng.random() < policy.shadow_rate) is False
