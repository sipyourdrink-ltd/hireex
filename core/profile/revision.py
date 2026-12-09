"""Profile-revision bump helper (MT-557).

The ``users.profile_revision`` counter gates the score-reuse path —
``flows/score._get_unscored_jobs_impl`` re-scores any ``job_scores``
row whose ``profile_revision`` lags the user's. The legacy code only
bumped the counter inside ``recompute_user_embedding``; if fastembed
failed to load (cold start, missing model file) the wrapping
try/except swallowed both the embedding AND the revision bump,
leaving the user's stale scores wedged forever.

This module provides a *standalone* bump that every profile-mutating
commit MUST call, before the embedding refresh attempt. Embedding
remains best-effort; the revision bump is load-bearing for cache
invalidation and runs first.
"""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


async def bump_user_revision(
    session: AsyncSession,
    *,
    user_id: UUID | str,
) -> int | None:
    """Atomically increment ``users.profile_revision`` for ``user_id``.

    Args:
        session: Async SQLAlchemy session; caller owns commit.
        user_id: ``users.id`` of the user whose revision to advance.
            Both UUID and str are accepted (the latter for CLI paths).

    Returns:
        The new ``profile_revision`` value, or ``None`` when the user
        row does not exist (admin script bug — log + return).
    """
    result = await session.execute(
        text(
            "UPDATE users "
            "   SET profile_revision = profile_revision + 1 "
            " WHERE id = :uid "
            "RETURNING profile_revision",
        ),
        {"uid": str(user_id)},
    )
    row = result.first()
    if row is None:
        log.warning(
            "profile.revision_bump_user_missing user_id=%s",
            user_id,
        )
        return None
    new_rev = int(row[0])
    log.info(
        "profile.revision_bumped user_id=%s new_revision=%d",
        user_id,
        new_rev,
    )
    return new_rev


__all__ = ["bump_user_revision"]
