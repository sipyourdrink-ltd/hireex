"""MT-127 — donor-agreement gate around the live-mode short-circuit.

The reuse path runs the LLM in shadow mode (default) and writes a
``score_reuse_audit`` row capturing the LLM-vs-donor delta. Live
mode (``user_sim_shadow=False``) used to short-circuit to the donor
copy as soon as ``find_donor`` returned a hit. MT-127 adds two
additional gates:

* ``user_sim_min_audit_rows`` — refuse the short-circuit until the
  audit table has accumulated this many rows.
* ``user_sim_max_disagreement`` — refuse when the running mean
  |Δunified| over recent rows exceeds the cap.

These tests use a stub :class:`AsyncSession` so the assertions stay
deterministic without a Postgres fixture; the production gate runs
the same SQL as :func:`core.scoring.reuse.audit_health`.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.scoring.per_user import ScorePayload, score_and_persist
from core.scoring.reuse import DonorMatch

# ---------------------------------------------------------------------------
# Stub helpers
# ---------------------------------------------------------------------------


def _make_session_with_audit_rows(
    deltas: list[float],
    *,
    donor: DonorMatch | None,
    donor_score: dict[str, Any] | None,
) -> AsyncMock:
    """Build a stub session whose audit health reports ``deltas``.

    The ``score_and_persist`` flow consults
    :func:`core.scoring.reuse.find_donor` and
    :func:`core.scoring.reuse.audit_health`, then optionally
    :func:`core.scoring.reuse.load_donor_score` and finally executes
    the upsert. The stub returns predetermined rows for the audit
    query and a mappings result for the donor load; every other
    ``execute`` is a no-op.
    """
    session = AsyncMock()

    audit_result = MagicMock()
    audit_result.all.return_value = [(d,) for d in deltas]

    donor_score_result = MagicMock()
    donor_score_result.mappings.return_value.first.return_value = donor_score

    upsert_result = MagicMock()

    call_index = {"i": 0}
    pending = []
    if donor is not None:
        # First execute: audit_health SELECT.
        pending.append(audit_result)
        # Second execute: load_donor_score (only if gate opens).
    # Subsequent executes: upsert.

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


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_live_mode_blocks_on_insufficient_audit_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fewer audit rows than the gate → fall through to the LLM."""
    donor = DonorMatch(
        donor_user_id=__import__("uuid").UUID(
            "00000000-0000-0000-0000-000000000099",
        ),
        similarity=0.97,
        donor_job_score_id=1,
    )
    monkeypatch.setattr(
        "core.scoring.per_user.find_donor",
        AsyncMock(return_value=donor),
    )
    session = _make_session_with_audit_rows(
        [0.1, 0.2, 0.3],
        donor=donor,
        donor_score={"unified_score": 80.0},
    )

    llm_called = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_called["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    payload, origin = await score_and_persist(
        session,
        user_id=donor.donor_user_id,
        job_id=42,
        plan="pro",
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=1000,
        max_disagreement=None,
    )

    assert llm_called["n"] == 1, "LLM must run when audit rows are insufficient"
    assert origin == "llm"
    assert payload.match_score == 70


