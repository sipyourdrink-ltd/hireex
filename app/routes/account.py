"""The caller's own identity, as the application actually knows it.

The response is derived from the resolved identity row and the configured auth
mode; it carries no profile fields the database does not hold.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel

from app.auth import AuthMode, auth_mode, identity
from app.config import Settings
from app.tables.identity import User

Role = Literal["owner", "member"]


class Account(BaseModel):
    id: UUID
    role: Role
    auth_mode: AuthMode
    created_at: datetime

    @classmethod
    def from_user(cls, user: User, mode: AuthMode) -> Account:
        return cls(
            id=user.id,
            role="owner" if user.is_owner else "member",
            auth_mode=mode,
            created_at=user.created_at,
        )


router = APIRouter()


@router.get("/api/account", response_model=Account)
async def account(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> Account:
    settings: Settings = request.app.state.settings
    response.headers["Cache-Control"] = "no-store"
    return Account.from_user(user, auth_mode(settings))
