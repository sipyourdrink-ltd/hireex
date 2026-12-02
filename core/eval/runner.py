"""Regression eval runner.

Pulls user-labeled rows from ``job_listings``, rescores them with the
current prompt via ``JobScorer``, and aggregates the results into an
:class:`EvalResult`. HTTP is delegated to the ``OpenRouterBackend`` that
ticket 220 introduced; the eval never owns its own LLM transport.

The ``_compute_final`` helper deliberately re-exports
``core.scoring.formulas.final_score_from_job_score`` so the eval agrees
with whatever ``flows/score.py`` writes to ``job_listings.unified_score``.
Do not duplicate the formula here.

v1 scope: single-user, ``job_listings``-only. The multi-user ``job_scores``
table (ticket 110) has no ``user_action`` column in the current schema and
is out of scope — document the gap and revisit if the need appears.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
import logging
from typing import Any

from sqlalchemy import text

from core.config import (
    CandidateProfile,
    Settings,
    _default_user_id,
    get_candidate_profile_for_user,
    get_settings_for_user,
)
from core.db.engine import get_session
from core.llm.backends.openrouter import OpenRouterBackend
from core.scoring.engine import JobScorer
from core.scoring.formulas import final_score_from_job_score
from core.scoring.schemas import JobScore

log = logging.getLogger(__name__)


class Bucket(StrEnum):
    """Three-bucket mapping between final score and user action.

    Thresholds are intentional constants, not CLI flags: changing them is
    a breaking change to the eval, not a tunable knob.
    """

    applied = "applied"  # final_score >= 86
    next = "next"  # 50 <= final_score < 86
    skipped = "skipped"  # final_score < 50


def bucket_of(final_score: float | int | None) -> Bucket:
    """Map a unified score to the bucket it implies."""
    if final_score is None:
        return Bucket.skipped
    if final_score >= 86:
        return Bucket.applied
    if final_score >= 50:
        return Bucket.next
    return Bucket.skipped


@dataclass(slots=True)
class EvalRow:
    """Per-job eval outcome."""

    id: int
    role_title: str
    company_title: str
    user_action: str  # 'applied' | 'skipped' | 'next'
    old_score: float | None
    new_score: float
    delta: float


@dataclass(slots=True)
class EvalResult:
    """Aggregated eval output for CLI rendering and optional JSON dump."""

    n: int
    mae: float
    agreement: float  # diagonal / N
    confusion: dict[str, dict[str, int]]  # confusion[user_action][predicted_bucket]
    top_disagreements: list[EvalRow]  # sorted by abs(delta) desc


_SELECT_SQL = """
    SELECT id, role_title, company_title, role_location, work_type,
           job_posting_url, source, role_description,
           match_score, penalty_score, risk_score, friction_score, unified_score,
           role_fit, stack_match, ai_depth, salary_potential, growth,
           user_action, user_action_ts
      FROM job_listings
     WHERE user_action IS NOT NULL
       AND (
               CAST(:since AS TIMESTAMPTZ) IS NULL
            OR user_action_ts >= CAST(:since AS TIMESTAMPTZ)
           )
     ORDER BY user_action_ts DESC NULLS LAST, id DESC
