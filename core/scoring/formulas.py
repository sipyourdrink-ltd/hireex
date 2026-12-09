"""
Scoring formulas for job listings.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.scoring.schemas import JobScore


def _staleness_factor(posting_age_days: float) -> float:
    """Linear staleness multiplier in the ``[0.5, 1.0]`` range.

    Mirrors the qualitative shape of ``_FRESHNESS_BONUS_SQL`` in
    ``api/routes/jobs.py``: roles fresher than 7 d carry no penalty,
    roles older than 7 d decay linearly until the floor at 30 d past
    that grace window (37 d total). The SQL overlay is two-phase
    (reward + penalty) and computes an additive +5/-7 bonus; the
    in-formula factor is multiplicative so the same input scored at
    age 0 d, 7 d, 14 d, 30 d, 60 d produces a strictly monotonically
    decreasing ``unified_score``.
    """
    if posting_age_days <= 7.0:
        return 1.0
    factor = 1.0 - (posting_age_days - 7.0) / 30.0
    return max(0.5, min(1.0, factor))


def calculate_unified_score(
    scores: dict[str, float],
    posting_age_days: int | float | None = None,
) -> float:
    """Calculate a unified 0-100 score from component scores.

    The old formula ``0.50*match - 0.25*pen - 0.15*risk - 0.10*fric``
    capped every row at ~49 regardless of the five 0-10 fit axes, which
    the scorer wastes if not consumed here. A perfect-axes OpenAI FDE
    row landed at 43 — an S-tier drowned in the middle of the list.

    The new formula blends two positive signals and applies the
    penalty / risk / friction as a proportional haircut:

    - Base = ``0.55 * (match/100) + 0.45 * (axes_sum / 50)`` — match_score
      is the LLM's "overall fit" take (55%); the axes give it a direct
      stake in role_fit / stack_match / ai_depth / salary_potential /
      growth (45%).
    - Haircut = ``1 - 0.25*(pen/100) - 0.15*(risk/100) - 0.10*(fric/100)``
      — max 50% reduction when all three negatives sit at 100.
    - Unified = clamp(0, 100, base * haircut * 100).

    When ``posting_age_days`` is supplied (callers in ``flows/score.py``
    derive it from ``job.posting_date``), the unified value is then
    multiplied by :func:`_staleness_factor` so the persisted score
    bakes in age decay. The SQL overlay in ``api/routes/jobs.py``
    still applies on the read path for legacy rows that were scored
    before this kwarg existed; new rows now carry the decay snapshot
    in the column itself.

    Calibration smoke (OpenAI FDE Paris, match=95, axes 10×5, pen=5,
    risk=12, fric=14): base=0.9725 * haircut=0.9555 * 100 = 92.9.
    S-tier, as intended. With ``posting_age_days=30`` the same input
    drops to ~71 (factor 0.767) — squarely a B-tier, matching the
    operator's intent that month-old roles never beat fresh ones.
    """
    match_score = float(scores.get("match_score", 0))
    penalty_score = float(scores.get("penalty_score", 0))
    risk_score = float(scores.get("risk_score", 0))
    friction_score = float(scores.get("friction_score", 0))

    # Axes (0-10 each). Default to 0 for legacy rows that predate T200.
    axes_sum = (
        float(scores.get("role_fit", 0) or 0)
        + float(scores.get("stack_match", 0) or 0)
        + float(scores.get("ai_depth", 0) or 0)
        + float(scores.get("salary_potential", 0) or 0)
        + float(scores.get("growth", 0) or 0)
    )

    # Clamp to domain ranges.
    match_score = max(0.0, min(100.0, match_score))
    penalty_score = max(0.0, min(100.0, penalty_score))
    risk_score = max(0.0, min(100.0, risk_score))
    friction_score = max(0.0, min(100.0, friction_score))
    axes_sum = max(0.0, min(50.0, axes_sum))  # 5 × 0-10

    base = 0.55 * (match_score / 100.0) + 0.45 * (axes_sum / 50.0)
    haircut = 1.0 - (
        0.25 * (penalty_score / 100.0)
        + 0.15 * (risk_score / 100.0)
        + 0.10 * (friction_score / 100.0)
    )
    unified_score = base * haircut * 100.0

    if posting_age_days is not None:
        unified_score *= _staleness_factor(float(posting_age_days))

    return max(0.0, min(100.0, unified_score))


def final_score_from_job_score(
    score: JobScore,
    posting_age_days: int | float | None = None,
) -> float:
    """Compute the final unified score from a ``JobScore`` pydantic object.

    Thin wrapper around :func:`calculate_unified_score` that accepts the
    structured scoring output used by the LLM backend. Shared by
    ``flows/score.py`` (via :func:`apply_scoring_formula`) and
    ``core/eval/runner.py`` so both paths agree on the number written to
    ``job_listings.unified_score``.

    Args:
        score: Validated ``JobScore`` from the scoring backend.
        posting_age_days: Days since the role was posted, derived from
            ``job_listings.posting_date`` at scoring time. ``None`` for
            sources without a publish date — the unified score then
            stays age-blind (matching legacy behaviour); the read-path
            ``_FRESHNESS_BONUS_SQL`` overlay still applies.

    Returns:
        The unified score in the 0-100 range.
    """
    return calculate_unified_score(
        {
            "match_score": score.match_score,
            "penalty_score": score.penalty_score,
            "risk_score": score.risk_score,
            "friction_score": score.friction_score,
            # Axes feed the unified formula too (post-2026-04-22 calibration).
            "role_fit": getattr(score, "role_fit", 0),
            "stack_match": getattr(score, "stack_match", 0),
            "ai_depth": getattr(score, "ai_depth", 0),
            "salary_potential": getattr(score, "salary_potential", 0),
            "growth": getattr(score, "growth", 0),
        },
        posting_age_days=posting_age_days,
    )


def calculate_tier(unified_score: float) -> str:
    """
    Calculate a tier label based on the unified score.

    Args:
        unified_score: Unified score between 0-100

    Returns:
        Tier label (S, A, B, C, D, F)
    """
    if unified_score >= 90:
        return "S"
    if unified_score >= 80:
        return "A"
    if unified_score >= 70:
        return "B"
    if unified_score >= 60:
        return "C"
    if unified_score >= 50:
        return "D"
    return "F"


def apply_scoring_formula(
    job_scores: dict,
    posting_age_days: int | float | None = None,
) -> dict:
    """Apply scoring formulas to job scores and add derived metrics.

    Args:
        job_scores: Dictionary with component scores from LLM.
        posting_age_days: Days since the role was posted, derived by the
            caller from ``job_listings.posting_date``. When supplied,
            the staleness factor folds into ``unified_score`` so the
            persisted column carries the decay snapshot. The result
            dict also exposes ``posting_age_days_at_score`` for the
            persistence layer to pin onto the ``job_scores`` row.

    Returns:
        Dictionary with additional derived metrics including
        ``unified_score``, ``tier``, ``recommendation`` and (when
        provided) ``posting_age_days_at_score``.
    """
    result = dict(job_scores)
    unified_score = calculate_unified_score(job_scores, posting_age_days)
    result["unified_score"] = unified_score
    result["tier"] = calculate_tier(unified_score)

    if unified_score >= 70:
        result["recommendation"] = "Apply"
    elif unified_score >= 50:
        result["recommendation"] = "Consider"
    else:
        result["recommendation"] = "Skip"

    if posting_age_days is not None:
        # Snapshot the age the row was scored at so the persistence
        # layer can pin it onto ``job_scores.posting_age_days_at_score``
        # — useful for audit / re-score gates without re-deriving the
        # delta against ``now()``.
        result["posting_age_days_at_score"] = float(posting_age_days)

    return result
