"""The caller's own settings and public source flags.

Every route resolves the request identity first, so a caller can only ever read
or change the row its transaction is stamped for. Responses are the sanitized
DTOs below; they carry no database URL, data-directory path, key, or other
server-side value.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ValidationError

from app.auth import identity
from app.demo import require_not_demo
from app.settings_store import SettingsPatch, SettingsStore, UserSettings
from app.tables.identity import User
from domain.sources.registry import list_adapters

router = APIRouter()


class SourceState(BaseModel):
    """One registry entry as the settings UI renders it.

    Built-in entries keep the original ``id``/``label``/``available``/``enabled``
    contract; the extra metadata is additive and lets the UI show every
    registered adapter, including ones this build cannot run.
    """

    id: str
    label: str
    available: bool
    enabled: bool
    description: str = ""
    reason: str | None = None
    enabled_by_default: bool = False
    base_url: str | None = None
    slug_pattern: str | None = None
    board_kind: Literal["none", "slug", "feed"] = "none"


def _store(request: Request) -> SettingsStore:
    store: SettingsStore = request.app.state.settings_store
    return store


def _invalid_settings(error: ValidationError) -> HTTPException:
    details = [
        {
            "loc": list(item["loc"]),
            "msg": item["msg"],
            "type": item["type"],
        }
        for item in error.errors(include_url=False)
    ]
    return HTTPException(
        status_code=422,
        detail=details,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/settings", response_model=UserSettings)
async def read_settings(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> UserSettings:
    response.headers["Cache-Control"] = "no-store"
    return await _store(request).get(user.id)


@router.put("/api/settings", response_model=UserSettings)
async def write_settings(
    patch: SettingsPatch,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> UserSettings:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        return await _store(request).update(user.id, patch)
    except ValidationError as error:
        raise _invalid_settings(error) from error


@router.get("/api/sources", response_model=list[SourceState])
async def list_sources(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> list[SourceState]:
    response.headers["Cache-Control"] = "no-store"
    settings = await _store(request).get(user.id)
    flags = settings.sources.model_dump()
    return [
        SourceState(
            id=entry.name,
            label=entry.label,
            available=entry.available,
            enabled=bool(flags.get(entry.name, entry.enabled_by_default)),
            description=entry.description,
            reason=None if entry.available else entry.unavailable_reason,
            enabled_by_default=entry.enabled_by_default,
            base_url=entry.base_url,
            slug_pattern=entry.slug_pattern,
            board_kind=entry.board_kind,
        )
        for entry in list_adapters()
    ]
