"""MT-803 follow-up — per-plan donor-reuse policy table.

The donor-reuse short-circuit in ``core.scoring.per_user.score_and_persist``
used to be gated on ``plan == 'pro'`` only, which meant Free + Plus
users always paid for the LLM even when an audit-clean donor was
sitting in ``job_scores`` waiting to be copied. MT-803 follow-up
introduces :func:`core.scoring.per_user.reuse_policy` so the decision
becomes a pure function of ``(plan, has_byok, is_admin)``.

These tests pin the policy table cell-by-cell so regressions in the
billing logic surface as a failed assertion instead of a silent
spend regression on Dana's 6,500-job backlog. They also exercise
the env kill-switch (``HIREEX_REUSE_FORCE_DISABLE``) and the random
shadow-rate sampling contract.
"""

from __future__ import annotations

import random

import pytest

from core.scoring.per_user import ReusePolicy, reuse_policy

# ---------------------------------------------------------------------------
# Per-plan policy cells — the canonical table from the docstring.
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_force_disable_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ensure the kill-switch is unset for every test.

    Tests that exercise the env override re-set it explicitly. The
    fixture clears any operator-side env leakage so the policy table
    starts from the documented defaults.
    """
    monkeypatch.delenv("HIREEX_REUSE_FORCE_DISABLE", raising=False)


def test_policy_returns_dataclass_shape() -> None:
    """The return type carries the documented two-field contract."""
    policy = reuse_policy("free", has_byok=False, is_admin=False)
    assert isinstance(policy, ReusePolicy)
    # Frozen dataclass → attribute access only, no mutation.
    assert hasattr(policy, "allow_reuse")
    assert hasattr(policy, "shadow_rate")
    assert isinstance(policy.allow_reuse, bool)
    assert isinstance(policy.shadow_rate, float)
    with pytest.raises((AttributeError, TypeError)):
        policy.allow_reuse = False  # type: ignore[misc]


def test_free_plan_always_reuses_with_zero_shadow() -> None:
    """Free → cost-savings-first; reuse on, no shadow tax."""
    policy = reuse_policy("free", has_byok=False, is_admin=False)
    assert policy.allow_reuse is True
    assert policy.shadow_rate == 0.0


def test_plus_plan_reuses_with_5pct_shadow() -> None:
    """Plus → reuse, but recheck 5% of donor decisions to catch drift."""
    policy = reuse_policy("plus", has_byok=False, is_admin=False)
    assert policy.allow_reuse is True
    assert policy.shadow_rate == pytest.approx(0.05)


def test_pro_plan_reuses_no_shadow() -> None:
    """Pro (no BYOK) → reuse always live, no shadow tax."""
    policy = reuse_policy("pro", has_byok=False, is_admin=False)
    assert policy.allow_reuse is True
    assert policy.shadow_rate == 0.0


def test_pro_plan_with_byok_forces_llm_path() -> None:
    """Pro + BYOK paid for the LLM specifically — honour their intent."""
    policy = reuse_policy("pro", has_byok=True, is_admin=False)
    assert policy.allow_reuse is False
    assert policy.shadow_rate == 0.0


def test_admin_forces_llm_path_regardless_of_plan() -> None:
    """Admins always exercise the live model for debug visibility."""
    for plan in ("free", "plus", "pro"):
        policy = reuse_policy(plan, has_byok=False, is_admin=True)
        assert policy.allow_reuse is False, (
            f"admin on plan={plan!r} must force the LLM path"
        )
        assert policy.shadow_rate == 0.0


def test_admin_overrides_byok_flag() -> None:
    """``is_admin=True`` short-circuits ahead of the BYOK branch.

    The pre-amble check in :func:`reuse_policy` honours ``is_admin``
    first so a Pro user who is also flagged as admin still falls
    through to the LLM path (with no shadow tax). This pins the
    branch ordering in case a future refactor swaps the conditionals.
    """
    policy = reuse_policy("pro", has_byok=True, is_admin=True)
    assert policy.allow_reuse is False
    assert policy.shadow_rate == 0.0


def test_unknown_plan_slug_falls_through_to_free_semantics() -> None:
    """Unknown plan strings get Free's cost-savings-first defaults."""
    policy = reuse_policy("enterprise-2025", has_byok=False, is_admin=False)
    assert policy.allow_reuse is True
    assert policy.shadow_rate == 0.0


