"""Reuse short-circuit at the ``score_and_persist`` call site.

:func:`core.scoring.per_user.reuse_policy` is the same for every user:
an audit-clean donor score is copied instead of running the model. The
exceptions are admin runs and the ``HIREEX_REUSE_FORCE_DISABLE`` kill
switch, which always run the model.

These tests assert the call-site contract:

* user with a seeded audit row + donor → LLM is NOT called;
* user with no donor → LLM IS called;
* admin → LLM IS called;
* ``HIREEX_REUSE_FORCE_DISABLE=true`` → LLM IS called.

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

_USER_ID = UUID("00000000-0000-0000-0000-000000000001")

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
# Regular user
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_clean_donor_short_circuits_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Audit-clean donor → LLM is NOT called and the donor score is copied."""
    donor = _donor_match()
    _patch_donor(monkeypatch, donor)
    session = _make_session_with_audit_rows(
        [0.1] * 50,
        donor=donor,
        donor_score=_audit_clean_donor_score(),
    )
    # The policy has no shadow re-check, so the RNG must not matter.
    monkeypatch.setattr("core.scoring.per_user.random.random", lambda: 0.0)

    llm_calls = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_calls["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    payload, origin = await score_and_persist(
        session,
        user_id=_USER_ID,
        job_id=42,
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
    )

    assert llm_calls["n"] == 0, "A user with a viable donor must short-circuit."
    assert origin.startswith("copied_from_user_")
    assert payload.unified_score == 85.0
    assert payload.match_score == 90.0


@pytest.mark.asyncio
async def test_no_donor_falls_through_to_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No donor → LLM runs (no donor pool yet)."""
    _patch_donor(monkeypatch, None)
    session = AsyncMock()
    session.execute = AsyncMock(return_value=MagicMock())

    llm_calls = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_calls["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    _, origin = await score_and_persist(
        session,
        user_id=_USER_ID,
        job_id=42,
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
    )

    assert llm_calls["n"] == 1
    assert origin == "llm"


# ---------------------------------------------------------------------------
# Admin
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_admin_forces_llm_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``is_admin=True`` forces the LLM path even with a donor available.

    Admin debug runs need live LLM visibility.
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
        user_id=_USER_ID,
        job_id=42,
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
        is_admin=True,
    )

    assert llm_calls["n"] == 1
    assert origin == "llm"


# ---------------------------------------------------------------------------
# Env kill-switch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_force_disable_env_routes_to_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``HIREEX_REUSE_FORCE_DISABLE=true`` → LLM path for a regular user."""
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
        user_id=_USER_ID,
        job_id=42,
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=20,
        max_disagreement=0.5,
    )

    assert llm_calls["n"] == 1, "The kill switch must route scoring to the LLM."
    assert origin == "llm"
