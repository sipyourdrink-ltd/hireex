"""MT-895: 429 on a free tier must NOT escalate to a paid fallback.

Pre-fix the OpenRouter backend's tier-walker accepted any
``httpx.HTTPStatusError`` (including 429) as a free-fall-through
trigger. When the free user's resolved ``model_fallback`` happened to
be a paid slug (operator override / empty free pool / stale user
settings), a single rate-limit response on the free default rolled
straight onto the paid fallback and burned the master OR key.

The fix lives in ``flows.score._block_free_plan_paid_fallback``: for
free-plan users, if ``backend._fallback`` is not a free catalog entry,
pin it to ``backend._default`` so the worst case is "same-tier retry"
or ``AllTiersExhausted`` — never a silent paid call.

Coverage:

* ``test_paid_fallback_repinned_for_free_plan`` — paid fallback flips
  to the free default and a WARNING line lands.
* ``test_free_fallback_left_alone`` — already-free fallback is
  untouched.
* ``test_unknown_fallback_treated_as_paid`` — unknown catalog slug
  fails closed (pinned to default).
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from flows.score import _block_free_plan_paid_fallback


def _make_fake_backend(default: str, fallback: str) -> SimpleNamespace:
    """Return a minimal duck-type with the two attrs the helper touches."""
    return SimpleNamespace(_default=default, _fallback=fallback)


def test_paid_fallback_repinned_for_free_plan(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A paid fallback on a free user must collapse onto the free default."""
    backend = _make_fake_backend(
        default="openai/gpt-oss-120b:free",
        fallback="openai/gpt-5-mini",  # paid in catalog
    )
    log = logging.getLogger("test")
    caplog.set_level(logging.WARNING, logger="test")

    _block_free_plan_paid_fallback(backend, log, user_id="alice@example.com")

    assert backend._fallback == backend._default == "openai/gpt-oss-120b:free", (
        "paid fallback must be repinned to the free default to block the "
        "MT-895 rate-limit-driven free→paid escalation"
    )
    warnings = [
        r
        for r in caplog.records
        if "free_plan_paid_fallback_blocked" in r.getMessage()
    ]
    assert warnings, (
        f"Expected WARNING line; got {[r.getMessage() for r in caplog.records]}"
    )


def test_free_fallback_left_alone() -> None:
    """An already-free fallback must not be mutated (no false-positive)."""
    backend = _make_fake_backend(
        default="openai/gpt-oss-120b:free",
        fallback="inclusionai/ling-2.6-flash:free",
    )
    log = logging.getLogger("test")
    _block_free_plan_paid_fallback(backend, log, user_id="alice@example.com")
    assert backend._fallback == "inclusionai/ling-2.6-flash:free"
    assert backend._default == "openai/gpt-oss-120b:free"


def test_unknown_fallback_treated_as_paid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unknown catalog slug must fail-closed (= pinned to default).

    The catalog lookup raises ``PricingError`` for any slug that is not
    in :data:`core.billing.pricing.CATALOG`. The guard treats that as
    paid — a missing entry is a bigger red flag than a missing free
    pool row, and we want money-paths to fail closed.
    """
    backend = _make_fake_backend(
        default="openai/gpt-oss-120b:free",
        fallback="some/never-registered-model",
    )
    log = logging.getLogger("test")
    caplog.set_level(logging.WARNING, logger="test")

    _block_free_plan_paid_fallback(backend, log, user_id="alice@example.com")

    assert backend._fallback == backend._default
    warnings = [
        r
        for r in caplog.records
        if "free_plan_paid_fallback_blocked" in r.getMessage()
    ]
    assert warnings


def test_pricing_import_failure_pins_fallback(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A pricing-module import error must still fail closed, not crash the flow."""
    import builtins

    real_import = builtins.__import__

    def _boom_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "core.billing.pricing":
            raise ModuleNotFoundError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _boom_import)
    backend = _make_fake_backend(
        default="openai/gpt-oss-120b:free",
        fallback="openai/gpt-5-mini",
    )
    log = logging.getLogger("test")
    caplog.set_level(logging.ERROR, logger="test")

    _block_free_plan_paid_fallback(backend, log, user_id="alice@example.com")

    # Fail-closed: fallback collapses onto default even when the catalog
    # is unreachable, with an EXC log line for observability.
    assert backend._fallback == backend._default