def test_empty_plan_slug_falls_through_to_free_semantics() -> None:
    """Empty / None-shaped plan defaults to Free safely."""
    policy = reuse_policy("", has_byok=False, is_admin=False)
    assert policy.allow_reuse is True
    assert policy.shadow_rate == 0.0


def test_plan_slug_is_case_insensitive() -> None:
    """``PRO`` / ``Pro`` / ``pro`` all hit the same branch."""
    for variant in ("PRO", "Pro", "pro", "  pro  "):
        policy = reuse_policy(variant, has_byok=False, is_admin=False)
        assert policy.allow_reuse is True, f"variant {variant!r} regressed"
        assert policy.shadow_rate == 0.0


def test_byok_flag_only_matters_on_pro_plan() -> None:
    """Free + BYOK and Plus + BYOK still get their plan's reuse policy.

    BYOK is contractually Pro-only upstream (see
    ``core.llm.backends.openrouter``); this test pins the policy fn's
    behaviour anyway so a future widening of BYOK doesn't accidentally
    flip Plus / Free into the no-reuse cell.
    """
    free_policy = reuse_policy("free", has_byok=True, is_admin=False)
    assert free_policy.allow_reuse is True
    assert free_policy.shadow_rate == 0.0
    plus_policy = reuse_policy("plus", has_byok=True, is_admin=False)
    assert plus_policy.allow_reuse is True
    assert plus_policy.shadow_rate == pytest.approx(0.05)


# ---------------------------------------------------------------------------
# Env kill-switch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("truthy", ["true", "TRUE", "1", "yes", "on", "y", "t"])
def test_force_disable_env_overrides_every_plan(
    monkeypatch: pytest.MonkeyPatch,
    truthy: str,
) -> None:
    """``HIREEX_REUSE_FORCE_DISABLE=true`` neutralises reuse for everyone."""
    monkeypatch.setenv("HIREEX_REUSE_FORCE_DISABLE", truthy)
    for plan, byok, admin in (
        ("free", False, False),
        ("plus", False, False),
        ("pro", False, False),
        ("pro", True, False),
        ("free", False, True),
    ):
        policy = reuse_policy(plan, has_byok=byok, is_admin=admin)
        assert policy.allow_reuse is False, (
            f"force_disable did not gate plan={plan!r} byok={byok} admin={admin}"
        )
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
    policy = reuse_policy("free", has_byok=False, is_admin=False)
    assert policy.allow_reuse is True


# ---------------------------------------------------------------------------
# Shadow-rate Bernoulli sampling — the call-site contract
# ---------------------------------------------------------------------------


def test_plus_shadow_rate_bernoulli_distribution_is_close_to_5pct() -> None:
    """Sample ``random.random() < shadow_rate`` 10000 times for Plus.

    Asserts the empirical hit rate sits in the ``[3.5%, 6.5%]`` band so
    the call-site's planned ``random.random() < shadow_rate`` invocation
    pattern actually yields the documented sampling rate. Wider bands
    would let a regression that off-by-tens silently slip through.
    """
    policy = reuse_policy("plus", has_byok=False, is_admin=False)
    rng = random.Random(0xC0FFEE)
    n = 10_000
    hits = sum(1 for _ in range(n) if rng.random() < policy.shadow_rate)
    rate = hits / n
    assert 0.035 <= rate <= 0.065, (
        f"Plus shadow-rate sampling drifted: hit rate={rate:.4f}"
    )


def test_free_and_pro_shadow_rate_zero_never_samples() -> None:
    """``shadow_rate=0.0`` means ``random.random() < 0.0`` is always False."""
    rng = random.Random(0xDEADBEEF)
    for policy in (
        reuse_policy("free", has_byok=False, is_admin=False),
        reuse_policy("pro", has_byok=False, is_admin=False),
    ):
        assert policy.shadow_rate == 0.0
        for _ in range(1000):
            assert (rng.random() < policy.shadow_rate) is False
