"""MT-28 (L4) — runtime LLM call sites thread ``user_id`` into the OR backend.

Companion to :mod:`tests.unit.test_flows_score_attribution` for the
non-flow runtime call sites listed in MT-28's reproducer §1:

* :mod:`core.runners.agent_runner._build_coordinator` — the per-user
  agent tick. Backend feeds every probe (boot_decomposition,
  classify_signal, relevance_gate, extract_custom_html).
* :func:`core.profile.archetype_classifier.classify_archetype` — the
  onboarding wizard's archetype LLM call.
* :func:`core.eval.runner.run_eval` — admin-only eval harness; today's
  spend bound is the admin defaults, but the structural attribution
  must still land for forward-compat.

Pre-fix every site built ``OpenRouterBackend(settings)`` with no actor
so the ctor fell through to ``load_user_settings()`` (admin defaults).
That bypassed the per-user OR sub-key (L4 cap) on every wire call and
billed the master key with zero attribution. We assert at the ctor
seam: capture the kwargs, compare ``user_id`` against the actor passed
into the call.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest


class _AbortAfterCtor(RuntimeError):
    """Sentinel raised by the backend stub so the host call exits early."""


def _capturing_backend(captured: dict[str, Any]) -> type:
    """Return a stub class that records ``user_id`` then aborts."""

    class _Stub:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            captured["user_id"] = kwargs.get("user_id")
            raise _AbortAfterCtor("captured")

    return _Stub


@pytest.mark.asyncio
async def test_archetype_classifier_threads_user_id_when_owned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``classify_archetype(user_id=…)`` lands ``user_id`` on the OR ctor.

    Pre-fix the ctor saw only ``settings`` — admin defaults rode every
    wizard step. Post-fix the resolved actor (param or default) reaches
    the backend.
    """
    from core.profile import archetype_classifier as ac

    captured: dict[str, Any] = {}
    monkeypatch.setattr(ac, "OpenRouterBackend", _capturing_backend(captured))

    with pytest.raises(_AbortAfterCtor):
        await ac.classify_archetype(
            "engineer with backend python experience",
            user_id="alice@example.com",
        )

    assert captured.get("user_id") == "alice@example.com"


@pytest.mark.asyncio
async def test_archetype_classifier_falls_back_to_default_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No ``user_id`` arg → admin default still threads through, never None."""
    from core.profile import archetype_classifier as ac

    captured: dict[str, Any] = {}
    monkeypatch.setattr(ac, "OpenRouterBackend", _capturing_backend(captured))
    monkeypatch.setattr(ac, "_default_user_id", lambda: "admin@example.com")

    with pytest.raises(_AbortAfterCtor):
        await ac.classify_archetype("python engineer")

    assert captured.get("user_id") == "admin@example.com"
    assert captured["user_id"] is not None


def test_eval_runner_threads_user_id_into_ctor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``run_eval`` should construct the backend with the resolved actor.

    The eval surface is admin-only today, but the structural L4 hole
    (``OpenRouterBackend(s)`` without ``user_id``) lets a future caller
    silently route admin's per-user cap. Inspect the source for the
    attribution kwarg so the regression is caught even when the call
    is never executed in this test run.
    """
    from pathlib import Path

    src = Path("core/eval/runner.py").read_text(encoding="utf-8")
    # The fixed ctor must pass ``user_id=`` — assert by source text so
    # the test stays cheap (no DB / no httpx) and survives import-time
    # surprises (eval pulls Prefect bits behind a try/except).
    assert "OpenRouterBackend(s, user_id=" in src, (
        "core.eval.runner must construct OpenRouterBackend with "
        "user_id=user (MT-28 L4) so the per-user sub-key applies."
    )


