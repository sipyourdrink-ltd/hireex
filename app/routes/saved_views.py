"""Durable per-user named job filters.

A saved view is a name plus a validated ``JobFilter`` query string, stored in
the caller's own ``UserSettings`` document. Reads and writes resolve the request
identity first, so one user can never list or delete another user's view, and
every write goes through ``SettingsStore.mutate`` under the per-user advisory
lock: a concurrent settings patch, company block or second saved view cannot
overwrite this one or leave the JSON mirror behind the committed row.

Duplicate names are rejected with ``409`` rather than silently replacing the
earlier view, so name-to-filter mapping stays unambiguous. The response DTOs
carry only the id, the validated name and the canonical query string; no
server-side path, secret or database value is exposed.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from app.auth import identity
from app.settings_store import (
    DuplicateSavedViewName,
    SavedViewQuotaExceeded,
    SettingsStore,
    UnknownSavedView,
    UserSettings,
    add_saved_view,
    canonical_saved_query,
    remove_saved_view,
)
from app.tables.identity import User

router = APIRouter()

_NO_STORE = {"Cache-Control": "no-store"}
_OPTIONAL_BODY = Body(default=None)


class SavedViewDTO(BaseModel):
    id: UUID
    name: str
    query: str


class SavedViewList(BaseModel):
    views: list[SavedViewDTO]


class SavedViewCreated(BaseModel):
    view: SavedViewDTO


class SavedViewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    query: str

    @field_validator("name")
    @classmethod
    def _trim(cls, value: str) -> str:
        return value.strip()

    @field_validator("query")
    @classmethod
    def _canonical(cls, value: str) -> str:
        return canonical_saved_query(value)


def _store(request: Request) -> SettingsStore:
    store: SettingsStore = request.app.state.settings_store
    return store


def _dto(view: Any) -> SavedViewDTO:
    return SavedViewDTO(id=view.id, name=view.name, query=view.query)


def _invalid(error: ValidationError) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail=[
            {"loc": list(item["loc"]), "msg": item["msg"], "type": item["type"]}
            for item in error.errors(include_url=False)
        ],
        headers=_NO_STORE,
    )


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Saved view not found", headers=_NO_STORE)


@router.get("/api/saved-views", response_model=SavedViewList)
async def list_saved_views(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> SavedViewList:
    response.headers.update(_NO_STORE)
    settings: UserSettings = await _store(request).get(user.id)
    return SavedViewList(views=[_dto(view) for view in settings.saved_views])


@router.post("/api/saved-views", response_model=SavedViewCreated, status_code=201)
async def create_saved_view(
    request: Request,
    response: Response,
    payload: Any = _OPTIONAL_BODY,
    user: User = Depends(identity),
) -> SavedViewCreated:
    response.headers.update(_NO_STORE)
    try:
        parsed = SavedViewRequest.model_validate(payload)
    except ValidationError as error:
        raise _invalid(error) from error
    try:
        updated = await _store(request).mutate(
            user.id,
            lambda current: add_saved_view(current, parsed.name, parsed.query),
        )
    except ValidationError as error:
        raise _invalid(error) from error
    except DuplicateSavedViewName as error:
        raise HTTPException(
            status_code=409,
            detail="A saved view with that name already exists",
            headers=_NO_STORE,
        ) from error
    except SavedViewQuotaExceeded as error:
        raise HTTPException(
            status_code=422,
            detail="Saved view quota is full",
            headers=_NO_STORE,
        ) from error
    return SavedViewCreated(view=_dto(updated.saved_views[-1]))


@router.delete("/api/saved-views/{view_id}", status_code=204)
async def delete_saved_view(
    view_id: str,
    request: Request,
    user: User = Depends(identity),
) -> Response:
    try:
        identifier = UUID(view_id)
    except ValueError as error:
        raise HTTPException(
            status_code=422,
            detail="Saved view id must be a UUID",
            headers=_NO_STORE,
        ) from error
    try:
        await _store(request).mutate(
            user.id,
            lambda current: remove_saved_view(current, identifier),
        )
    except UnknownSavedView as error:
        raise _not_found() from error
    return Response(status_code=204, headers=_NO_STORE)
