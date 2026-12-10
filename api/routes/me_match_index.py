"""GET /me/match_index — current user's Match Index (MT-25 Lever 4).

Read-only, auth-gated. Delegates to :func:`core.scoring.match_index.compute_match_index`.
Returns ``{"value": null}`` when the user has fewer than 3 scored jobs in
the 14-day window so the frontend pill can suppress itself gracefully.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import CurrentUser, get_current_user
from core.scoring.match_index import compute_match_index

router = APIRouter(prefix="/me", tags=["me"])


class MatchIndexResponse(BaseModel):
    """Body of ``GET /me/match_index``."""

    value: int | None


@router.get("/match_index")
async def get_match_index(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> MatchIndexResponse:
    """Return the caller's current Match Index (0-100) or null when insufficient data.

    The index is a rolling 14-day weighted average of the user's top-10
    scored jobs, normalised 0-100. ``null`` is returned when fewer than 3
    scored jobs exist in the window — the client suppresses the pill in
    that case to avoid displaying a misleading low number.

    Args:
        current_user: Authenticated session user.
        session: Per-request async DB session.

    Returns:
        ``{ "value": <int 0-100> | null }``
    """
    value = await compute_match_index(current_user.id, session)
    return MatchIndexResponse(value=value)


__all__ = ["router"]