def test_agent_runner_threads_user_id_into_ctor() -> None:
    """``_build_coordinator`` must pass ``user_id=str(user_id)`` to the ctor.

    Source-level assertion: the function is import-heavy (pulls
    :mod:`core.agents.coordinator` which transitively touches DB engine
    + Redis), so a runtime ctor capture is not worth the fixture
    weight. The presence of ``user_id=`` in the construction line is a
    sufficient regression guard for the attribution invariant.
    """
    from pathlib import Path

    src = Path("core/runners/agent_runner.py").read_text(encoding="utf-8")
    # Locate the coordinator-building section and check the ctor line.
    needle = "OpenRouterBackend(settings=settings, user_id="
    assert needle in src, (
        "core.runners.agent_runner._build_coordinator must construct "
        "OpenRouterBackend with user_id= (MT-28 L4) so every probe "
        "billing routes through the per-tenant sub-key."
    )


@pytest.mark.parametrize(
    ("module_path", "needle"),
    [
        # MT-28 §1 — every non-flow runtime call site that owns a fresh
        # backend MUST tag ``user_id``. Source-level checks keep the
        # regression guard cheap; the contract is a one-liner per site.
        (
            "core/runners/agent_runner.py",
            "OpenRouterBackend(settings=settings, user_id=",
        ),
        (
            "core/profile/archetype_classifier.py",
            "user_id=actor",
        ),
        (
            "core/eval/runner.py",
            "OpenRouterBackend(s, user_id=",
        ),
        # MT-561 already landed on flows/score; keep its invariant adjacent
        # to ours so a future refactor cannot drop the kwarg silently.
        (
            "flows/score.py",
            "OpenRouterBackend(settings, user_id=",
        ),
        # MT-111 / MT-512: prefilter ctor; user_id rides via kwarg. The
        # filter classifies on the cache-cold path so unscoped backends
        # would tail-bill the master key on every cold prefilter.
        (
            "core/filters/llm_prefilter.py",
            "user_id=self._user_id",
        ),
        # MT-90: auto-profile route — user resume → profile JSON. Per-call
        # backend ctor inside the route body.
        (
            "api/routes/auto_profile.py",
            "user_id=current_user.id",
        ),
        # MT-90: settings generator route — wizard re-draft surface.
        (
            "api/routes/settings.py",
            "user_id=user_id",
        ),
    ],
)
def test_runtime_llm_call_sites_thread_user_id(
    module_path: str,
    needle: str,
) -> None:
    """Every non-flow runtime LLM call site tags ``user_id`` on the OR ctor.

    The attribution invariant is one line of source per call site
    (the backend ctor call must carry ``user_id=…``). Validating at the
    source layer keeps the test cheap, avoids dragging Redis / OR /
    Prefect into the unit suite, and surfaces the regression as a
    grep-able line diff.
    """
    from pathlib import Path

    src = Path(module_path).read_text(encoding="utf-8")
    assert needle in src, (
        f"{module_path}: missing MT-28 L4 attribution kwarg "
        f"({needle!r}). Every runtime LLM ctor must pass user_id so "
        "the per-user OR sub-key cap applies and audit attribution "
        "lands on the right tenant."
    )


@pytest.mark.parametrize(
    ("module_path", "needle"),
    [
        # MT-28 / MT-230 (L3): every non-flow runtime LLM site MUST
        # debit the wallet via ``consume_for_completion`` after the
        # chain returns. Source-level guard so a future refactor cannot
        # drop the post-call billing seam without tripping the suite.
        # Each of the listed surfaces is a documented MT-28 §3 site.
        # ``flows/score.py`` is wired through ``score_and_persist_with_wallet``
        # (D2's wrapper) so we look for the wrapper import there instead
        # of the bare helper.
        (
            "core/profile/archetype_classifier.py",
            'kind="archetype_classifier"',
        ),
        (
            "api/routes/auto_profile.py",
            'kind="auto_profile"',
        ),
        (
            "api/routes/settings.py",
            'kind=f"settings_generate.{key}"',
        ),
        (
            "flows/score.py",
            "score_and_persist_with_wallet",
        ),
    ],
)
def test_runtime_llm_call_sites_debit_wallet(
    module_path: str,
    needle: str,
) -> None:
    """Every non-flow runtime LLM call site MUST debit via consume_for_completion.

    MT-28 / MT-230 (L3): the post-call wallet seam landed by this
    fix-wave keeps the cost-canary aggregate honest — every paid call
    surfaces in ``model_calls`` even when the OR sub-key (L4) is the
    last layer of defence. Source-level invariant so the regression
    guard is grep-able from a diff and does not require fixtures.
    """
    from pathlib import Path

    src = Path(module_path).read_text(encoding="utf-8")
    assert needle in src, (
        f"{module_path}: missing MT-28 L3 wallet seam ({needle!r}). "
        "Every runtime LLM call site outside the flow path must debit "
        "the actor's wallet via core.billing.wallet.consume_for_completion "
        "after the chain returns so model_calls audit + cost canary stay "
        "in lock-step with the wire spend."
    )


