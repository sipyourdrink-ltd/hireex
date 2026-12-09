"""MT-803 follow-up — per-plan reuse short-circuit integration tests.

The MT-802 audit-gate work shipped a ``plan == 'pro'`` only
short-circuit, which silently kept Free + Plus users on the LLM path
even when an audit-clean donor was sitting in ``job_scores``. The
follow-up wires :func:`core.scoring.per_user.reuse_policy` into the
call-site so the decision is per-plan.

These tests assert the call-site contract end-to-end:

* Free user with a seeded audit row + donor → LLM is NOT called.
* Plus user with a donor → reuse path lands; the 5% shadow re-check
  is exercised when the RNG is patched.
* Pro+BYOK → LLM IS called (intent-honour branch).
* Admin → LLM IS called (debug-visibility branch).
* ``HIREEX_REUSE_FORCE_DISABLE=true`` → LLM IS called for every plan.

The session is the same in-memory stub as
``tests/integration/test_donor_agreement_gate.py`` so the suite stays
runnable without Postgres.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from core.scoring.per_user import ScorePayload, score_and_persist
from core.scoring.reuse import DonorMatch

# ---------------------------------------------------------------------------
# Stub helpers
# ---------------------------------------------------------------------------


def _donor_match() -> DonorMatch:
    """Canonical donor-match shape used across the cases."""
    return DonorMatch(
        donor_user_id=UUID("00000000-0000-0000-0000-000000000099"),
        similarity=0.97,
        donor_job_score_id=1,
    )


def _audit_clean_donor_score() -> dict[str, Any]:
    """A complete donor score row (post-MT-554 column set)."""
    return {
        "match_score": 90.0,
        "penalty_score": 5.0,
        "risk_score": 2.0,
        "friction_score": 8.0,
        "unified_score": 85.0,
        "role_fit": 9.5,
        "stack_match": 9.0,
        "ai_depth": 8.0,
        "salary_potential": 7.5,
        "growth": 7.0,
        "ai_model_version": "v1",
        "ai_model_reasoning": "Strong fit.",
        "tailoring_hint": "Highlight backend experience.",
    }


def _make_session_with_audit_rows(
    deltas: list[float],
    *,
    donor: DonorMatch | None,
    donor_score: dict[str, Any] | None,
) -> AsyncMock:
    """Stub session that returns scripted rows for the gate path.

    Mirrors ``tests/integration/test_donor_agreement_gate.py`` —
    ``execute`` returns the audit_health result first, then the
    load_donor_score mapping, then no-op upsert results.
    """
    session = AsyncMock()
    audit_result = MagicMock()
    audit_result.all.return_value = [(d,) for d in deltas]

    donor_score_result = MagicMock()
    donor_score_result.mappings.return_value.first.return_value = donor_score

    upsert_result = MagicMock()

    call_index = {"i": 0}

    async def _execute(stmt: Any, params: Any = None) -> Any:
        del stmt, params
        i = call_index["i"]
        call_index["i"] += 1
        if i == 0 and donor is not None:
            return audit_result
        if i == 1 and donor is not None and donor_score is not None:
            return donor_score_result
        return upsert_result

    session.execute = AsyncMock(side_effect=_execute)
    return session


def _patch_donor(
    monkeypatch: pytest.MonkeyPatch,
    donor: DonorMatch | None,
) -> None:
    """Replace the module-level ``find_donor`` with a fixed return."""
    monkeypatch.setattr(
        "core.scoring.per_user.find_donor",
        AsyncMock(return_value=donor),
    )


@pytest.fixture(autouse=True)
def _clear_force_disable_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reset the kill-switch between tests."""
    monkeypatch.delenv("HIREEX_REUSE_FORCE_DISABLE", raising=False)


# ---------------------------------------------------------------------------
# Free plan — Dana's case: every JD must short-circuit, never pay LLM.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_free_plan_with_audit_clean_donor_short_circuits_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Free + audit-clean donor → LLM is NOT called.

    This is the canonical regression test for the MT-802 finding:
    Dana was on Free and burned 6,500 LLM calls because the gate
    was hard-coded to ``plan == 'pro'``.
    """
    donor = _donor_match()
    _patch_donor(monkeypatch, donor)
    session = _make_session_with_audit_rows(
        [0.1] * 50,
        donor=donor,
        donor_score=_audit_clean_donor_score(),
    )

    llm_calls = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_calls["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    payload, origin = await score_and_persist(
        session,
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        job_id=42,
        plan="free",
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
    )

    assert llm_calls["n"] == 0, (
        "Free user with a viable donor must short-circuit. "
        "Pre-fix this asserted ==1 (LLM always ran for Free)."
    )
    assert origin.startswith("copied_from_user_")
    assert payload.unified_score == 85.0
    assert payload.match_score == 90.0


@pytest.mark.asyncio
async def test_free_plan_no_donor_falls_through_to_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Free + no donor → LLM runs (no donor pool yet)."""
    _patch_donor(monkeypatch, None)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=MagicMock())

    llm_calls = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_calls["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    _, origin = await score_and_persist(
        session,
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        job_id=42,
        plan="free",
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
    )

    assert llm_calls["n"] == 1
    assert origin == "llm"


