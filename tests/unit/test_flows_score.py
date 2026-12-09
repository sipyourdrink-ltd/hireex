"""Unit tests for ``flows.score`` after the MT-550 + MT-556 rewrite.

Pre-MT-556 the selection mutex lived on ``job_listings.is_being_scored``
(cross-tenant) and the batch save called ``upsert_job_score`` per row.
Post-rewrite:

* Selection LEFT JOINs ``job_scores`` keyed on ``(jl.id, :user_id)``
  AND filters on ``js.is_in_flight = false`` (per-user mutex).
* The CTE atomically INSERTs a placeholder ``job_scores`` row with
  ``is_in_flight = true`` so the claim is the SELECT-and-lock step;
  no separate UPDATE on ``job_listings`` is involved.
* Persistence happens inside ``score_and_persist_with_wallet``;
  ``_save_scores_batch_impl`` only releases the per-user mutex.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from flows import score as score_module
from flows.score import _get_unscored_jobs_impl, _save_scores_batch_impl

_ALICE = "00000000-0000-4000-8000-00000000a11c"


@pytest.fixture(autouse=True)
def _silence_prefect_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace Prefect's ``get_run_logger`` with a stdlib logger."""
    import logging as _logging

    monkeypatch.setattr(score_module, "get_run_logger", lambda: _logging.getLogger("t"))


class _SessionCtx:
    def __init__(self, session: Any) -> None:
        self._session = session

    async def __aenter__(self) -> Any:
        return self._session

    async def __aexit__(self, *a: object) -> None:
        return None


@pytest.mark.asyncio
async def test_fetch_unscored_uses_left_join_job_scores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The selection CTE must LEFT JOIN ``job_scores`` and key the mutex
    on ``js.is_in_flight`` (per-user) instead of the legacy shared flag.
    """
    session = MagicMock()
    main_result = MagicMock()
    main_result.fetchall = MagicMock(return_value=[])
    session.execute = AsyncMock(
        side_effect=[
            MagicMock(),  # set_config app.current_user_id (MT-915)
            MagicMock(),  # set_config app.current_user_is_admin
            MagicMock(),  # SET LOCAL statement_timeout
            MagicMock(),  # SET LOCAL lock_timeout
            main_result,  # main CTE
        ]
    )
    session.commit = AsyncMock()

    monkeypatch.setattr(score_module, "get_session", lambda: _SessionCtx(session))

    rows = await _get_unscored_jobs_impl(
        _ALICE,
        limit=10,
        min_score=0.0,
    )
    assert rows == []

    # MT-915: RLS is stamped with the user's own id, never the admin bypass.
    calls = session.execute.await_args_list
    assert "app.current_user_id" in str(calls[0].args[0])
    assert calls[0].args[1] == {"uid": _ALICE}
    assert "app.current_user_is_admin" in str(calls[1].args[0])
    assert calls[1].args[1] == {"flag": "false"}

    main_sql = str(session.execute.await_args_list[-1].args[0])
    assert "LEFT JOIN job_scores" in main_sql
    assert "js.user_id = CAST(:user_id AS uuid)" in main_sql
    assert "js.id IS NULL" in main_sql
    # MT-556: per-user mutex predicate replaces the cross-tenant flag.
    assert "js.is_in_flight = false" in main_sql
    assert "INSERT INTO job_scores" in main_sql
    assert "is_in_flight" in main_sql
    assert "ON CONFLICT (user_id, job_id)" in main_sql
    # The legacy shared-row mutex is gone.
    assert "jl.is_being_scored" not in main_sql
    assert "unified_score IS NULL" not in main_sql
    # MT-803: archived rows must drop out of the selection — MT-802's
    # verify-jobs sweep flips dead listings to ``is_archived = true``
    # and the score flow used to pick them up anyway, burning LLM
    # budget on closed roles. Migration 2026_04_22_0004 ships the
    # ``(is_archived, posting_date DESC)`` composite index that keeps
    # this filtered scan index-friendly.
    assert "jl.is_archived = false" in main_sql


@pytest.mark.asyncio
async def test_rescore_all_warns_and_is_a_noop_in_user_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``rescore_all`` is preserved on the signature but warns + acts as a no-op.

    The legacy ``--rescore-all`` flag wiped the global ``unified_score``
    state on ``job_listings``; in user-scope mode there is no global
    state to wipe. We assert the SQL still emits the same LEFT JOIN
    selection regardless of the flag value.
    """
    session = MagicMock()
    main_result = MagicMock()
    main_result.fetchall = MagicMock(return_value=[])
    session.execute = AsyncMock(
        side_effect=[
            MagicMock(),  # set_config app.current_user_id
            MagicMock(),  # set_config app.current_user_is_admin
            MagicMock(),  # SET LOCAL statement_timeout
            MagicMock(),  # SET LOCAL lock_timeout
            main_result,
        ]
    )
    session.commit = AsyncMock()
    monkeypatch.setattr(score_module, "get_session", lambda: _SessionCtx(session))

    rows = await _get_unscored_jobs_impl(
        _ALICE,
        limit=10,
        min_score=0.0,
        rescore_all=True,
    )
    assert rows == []

    main_sql = str(session.execute.await_args_list[-1].args[0])
    # The selection still goes through the LEFT JOIN — there is no
    # legacy ``FILTER (WHERE TRUE)`` escape hatch in user-scope mode.
    assert "LEFT JOIN job_scores" in main_sql
    assert "FILTER (WHERE TRUE)" not in main_sql