"""


def _compute_final(score: JobScore) -> float:
    """Mirror of ``flows/score.py``'s unified-score writer.

    Delegates to :func:`core.scoring.formulas.final_score_from_job_score`
    so the eval and the scoring flow cannot drift apart.
    """
    return final_score_from_job_score(score)


async def _fetch_labeled(since: datetime | None) -> list[dict[str, Any]]:
    """Fetch all rows with a non-NULL ``user_action``, newest first."""
    async with get_session() as session:
        result = await session.execute(text(_SELECT_SQL), {"since": since})
        return [dict(m) for m in result.mappings()]


def _aggregate(rows: list[EvalRow]) -> EvalResult:
    """Compute MAE, confusion matrix, and top-10 disagreements."""
    n = len(rows)
    if n == 0:
        return EvalResult(
            n=0,
            mae=0.0,
            agreement=0.0,
            confusion={},
            top_disagreements=[],
        )

    deltas = [abs(r.new_score - r.old_score) for r in rows if r.old_score is not None]
    mae = sum(deltas) / len(deltas) if deltas else 0.0

    confusion: dict[str, dict[str, int]] = {
        a: dict.fromkeys(("applied", "next", "skipped"), 0)
        for a in ("applied", "next", "skipped")
    }
    diagonal = 0
    for r in rows:
        pred = bucket_of(r.new_score).value
        # Defensive: if a row slipped through with a user_action outside
        # the three buckets, skip it rather than crashing the aggregate.
        if r.user_action not in confusion:
            continue
        confusion[r.user_action][pred] += 1
        if r.user_action == pred:
            diagonal += 1

    agreement = diagonal / n
    top = sorted(rows, key=lambda r: abs(r.delta), reverse=True)[:10]
    return EvalResult(
        n=n,
        mae=mae,
        agreement=agreement,
        confusion=confusion,
        top_disagreements=top,
    )


def _apply_model_override(settings: Settings, model_override: str | None) -> Settings:
    """Return a shallow-copied ``Settings`` with the override applied."""
    if not model_override:
        return settings
    return settings.model_copy(
        update={
            "openrouter": settings.openrouter.model_copy(
                update={"model_default": model_override},
            ),
        },
    )


async def run_eval(
    *,
    settings: Settings | None = None,
    since: timedelta | None = None,
    model_override: str | None = None,
    profile: CandidateProfile | None = None,
    scorer: JobScorer | None = None,
    max_concurrent: int = 5,
    user_id: str | None = None,
) -> EvalResult:
    """Rescore user-labeled jobs and return aggregated eval metrics.

    Args:
        settings: Optional pre-built ``Settings``; defaults to
            :func:`core.config.get_settings_for_user` with ``user_id``.
        since: If set, only rescore rows labeled within this window.
        model_override: OpenRouter model id to pass to ``JobScorer``.
            Applied by copying ``Settings.openrouter.model_default``.
        profile: Candidate profile; defaults to the configured one.
        scorer: Injected ``JobScorer``; used by tests to avoid real HTTP.
        max_concurrent: Per-run concurrency cap for scoring calls.
        user_id: Email of the user whose settings + profile should be
            evaluated. ``None`` defaults to ``Settings.auth.default_user``
            (admin) per MT-03.

    Returns:
        :class:`EvalResult` with N, MAE, agreement, confusion matrix, and
        the top-10 disagreements sorted by ``abs(delta)`` desc.
    """
    user = user_id or _default_user_id()
    s = _apply_model_override(settings or get_settings_for_user(user), model_override)

    since_dt = datetime.now(UTC) - since if since else None

    backend: OpenRouterBackend | None = None
    if scorer is None:
        # MT-28 (L4): thread the resolved actor so eval runs bill the
        # user's per-user OR sub-key (defaults to admin via the resolver
        # above). Pre-fix the ctor saw ``user_id=None`` and fell through
        # to ``load_user_settings()`` (admin defaults) — fine in practice
        # because eval is admin-only today, but the path was structurally
        # un-attributed and the L4 cap was a no-op.
        backend = OpenRouterBackend(s, user_id=user)
        scorer = JobScorer(s, backend)

    try:
        rows = await _fetch_labeled(since_dt)
        profile = profile or get_candidate_profile_for_user(user)

        semaphore = asyncio.Semaphore(max_concurrent)

        async def _score(row: dict[str, Any]) -> EvalRow | None:
            async with semaphore:
                try:
                    out: JobScore = await scorer.score(row, profile)
                except Exception:
                    log.exception("eval: failed to score id=%s", row.get("id"))
                    return None
                new = _compute_final(out)
                old_raw = row.get("unified_score")
                old = float(old_raw) if old_raw is not None else None
                return EvalRow(
                    id=int(row["id"]),
                    role_title=row.get("role_title") or "",
                    company_title=row.get("company_title") or "",
                    user_action=str(row.get("user_action") or ""),
                    old_score=old,
                    new_score=new,
                    delta=new - (old if old is not None else new),
                )

        scored = await asyncio.gather(*[_score(r) for r in rows])
        results = [r for r in scored if r is not None]
        return _aggregate(results)
    finally:
        if backend is not None:
            await backend.aclose()
