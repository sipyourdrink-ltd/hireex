"""Unit tests for the cross-user score-reuse path (MT-07).

Three test groups:

* :func:`build_profile_text` — deterministic, contract-stable output
  shape so changing the field order is a forcing function for a
  re-embed migration.
* :func:`find_donor` SQL invariants — the query is built once and the
  test exercises the rendered SQL against a fake :class:`AsyncSession`
  whose ``execute`` accepts the bound parameters and returns scripted
  rows. Catches drift on the ``threshold`` / ``user_id`` / ``job_id``
  bindings without standing up Postgres.
* :func:`score_and_persist` shadow / live mode branching — the wrapper
  is exercised against a fake session + a stub LLM call; we verify the
  three matrix cells (shadow with donor, live Pro with donor, live
  free with donor) light up the expected code paths.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from core.profile import CandidateProfile
from core.scoring.per_user import ScorePayload, score_and_persist
from core.scoring.reuse import (
    DonorMatch,
    build_profile_text,
    find_donor,
)

# ---------------------------------------------------------------------------
# build_profile_text
# ---------------------------------------------------------------------------


def _profile_with(**kwargs: Any) -> CandidateProfile:
    """Return a populated :class:`CandidateProfile` for embedding tests."""
    profile = CandidateProfile()
    cp = profile.candidateProfile
    cp.target_roles = kwargs.get("target_roles", ["Senior AI Engineer"])
    cp.identity = kwargs.get("identity", "AI engineer, EU remote")
    profile.core.tools = kwargs.get("core_tools", ["Python", "FastAPI"])
    profile.secondary.tools = kwargs.get("secondary_tools", ["Go"])
    profile.domain_focus.primary = kwargs.get(
        "primary_domains",
        ["llm", "agents"],
    )
    profile.constraints.geography.preferred = kwargs.get("preferred_geo", "remote-EMEA")
    profile.constraints.geography.primary_regions = kwargs.get(
        "primary_regions",
        ["EMEA", "UK"],
    )
    profile.constraints.preferred_work_modes = kwargs.get(
        "work_modes",
        ["remote"],
    )
    return profile


def test_build_profile_text_is_stable_and_lists_locked_keys() -> None:
    """Output starts with ``role:`` and includes every locked-in key.

    The order is the public contract — changing it requires re-embedding
    every existing user. The assertion here is a forcing function.
    """
    text_ = build_profile_text(_profile_with())
    # Lock the leading line — first thing the embedder sees.
    assert text_.startswith("role: Senior AI Engineer")
    # Every locked-in key appears, in the agreed order.
    expected_order = [
        "role:",
        "secondary_roles:",
        "stack:",
        "secondary_stack:",
        "sectors:",
        "location:",
        "work_mode:",
        "identity:",
    ]
    last = -1
    for key in expected_order:
        idx = text_.find(key)
        assert idx > last, f"{key!r} missing or out of order"
        last = idx


def test_build_profile_text_handles_empty_profile_without_crashing() -> None:
    """An empty :class:`CandidateProfile` still produces a valid string.

    Brand-new users land here pre-onboarding; the embedder must accept
    the input even though every value is blank.
    """
    profile = CandidateProfile()
    text_ = build_profile_text(profile)
    assert "role:" in text_
    assert "stack:" in text_
    assert "location:" in text_


def test_build_profile_text_collapses_multi_value_sections() -> None:
    """Stack joins with commas; geography joins with ``" | "``."""
    profile = _profile_with(
        core_tools=["Python", "FastAPI", "Postgres"],
        primary_regions=["EMEA", "UK", "DE"],
    )
    text_ = build_profile_text(profile)
    assert "stack: Python, FastAPI, Postgres" in text_
    assert " | " in text_  # geography uses pipes
    assert "EMEA" in text_
    assert "UK" in text_
    assert "DE" in text_


# ---------------------------------------------------------------------------
# find_donor SQL invariants
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_find_donor_returns_none_when_no_row_matches() -> None:
    """A query that returns no row yields ``None`` (no exception)."""
    session = AsyncMock()
    result = MagicMock()
    result.first.return_value = None
    session.execute = AsyncMock(return_value=result)

    donor = await find_donor(
        session,
        user_id=uuid4(),
        job_id=42,
        threshold=0.92,
    )
    assert donor is None
    # The query was issued exactly once with the expected bindings.
    assert session.execute.await_count == 1
    bound = session.execute.await_args.args[1]
    assert bound["job_id"] == 42
    assert bound["threshold"] == 0.92


@pytest.mark.asyncio
async def test_find_donor_picks_highest_similarity_row() -> None:
    """``find_donor`` trusts the SQL ``ORDER BY similarity DESC`` and
    returns the first row verbatim.
    """
    donor_uid = uuid4()
    session = AsyncMock()
    row = MagicMock()
    row.donor_user_id = str(donor_uid)
    row.donor_job_score_id = 7
    row.similarity = 0.97
    result = MagicMock()
    result.first.return_value = row
    session.execute = AsyncMock(return_value=result)

    donor = await find_donor(
        session,
        user_id=uuid4(),
        job_id=99,
        threshold=0.92,
    )
    assert isinstance(donor, DonorMatch)
    assert donor.donor_user_id == donor_uid
    assert donor.donor_job_score_id == 7
    assert donor.similarity == pytest.approx(0.97)


@pytest.mark.asyncio
async def test_find_donor_query_uses_threshold_in_sql() -> None:
    """The threshold and user_id end up in the bound parameters."""
    session = AsyncMock()
    result = MagicMock()
    result.first.return_value = None
    session.execute = AsyncMock(return_value=result)

    me = uuid4()
    await find_donor(session, user_id=me, job_id=100, threshold=0.85)

    rendered = str(session.execute.await_args.args[0])
    assert "ORDER BY similarity DESC" in rendered
    assert "<=>" in rendered  # cosine distance op
    # The partial-index predicate must match so HNSW is used.
    assert "u.profile_embedding IS NOT NULL" in rendered

    bound = session.execute.await_args.args[1]
    assert bound["user_id"] == str(me)
    assert bound["threshold"] == 0.85


# ---------------------------------------------------------------------------
# score_and_persist shadow / live branches
# ---------------------------------------------------------------------------


def _llm_payload(unified: float = 70.0) -> ScorePayload:
    """Stub LLM payload with a known unified value."""
    return ScorePayload(match_score=80, unified_score=unified)


class _FakeSession:
    """Minimal async-session double for the wrapper.

    Records the SQL strings so the test can assert which paths fired
    (``find_donor`` SELECT vs ``upsert_job_score`` INSERT vs
    ``score_reuse_audit`` INSERT).
    """

    def __init__(self, donor_row: Any | None, donor_score: dict | None) -> None:
        self._donor_row = donor_row
        self._donor_score = donor_score
        self.queries: list[str] = []
        self.executed_params: list[Any] = []

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        rendered = str(stmt)
        self.queries.append(rendered)
        self.executed_params.append(params)
        result = MagicMock()
        if "FROM users" in rendered and "JOIN job_scores" in rendered:
            # find_donor query
            result.first.return_value = self._donor_row
            return result
        if "FROM job_scores" in rendered and "WHERE id" in rendered:
            # load_donor_score query
            mapping_result = MagicMock()
            mapping_result.first.return_value = self._donor_score
            result.mappings.return_value = mapping_result
            return result
        # upsert / audit insert — no rows to return
        result.first.return_value = None
        return result


@pytest.mark.asyncio
async def test_shadow_mode_runs_llm_and_writes_audit_when_donor_present() -> None:
    """Shadow mode keeps LLM authoritative AND records the donor delta."""
    donor_uid = uuid4()
    donor_row = MagicMock()
    donor_row.donor_user_id = str(donor_uid)
    donor_row.donor_job_score_id = 11
    donor_row.similarity = 0.95
    donor_score = {
        "match_score": 75.0,
        "unified_score": 65.0,
        "role_fit": 8.0,
    }
    session = _FakeSession(donor_row=donor_row, donor_score=donor_score)
    llm = AsyncMock(return_value=_llm_payload(unified=70.0))

    payload, origin = await score_and_persist(
        session,  # type: ignore[arg-type]
        user_id=uuid4(),
        job_id=42,
        plan="pro",
        threshold=0.92,
        shadow=True,
        llm_call=llm,
    )

    # LLM was called even though a donor was available.
    assert llm.await_count == 1
    assert origin == "llm"
    assert payload.unified_score == 70.0
    # Three queries fired: find_donor, upsert_job_score, load_donor_score, audit insert.
    has_audit = any("score_reuse_audit" in q for q in session.queries)
    assert has_audit, "shadow mode must emit a score_reuse_audit INSERT"


@pytest.mark.asyncio
async def test_shadow_mode_no_donor_skips_audit() -> None:
    """When ``find_donor`` returns None, no audit row appears."""
    session = _FakeSession(donor_row=None, donor_score=None)
    llm = AsyncMock(return_value=_llm_payload())

    payload, origin = await score_and_persist(
        session,  # type: ignore[arg-type]
        user_id=uuid4(),
        job_id=42,
        plan="free",
        threshold=0.92,
        shadow=True,
        llm_call=llm,
    )

    assert origin == "llm"
    assert payload.match_score == 80.0
    assert llm.await_count == 1
    assert not any("score_reuse_audit" in q for q in session.queries)


@pytest.mark.asyncio
async def test_live_mode_pro_with_donor_skips_llm() -> None:
    """``shadow=False`` + ``plan='pro'`` + donor → LLM is NOT called."""
    donor_uid = uuid4()
    donor_row = MagicMock()
    donor_row.donor_user_id = str(donor_uid)
    donor_row.donor_job_score_id = 11
    donor_row.similarity = 0.95
    donor_score = {
        "match_score": 75.0,
        "unified_score": 65.0,
    }
    session = _FakeSession(donor_row=donor_row, donor_score=donor_score)
    llm = AsyncMock(return_value=_llm_payload())

    payload, origin = await score_and_persist(
        session,  # type: ignore[arg-type]
        user_id=uuid4(),
        job_id=42,
        plan="pro",
        threshold=0.92,
        shadow=False,
        llm_call=llm,
    )

    # LLM call MUST be skipped on the live-mode short-circuit.
    assert llm.await_count == 0
    assert origin.startswith("copied_from_user_")
    assert str(donor_uid) in origin
    # Donor's score is what landed in the payload.
    assert payload.match_score == 75.0
    assert payload.unified_score == 65.0


@pytest.mark.asyncio
async def test_live_mode_free_user_with_donor_now_short_circuits() -> None:
    """MT-803-followup: Free + donor short-circuits the LLM.

    Pre-fix behaviour (locked in by the prior assertion) gated reuse
    on ``plan == 'pro'`` only, so Free users always paid for the LLM
    even with an audit-clean donor in ``job_scores``. The follow-up
    routes the decision through :func:`reuse_policy`, which puts
    Free into the cost-savings-first branch alongside Pro. The LLM
    must NOT be called.
    """
    donor_row = MagicMock()
    donor_row.donor_user_id = str(uuid4())
    donor_row.donor_job_score_id = 11
    donor_row.similarity = 0.99
    session = _FakeSession(donor_row=donor_row, donor_score={"unified_score": 60.0})
    llm = AsyncMock(return_value=_llm_payload())

    payload, origin = await score_and_persist(
        session,  # type: ignore[arg-type]
        user_id=uuid4(),
        job_id=42,
        plan="free",
        threshold=0.92,
        shadow=False,
        llm_call=llm,
    )
    assert llm.await_count == 0, (
        "Free user with a viable donor must short-circuit post-MT-803."
    )
    assert origin.startswith("copied_from_user_")
    assert payload.unified_score == 60.0


@pytest.mark.asyncio
async def test_live_mode_no_donor_calls_llm_even_for_pro() -> None:
    """Pro user without a donor goes through the LLM as usual."""
    session = _FakeSession(donor_row=None, donor_score=None)
    llm = AsyncMock(return_value=_llm_payload())

    payload, origin = await score_and_persist(
        session,  # type: ignore[arg-type]
        user_id=uuid4(),
        job_id=42,
        plan="pro",
        threshold=0.92,
        shadow=False,
        llm_call=llm,
    )
    assert llm.await_count == 1
    assert origin == "llm"
    assert payload.match_score == 80.0


# ---------------------------------------------------------------------------
# Settings env wiring
# ---------------------------------------------------------------------------


def test_scoring_settings_exposes_user_sim_knobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``HIREEX_SCORING__USER_SIM_*`` env vars override defaults."""
    from core.config import ScoringSettings

    # Defaults
    defaults = ScoringSettings()
    assert defaults.user_sim_threshold == pytest.approx(0.95)  # MT-127
    assert defaults.user_sim_shadow is True

    # Overrides
    monkeypatch.setenv("HIREEX_SCORING__USER_SIM_THRESHOLD", "0.85")
    monkeypatch.setenv("HIREEX_SCORING__USER_SIM_SHADOW", "false")
    overridden = ScoringSettings()
    assert overridden.user_sim_threshold == pytest.approx(0.85)
    assert overridden.user_sim_shadow is False
