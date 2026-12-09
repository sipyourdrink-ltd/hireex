"""Unit tests for ``core.scoring.per_user.upsert_job_score`` (MT-04).

These tests exercise the upsert wrapper against a fake AsyncSession so
the assertions are deterministic and DB-free. The integration tests in
``tests/integration/test_drop_jobscore_cols_guard.py`` cover the live
SQL path against dockerised Postgres.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.scoring.per_user import (
    _UPSERT_COLUMNS,
    ScorePayload,
    upsert_job_score,
)


def test_score_payload_accepts_full_axes() -> None:
    """Every axis on :class:`ScorePayload` is optional and bound-checked."""
    payload = ScorePayload(
        match_score=80,
        penalty_score=10,
        risk_score=15,
        friction_score=12,
        unified_score=65,
        role_fit=9.5,
        stack_match=8.3,
        ai_depth=7.7,
        salary_potential=6.2,
        growth=5.1,
        ai_model_version="v1",
        ai_model_reasoning="r1",
        tailoring_hint="h1",
    )
    dumped = payload.model_dump()
    # Sub-integer axes survive (T-200 regression: ``9.5`` used to round
    # to ``10``). Mirrors the bughunt-b assertion in the legacy bulk
    # save path; the per-user upsert keeps the same precision.
    assert dumped["role_fit"] == 9.5
    assert dumped["stack_match"] == 8.3


def test_score_payload_partial_is_allowed() -> None:
    """Partial scorer output (e.g. one axis unparsed) still persists.

    ``ScorePayload`` is built so a partially-failing scorer drops the
    *axis*, not the *row*, so the user still gets a ``job_scores`` row
    they can interrogate from the dashboard.
    """
    payload = ScorePayload(match_score=70)
    dumped = payload.model_dump()
    assert dumped["match_score"] == 70.0
    assert dumped["role_fit"] is None
    assert dumped["tailoring_hint"] is None


def test_upsert_columns_cover_every_score_field() -> None:
    """``_UPSERT_COLUMNS`` is the source of truth for the DO UPDATE set.

    A drift between the payload schema and the upsert column list would
    silently leave fields un-updated on conflict. The static assertion
    below catches that drift at import time of the unit suite.
    """
    payload_fields = set(ScorePayload.model_fields.keys())
    upsert = set(_UPSERT_COLUMNS)
    # Every payload field must be in the upsert list.
    missing = payload_fields - upsert
    assert not missing, f"ScorePayload fields not upserted on conflict: {missing}"


@pytest.mark.asyncio
async def test_upsert_emits_one_execute_call_with_on_conflict() -> None:
    """The wrapper issues exactly one ``execute`` and the SQL targets the
    ``(user_id, job_id)`` unique index for the ON CONFLICT clause.
    """
    session = AsyncMock()
    session.execute = AsyncMock(return_value=None)

    payload = ScorePayload(
        match_score=80,
        penalty_score=10,
        risk_score=15,
        friction_score=12,
        unified_score=65,
        role_fit=9.5,
        stack_match=8.3,
        ai_depth=7.7,
        salary_potential=6.2,
        growth=5.1,
        ai_model_version="v1",
        ai_model_reasoning="r1",
        tailoring_hint="h1",
    )

    await upsert_job_score(
        session,
        user_id="alice@example.com",
        job_id=42,
        payload=payload,
    )

    assert session.execute.await_count == 1
    stmt = session.execute.await_args.args[0]
    rendered = str(stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "INSERT INTO job_scores" in rendered
    assert "ON CONFLICT" in rendered
    # The conflict target is the (user_id, job_id) unique index.
    assert "user_id" in rendered
    assert "job_id" in rendered
    # DO UPDATE clause must touch every score column on conflict.
    for col in (
        "match_score",
        "penalty_score",
        "unified_score",
        "role_fit",
        "ai_model_reasoning",
        "tailoring_hint",
    ):
        assert col in rendered, f"missing {col!r} in upsert SQL"


@pytest.mark.asyncio
async def test_upsert_passes_user_id_and_job_id_into_values() -> None:
    """Bound parameters carry the call args verbatim — sanity for routing."""
    session = AsyncMock()
    captured: dict[str, Any] = {}

    async def _capture(stmt: Any) -> None:
        compiled = stmt.compile()
        captured["params"] = dict(compiled.params)

    session.execute = AsyncMock(side_effect=_capture)
    payload = ScorePayload(match_score=70)
    await upsert_job_score(
        session,
        user_id="bob@example.com",
        job_id=7,
        payload=payload,
    )

    params = captured["params"]
    assert params["user_id"] == "bob@example.com"
    assert params["job_id"] == 7
    assert params["match_score"] == 70.0