def test_consume_for_completion_handles_unknown_model_slug(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``consume_for_completion`` swallows ``PricingError`` so callers don't 500.

    OR auto-routing aliases (``openrouter/auto`` etc.) and synthetic
    test fixtures emit slugs the catalog does not know. The post-call
    wrapper must log + skip so the user request still succeeds — the
    cost canary surfaces the master-key spend separately.
    """
    import asyncio
    from unittest.mock import AsyncMock

    from core.billing import wallet as wallet_mod

    captured_warning: dict[str, str] = {}

    def _capture_warning(msg: str, *args: object, **_: object) -> None:
        captured_warning["msg"] = msg % args if args else msg

    monkeypatch.setattr(wallet_mod.logger, "warning", _capture_warning)

    async def _raise_pricing(*_: object, **__: object) -> None:
        raise wallet_mod.PricingError("Unknown model slug: 'fake/model'")

    monkeypatch.setattr(
        wallet_mod,
        "consume_call",
        AsyncMock(
            side_effect=wallet_mod.PricingError("Unknown model slug: 'fake/model'"),
        ),
    )

    receipt = asyncio.run(
        wallet_mod.consume_for_completion(
            session=AsyncMock(),
            user_id=uuid4(),
            kind="archetype_classifier",
            model_used="fake/model:free",
            completion_tokens=42,
        ),
    )

    assert receipt is None, "PricingError must surface as None, never raise"
    assert "unknown_model" in captured_warning.get("msg", ""), (
        "consume_for_completion must log the unknown-slug branch so the "
        "cost canary can grep it"
    )


def test_consume_for_completion_logs_critical_on_plan_escape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plan-gate escapes after the LLM returned must trip CRITICAL log.

    If the wire actually answered for a Free × paid call, layers L1-L4
    have all been bypassed. The wrapper must log CRITICAL (not WARN)
    so the operator pages on it; the request itself still completes
    because the LLM already paid.
    """
    import asyncio
    from unittest.mock import AsyncMock

    from core.billing import wallet as wallet_mod

    captured: dict[str, str] = {}

    def _capture_critical(msg: str, *args: object, **_: object) -> None:
        captured["msg"] = msg % args if args else msg

    monkeypatch.setattr(wallet_mod.logger, "critical", _capture_critical)
    monkeypatch.setattr(
        wallet_mod,
        "consume_call",
        AsyncMock(
            side_effect=wallet_mod.PlanGated("plan=free below tier_min=plus"),
        ),
    )

    receipt = asyncio.run(
        wallet_mod.consume_for_completion(
            session=AsyncMock(),
            user_id=uuid4(),
            kind="auto_profile",
            model_used="anthropic/claude-haiku-4.5",
        ),
    )
    assert receipt is None, "Plan escape must surface as None"
    assert "plan_escape" in captured.get("msg", ""), (
        "PlanGated post-call must trip the CRITICAL plan_escape log"
    )


def test_or_backend_warns_on_missing_user_id() -> None:
    """``OpenRouterBackend`` keeps the structlog tripwire for unscoped sites.

    Defence-in-depth: even if a future call site forgets ``user_id``,
    the ctor logs ``openrouter.user_id_missing`` (MT-111) so the cost
    canary's grep + the dashboard's structured-log surface can flag the
    drift instead of silently billing admin.
    """
    from pathlib import Path

    src = Path("core/llm/backends/openrouter.py").read_text(encoding="utf-8")
    assert '"openrouter.user_id_missing"' in src, (
        "OpenRouterBackend must keep the unscoped-ctor structlog "
        "tripwire (MT-111) so accidental drops of user_id stay "
        "observable in production."
    )
