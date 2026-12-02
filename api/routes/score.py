"""Score route: kick off ``flows.score.score_jobs`` for the calling user.

MT-04: previously there was no ``/score/run`` HTTP entry point — scoring
was driven by the Prefect deployment + the CLI. The browser dashboard
needs a way to trigger a one-pass cycle for the logged-in user; this
handler is that seam. Like ``/rescore``, it 202s immediately and runs
the flow in a ``BackgroundTask`` so the request stays non-blocking.

MT-08 wires the daily cap. ``score.rescore`` is the *ranked-jobs/day*
meter (see :mod:`core.billing.features`); :func:`consume_cap` resolves
``score.rescore`` against the caller's plan (``score.rescore.plus`` /
``score.rescore.pro``) so each tier widens automatically. No
``require_plan`` on this route — Free users still get their daily 20.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import CurrentUser, get_current_user
from api.deps.plans import consume_cap
from core.billing import wallet as wallet_ops
from core.billing.pricing import PricingError, get_entry
from flows.score import score_jobs

logger = logging.getLogger(__name__)

router = APIRouter(tags=["score"])


class ScoreRunRequest(BaseModel):
    """Optional batch-tuning knobs for ``POST /score/run``."""

    batch_size: int | None = Field(default=None, ge=1, le=200)
    one_pass: bool = Field(default=True)


class ScoreRunResponse(BaseModel):
    """Acknowledgement payload for ``POST /score/run``."""

    accepted: bool = True
    user_id: str


async def _run_score(*, user_id: str, batch_size: int | None, one_pass: bool) -> None:
    """Execute :func:`score_jobs` for ``user_id``; swallow errors (logged)."""
    try:
        await score_jobs(
            batch_size=batch_size,
            one_pass=one_pass,
            user_id=user_id,
        )
    except Exception:  # background task; never bubble up
        logger.exception("Background score-run failed for user_id=%r", user_id)


@router.post(
    "/score/run",
    status_code=202,
    dependencies=[Depends(consume_cap("score.rescore"))],
)
async def run_score(
    tasks: BackgroundTasks,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    payload: ScoreRunRequest | None = None,
) -> ScoreRunResponse:
    """Kick off a one-pass score cycle for the calling user; return 202.

    Daily cap is enforced by ``consume_cap('score.rescore')`` (MT-08);
    cap value widens with the user's plan via ``resolve_cap_metric``.
    """
    body = payload or ScoreRunRequest()
    tasks.add_task(
        _run_score,
        user_id=current_user.id,
        batch_size=body.batch_size,
        one_pass=body.one_pass,
    )
    return ScoreRunResponse(accepted=True, user_id=current_user.id)


# ---------------------------------------------------------------------------
# MT-16: per-job-per-model rescore (the "Re-score with X (1¢)" button)
# ---------------------------------------------------------------------------


class RescoreOneRequest(BaseModel):
    """Body of ``POST /score/rescore-one``."""

    job_id: int = Field(..., ge=1)
    model: str


class RescoreOneResponse(BaseModel):
    """Acknowledgement payload — flow runs in background."""

    accepted: bool = True
    job_id: int
    model: str
    quoted_charged_cents: int


@router.post(
    "/score/rescore-one",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(consume_cap("score.rescore"))],
)
async def rescore_one(
    payload: RescoreOneRequest,
    tasks: BackgroundTasks,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> RescoreOneResponse:
    """Kick off a single-job rescore against ``payload.model``.

    Validates the catalog slug + wallet quote synchronously so the
    client gets fast feedback (402 on plan-gate or InsufficientFunds);
    the LLM call itself runs in a background task so the response
    returns 202 promptly.
    """
    try:
        entry = get_entry(payload.model)
    except PricingError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            str(exc),
        ) from exc

    # MT-605: refuse a rescore against a job_id the caller has no
    # job_scores pivot for. Otherwise a free user could trigger a
    # paid model rescore against a competitor's private ATS-imported
    # listing — burning the wallet on a row they never opened.
    pivot_row = await session.execute(
        text(
            "SELECT 1 FROM job_scores WHERE user_id = :user_id AND job_id = :job_id",
        ),
        {"user_id": str(current_user.id), "job_id": payload.job_id},
    )
    if pivot_row.scalar() is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            {"error": "job_not_in_caller_pivot", "job_id": payload.job_id},
        )

    try:
        quote = await wallet_ops.quote_call(
            session=session,
            user_id=current_user.id,
            model=payload.model,
        )
    except wallet_ops.PlanGated as exc:
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            {"error": "plan_gated", "tier_min": entry.tier_min},
        ) from exc
    except wallet_ops.PlanCapExceeded as exc:
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            {"error": "plus_pro_taster_quota"},
        ) from exc

    if not quote.affordable:
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            {"error": "insufficient_funds", "charged_cents": quote.charged_cents},
        )

    tasks.add_task(
        _run_rescore_one,
        user_id=current_user.id,
        job_id=payload.job_id,
        model=payload.model,
    )
    return RescoreOneResponse(
        job_id=payload.job_id,
        model=payload.model,
        quoted_charged_cents=quote.charged_cents,
    )


async def _run_rescore_one(*, user_id: str, job_id: int, model: str) -> None:
    """Invoke ``flows.score.score_jobs`` for one ``(user_id, job_id)``."""
    try:
        await score_jobs(
            ids=[job_id],
            model_override=model,
            one_pass=True,
            user_id=user_id,
        )
    except Exception:
        logger.exception(
            "rescore-one failed user_id=%r job_id=%s model=%s",
            user_id,
            job_id,
            model,
        )
