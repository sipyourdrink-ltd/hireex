"""Rescore route: fire-and-forget trigger for ``flows.score.score_jobs``.

The handler accepts the request, schedules the Prefect flow via
``BackgroundTasks``, and returns HTTP 202 immediately. This matches the
spec's "must not block" rule (section 6 of the revival design).

MT-04: ``current_user`` is extracted from the FastAPI dep added by MT-02
and threaded through to ``score_jobs`` as ``user_id=...`` so the rescore
writes into the per-(user, job) ``job_scores`` table for the calling
tenant, not the shared ``job_listings`` row.

MT-605: the route now drops every ``payload.ids`` entry the caller has
no ``job_scores`` pivot for. The legacy path forwarded the raw list to
``score_jobs``, which would happily score a competitor's ATS-imported
listing on the caller's key — spending the caller's budget on rows the
caller never opened.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import DBDep
from api.deps.auth import (
    CurrentUser,
    forbid_llm_during_impersonation,
    get_current_user,
)
from api.deps.plans import consume_cap
from api.routes.jobs import _user_invalidate
from api.schemas import RescoreRequest, RescoreResponse
from core.settings_store import require_user_llm_key
from flows.score import score_jobs

logger = logging.getLogger(__name__)

router = APIRouter(tags=["rescore"])


async def _filter_owned_ids(
    session: AsyncSession,
    *,
    user_id: str,
    ids: list[int],
) -> list[int]:
    """Return the subset of ``ids`` the caller already has scored.

    "Ownership" here means a ``job_scores`` row exists for the
    ``(user_id, job_id)`` pair — the row was placed by the caller's
    own ``/score/run`` (which writes one pivot per scoring tick) or
    by an admin import on the caller's behalf. Ids the caller never
    encountered are silently dropped: the legacy contract returned
    202 with ``accepted=N``, and quietly narrowing N to the subset
    the caller can score is the smallest fix that closes MT-605
    without changing the response shape.
    """
    if not ids:
        return []
    rows = await session.execute(
        text(
            "SELECT job_id FROM job_scores "
            "WHERE user_id = :user_id AND job_id = ANY(:ids)",
        ),
        {"user_id": str(user_id), "ids": ids},
    )
    return [int(r["job_id"]) for r in rows.mappings()]


async def _run_rescore(
    ids: list[int],
    model_override: str | None,
    *,
    user_id: str,
) -> None:
    """Execute the scoring flow for ``user_id``; swallow errors (logged)."""
    try:
        await score_jobs(
            ids=ids,
            model_override=model_override,
            one_pass=True,
            user_id=user_id,
        )
    except Exception:  # background task; never bubble up
        logger.exception(
            "Background rescore failed for user_id=%r ids=%s",
            user_id,
            ids,
        )
    finally:
        # Even partial progress changes bucket counts; drop the read
        # caches so the next dashboard poll reflects the new scores.
        # MT-515: only the actor's slice — fleet-wide ``.clear()`` made
        # one tenant's rescore evict every other tenant's hot pages.
        _user_invalidate(str(user_id))


@router.post(
    "/rescore",
    status_code=202,
    dependencies=[
        Depends(forbid_llm_during_impersonation),
        Depends(consume_cap("score.rescore")),
    ],
)
async def rescore(
    payload: RescoreRequest,
    tasks: BackgroundTasks,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, DBDep],
) -> RescoreResponse:
    """Kick off a per-user targeted rescore; return 202 with the count accepted.

    MT-08: same daily cap as ``/score/run`` (``score.rescore`` widens
    per tier via :func:`api.deps.plans.consume_cap`).

    MT-605: ids the caller has no ``job_scores`` pivot for are
    silently dropped. The response's ``accepted`` count reflects the
    filtered list so the client can warn the user when the server
    refused part of their selection.
    """
    owned_ids = await _filter_owned_ids(
        session,
        user_id=str(current_user.id),
        ids=payload.ids,
    )
    if owned_ids:
        # Scoring runs on the caller's own provider key only.
        await require_user_llm_key(session, current_user.id)
        tasks.add_task(
            _run_rescore,
            owned_ids,
            payload.model_override,
            user_id=current_user.id,
        )
    return RescoreResponse(accepted=len(owned_ids), flow_run_id=None)