@pytest.mark.asyncio
async def test_save_batch_releases_in_flight_mutex(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_save_scores_batch_impl`` clears ``is_in_flight`` for every job_id.

    Post-MT-550 the batch save is no longer the persistence point —
    ``score_and_persist_with_wallet`` already wrote the score columns
    inside its own transaction. The only remaining contract is to
    release the per-(user, job) mutex so the next selection cycle can
    re-pick failed rows or re-evaluate stale-revision rows.
    """
    session = MagicMock()
    session.execute = AsyncMock(return_value=MagicMock())
    session.commit = AsyncMock()
    monkeypatch.setattr(score_module, "get_session", lambda: _SessionCtx(session))

    saved, released_failed = await _save_scores_batch_impl(
        [1, 2],
        failed_job_ids=[3],
        user_id="alice@example.com",
    )
    assert saved == 2
    assert released_failed == 1

    # The release goes through a single bulk UPDATE keyed on
    # (user_id, ANY(job_ids)) — multi-tenant safety guarantee.
    update_calls = [
        c
        for c in session.execute.await_args_list
        if "UPDATE job_scores" in str(c.args[0])
    ]
    assert len(update_calls) == 1
    sql = str(update_calls[0].args[0])
    assert "SET is_in_flight = false" in sql
    assert "in_flight_started_at = NULL" in sql
    assert "user_id = CAST(:uid AS uuid)" in sql
    assert "job_id = ANY(:job_ids)" in sql
    params = (
        update_calls[0].args[1]
        if len(update_calls[0].args) > 1
        else (update_calls[0].kwargs)
    )
    # Both successful + failed ids merge into the single UPDATE so the
    # mutex is cleared atomically with one round-trip.
    assert sorted(params["job_ids"]) == [1, 2, 3]


@pytest.mark.asyncio
async def test_save_batch_no_op_on_empty_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Zero-row batches must not issue any SQL."""
    session = MagicMock()
    session.execute = AsyncMock(return_value=MagicMock())
    session.commit = AsyncMock()
    monkeypatch.setattr(score_module, "get_session", lambda: _SessionCtx(session))

    saved, released = await _save_scores_batch_impl(
        [],
        failed_job_ids=[],
        user_id="alice@example.com",
    )
    assert saved == 0
    assert released == 0
    session.execute.assert_not_called()