# ---------------------------------------------------------------------------
# Plus plan — reuse with 5% shadow re-check sampling.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plus_plan_short_circuits_when_shadow_rng_misses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plus + RNG above shadow_rate → LLM is NOT called (95% of the time)."""
    donor = _donor_match()
    _patch_donor(monkeypatch, donor)
    session = _make_session_with_audit_rows(
        [0.1] * 50,
        donor=donor,
        donor_score=_audit_clean_donor_score(),
    )
    # Force RNG to miss the 5% sample window so the shadow recheck
    # never fires.
    monkeypatch.setattr("core.scoring.per_user.random.random", lambda: 0.99)

    llm_calls = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_calls["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    _, origin = await score_and_persist(
        session,
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        job_id=42,
        plan="plus",
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
    )

    assert llm_calls["n"] == 0, "Plus reuse path skipped LLM (RNG miss)."
    assert origin.startswith("copied_from_user_")


@pytest.mark.asyncio
async def test_plus_plan_runs_shadow_recheck_when_rng_hits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plus + RNG inside the 5% window → LLM runs as a drift re-check.

    The donor copy stays canonical; the LLM result lands as a
    ``score_reuse_audit`` row only.
    """
    donor = _donor_match()
    _patch_donor(monkeypatch, donor)
    session = _make_session_with_audit_rows(
        [0.1] * 50,
        donor=donor,
        donor_score=_audit_clean_donor_score(),
    )
    # Force the RNG to hit the sample window so the shadow recheck
    # fires every call.
    monkeypatch.setattr("core.scoring.per_user.random.random", lambda: 0.0)
    record_audit_spy = AsyncMock()
    monkeypatch.setattr(
        "core.scoring.per_user.record_audit",
        record_audit_spy,
    )

    llm_calls = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_calls["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    payload, origin = await score_and_persist(
        session,
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        job_id=42,
        plan="plus",
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
    )

    assert llm_calls["n"] == 1, "Plus shadow-recheck must invoke the LLM."
    # Donor copy is still canonical — origin reflects the donor, not 'llm'.
    assert origin.startswith("copied_from_user_")
    assert payload.unified_score == 85.0
    record_audit_spy.assert_awaited_once()


# ---------------------------------------------------------------------------
# Pro plan and Pro+BYOK
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pro_plan_short_circuits_no_shadow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pro (no BYOK) → reuse always, no shadow tax."""
    donor = _donor_match()
    _patch_donor(monkeypatch, donor)
    session = _make_session_with_audit_rows(
        [0.1] * 50,
        donor=donor,
        donor_score=_audit_clean_donor_score(),
    )

    llm_calls = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_calls["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    _, origin = await score_and_persist(
        session,
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        job_id=42,
        plan="pro",
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
    )

    assert llm_calls["n"] == 0
    assert origin.startswith("copied_from_user_")


@pytest.mark.asyncio
async def test_pro_with_byok_forces_llm_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pro + BYOK → LLM IS called (honour user intent)."""
    donor = _donor_match()
    _patch_donor(monkeypatch, donor)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=MagicMock())

    llm_calls = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_calls["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    _, origin = await score_and_persist(
        session,
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        job_id=42,
        plan="pro",
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
        has_byok=True,
        is_admin=False,
    )

    assert llm_calls["n"] == 1, (
        "Pro+BYOK must hit the LLM — they paid for the model "
        "specifically. Honouring intent is contractual."
    )
    assert origin == "llm"


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_forces_llm_path_even_on_pro(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``is_admin=True`` forces LLM path regardless of plan/BYOK.

    Admin debug runs need live LLM visibility; default behaviour here
    is to pass through to the LLM (coordinate with the admin-skip
    agent if a downstream policy says admins shouldn't score at all).
    """
    donor = _donor_match()
    _patch_donor(monkeypatch, donor)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=MagicMock())

    llm_calls = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_calls["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    _, origin = await score_and_persist(
        session,
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        job_id=42,
        plan="pro",
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
        has_byok=False,
        is_admin=True,
    )

    assert llm_calls["n"] == 1
    assert origin == "llm"


# ---------------------------------------------------------------------------
# Env kill-switch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_force_disable_env_routes_every_plan_to_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``HIREEX_REUSE_FORCE_DISABLE=true`` → LLM path even for Free."""
    monkeypatch.setenv("HIREEX_REUSE_FORCE_DISABLE", "true")
    donor = _donor_match()
    _patch_donor(monkeypatch, donor)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=MagicMock())

    llm_calls = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_calls["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    _, origin = await score_and_persist(
        session,
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        job_id=42,
        plan="free",
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
    )

    assert llm_calls["n"] == 1, (
        "Force-disable kill-switch must route every plan to the LLM."
    )
    assert origin == "llm"