@pytest.mark.asyncio
async def test_live_mode_blocks_on_high_disagreement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Average |Δ| above the cap → fall through to the LLM."""
    donor = DonorMatch(
        donor_user_id=__import__("uuid").UUID(
            "00000000-0000-0000-0000-000000000099",
        ),
        similarity=0.97,
        donor_job_score_id=1,
    )
    monkeypatch.setattr(
        "core.scoring.per_user.find_donor",
        AsyncMock(return_value=donor),
    )
    # 2000 rows but mean disagreement = 5.0 → way above the 0.5 cap.
    session = _make_session_with_audit_rows(
        [5.0] * 2000,
        donor=donor,
        donor_score={"unified_score": 80.0},
    )

    llm_called = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_called["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    _, origin = await score_and_persist(
        session,
        user_id=donor.donor_user_id,
        job_id=42,
        plan="pro",
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=1000,
        max_disagreement=0.5,
    )

    assert llm_called["n"] == 1, "LLM must run when disagreement is high"
    assert origin == "llm"


@pytest.mark.asyncio
async def test_live_mode_short_circuits_when_gates_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sufficient rows + low disagreement → donor copy lands."""
    donor = DonorMatch(
        donor_user_id=__import__("uuid").UUID(
            "00000000-0000-0000-0000-000000000099",
        ),
        similarity=0.97,
        donor_job_score_id=1,
    )
    monkeypatch.setattr(
        "core.scoring.per_user.find_donor",
        AsyncMock(return_value=donor),
    )
    donor_score = {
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
    session = _make_session_with_audit_rows(
        [0.1] * 2000,
        donor=donor,
        donor_score=donor_score,
    )

    llm_called = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_called["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    payload, origin = await score_and_persist(
        session,
        user_id=donor.donor_user_id,
        job_id=42,
        plan="pro",
        threshold=0.95,
        shadow=False,
        llm_call=_llm,
        min_audit_rows=1000,
        max_disagreement=0.5,
    )

    assert llm_called["n"] == 0, "Short-circuit must skip the LLM"
    assert origin.startswith("copied_from_user_")
    assert payload.unified_score == 85.0


@pytest.mark.asyncio
async def test_shadow_mode_runs_llm_and_donor_copy_never_lands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default shadow mode keeps the LLM in the loop on every call."""
    donor = DonorMatch(
        donor_user_id=__import__("uuid").UUID(
            "00000000-0000-0000-0000-000000000099",
        ),
        similarity=0.97,
        donor_job_score_id=1,
    )
    monkeypatch.setattr(
        "core.scoring.per_user.find_donor",
        AsyncMock(return_value=donor),
    )
    monkeypatch.setattr(
        "core.scoring.per_user.load_donor_score",
        AsyncMock(return_value={"unified_score": 80.0}),
    )
    monkeypatch.setattr(
        "core.scoring.per_user.record_audit",
        AsyncMock(return_value=None),
    )
    session = AsyncMock()
    session.execute = AsyncMock(return_value=MagicMock())

    llm_called = {"n": 0}

    async def _llm() -> ScorePayload:
        llm_called["n"] += 1
        return ScorePayload(match_score=70, unified_score=65)

    _, origin = await score_and_persist(
        session,
        user_id=donor.donor_user_id,
        job_id=42,
        plan="pro",
        threshold=0.95,
        shadow=True,
        llm_call=_llm,
        min_audit_rows=1000,
        max_disagreement=0.5,
    )

    assert llm_called["n"] == 1
    assert origin == "llm"


def test_default_user_sim_threshold_is_0_95() -> None:
    """MT-127: re-anchor the default donor cosine floor to 0.95."""
    from core.config import ScoringSettings

    assert ScoringSettings().user_sim_threshold == 0.95


def test_default_audit_gate_knobs() -> None:
    """MT-802: live-mode opens at 20 audit rows for cold-start; the
    disagreement cap stays at the MT-127 0.5 default until we have
    signal that warrants tightening. Operators can bump the row gate
    via ``HIREEX_SCORE_REUSE_MIN_AUDIT_ROWS`` (or the legacy nested
    ``HIREEX_SCORING__USER_SIM_MIN_AUDIT_ROWS``)."""
    from core.config import ScoringSettings

    settings = ScoringSettings()
    assert settings.user_sim_min_audit_rows == 20
    assert settings.user_sim_max_disagreement == 0.5


def test_min_audit_rows_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """MT-802: ``HIREEX_SCORE_REUSE_MIN_AUDIT_ROWS`` overrides the default.

    The flat-prefix env var lets operators bump the gate without
    renaming any existing variables. We exercise both alias names so
    a future config refactor doesn't silently break either path.
    """
    from core.config import ScoringSettings

    monkeypatch.setenv("HIREEX_SCORE_REUSE_MIN_AUDIT_ROWS", "500")
    assert ScoringSettings().user_sim_min_audit_rows == 500
    monkeypatch.delenv("HIREEX_SCORE_REUSE_MIN_AUDIT_ROWS", raising=False)

    monkeypatch.setenv("HIREEX_SCORING__USER_SIM_MIN_AUDIT_ROWS", "750")
    assert ScoringSettings().user_sim_min_audit_rows == 750
