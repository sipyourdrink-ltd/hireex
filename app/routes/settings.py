"""The caller's own settings and public source flags.

Every route resolves the request identity first, so a caller can only ever read
or change the row its transaction is stamped for. Responses are the sanitized
DTOs below; they carry no database URL, data-directory path, key, or other
server-side value.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ValidationError

from app.auth import identity
from app.routes.setup import AVAILABLE_SOURCES
from app.settings_store import SettingsPatch, SettingsStore, UserSettings
from app.tables.identity import User

router = APIRouter()


class SourceState(BaseModel):
    id: str
    label: str
    available: bool
    enabled: bool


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
            id=source_id,
            label=label,
            available=True,
            enabled=bool(flags[source_id]),
        )
        for source_id, label in AVAILABLE_SOURCES
    ]
