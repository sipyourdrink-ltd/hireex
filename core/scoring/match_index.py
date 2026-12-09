"""Match Index computation (MT-25 Lever 4).

Pure-read, no new tables. The Match Index is a rolling 14-day weighted
average of the user's top-10 ``unified_score`` values in ``job_listings``,
normalised to 0-100. The score reflects how well the current job market
aligns with the user's profile.

Formula:
    1. Collect the top-10 ``unified_score`` values where ``updated_at``
       is within the last 14 days and ``user_action != 'skipped'``.
    2. Weight linearly by recency: the most recent score gets weight 10,
       the oldest weight 1.
    3. Normalise: ``weighted_sum / max_possible * 100`` where
       ``max_possible = 100 * sum(weights) = 100 * 55``.
    4. Clamp to [0, 100] and return as int.

If fewer than 3 scored jobs exist in the window, returns ``None`` so the
caller can suppress the pill rather than display a misleading low number.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def compute_match_index(
    user_id: UUID,
    session: AsyncSession,
    *,
    window_days: int = 14,
    top_n: int = 10,
    min_jobs: int = 3,
) -> int | None:
    """Compute the Match Index for ``user_id`` from recent ``job_listings``.

    Args:
        user_id: UUID of the user whose jobs to aggregate.
        session: Active async DB session (read-only path; no writes).
        window_days: Rolling lookback window in days (default 14).
        top_n: Number of top-scoring jobs to include (default 10).
        min_jobs: Minimum job count required to emit a result; below this
            returns ``None`` to suppress the pill (default 3).

    Returns:
        Integer Match Index in [0, 100], or ``None`` when too few scored
        jobs exist in the window.
    """
    since = datetime.now(tz=UTC) - timedelta(days=window_days)
    # MT-511: read from ``job_scores`` (per-user pivot, MT-04). The
    # legacy variant queried ``job_listings.unified_score`` and
    # ``job_listings.user_id`` — both columns are gone post migration
    # ``2026_04_25_0004`` so the previous code 500'd deterministically.
    result = await session.execute(
        text(
            """
            SELECT js.unified_score
              FROM job_scores js
              JOIN job_listings jl ON jl.id = js.job_id
             WHERE js.user_id = :uid
               AND js.unified_score IS NOT NULL
               AND js.updated_at >= :since
               AND (js.user_action IS NULL OR js.user_action <> 'skipped')
               AND (COALESCE(js.is_archived, FALSE) OR jl.is_archived) = FALSE
             ORDER BY js.unified_score DESC
             LIMIT :top_n
            """,
        ),
        {"uid": str(user_id), "since": since, "top_n": top_n},
    )
    scores = [float(r[0]) for r in result.fetchall()]
    if len(scores) < min_jobs:
        return None

    # Linear recency weights: position 0 (highest score) → weight top_n,
    # position k → weight (top_n - k). Only as many weights as scores.
    n = len(scores)
    weights = [n - k for k in range(n)]
    weighted_sum = sum(s * w for s, w in zip(scores, weights, strict=True))
    max_possible = 100.0 * sum(weights)
    index = round(weighted_sum / max_possible * 100)
    return max(0, min(100, index))


__all__ = ["compute_match_index"]
