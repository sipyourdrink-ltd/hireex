"""The caller's typed candidate profile, including raw TOML import/export.

Every route resolves identity first and delegates to the per-user profile store.
Responses contain only the sanitized typed profile, its version, or a diff; no
data-directory path, raw private value, or parser echo is ever returned. Import
is a dry run unless the caller explicitly sets ``dry_run`` to false. A committed
import uses the body's ``expected_version`` when supplied; otherwise it uses the
TOML ``version = N`` value when present. If both are absent the commit is
unconditional by design. A supplied or TOML-derived version that is stale is
rejected with ``409`` instead of overwriting a newer correction.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError

from app.auth import identity
from app.demo import require_not_demo
from app.profile_store import (
    ProfileImportResult,
    ProfileLimitError,
    ProfileSnapshot,
    ProfileStore,
    ProfileTomlError,
    ProfileVersionConflict,
)
from app.tables.identity import User
from domain.profile import ProfilePatch

router = APIRouter()
MAX_BODY_BYTES = 64 * 1024


class ProfileImportRequest(BaseModel):
    """Raw TOML plus an explicit commit switch and optional version guard."""

    model_config = ConfigDict(extra="forbid")

    toml: str
    dry_run: StrictBool = True
    expected_version: StrictInt | None = Field(default=None, ge=0)


class BackupState(BaseModel):
    """The caller's persisted backup preference."""

    model_config = ConfigDict(extra="forbid")

    backup_enabled: bool


def _store(request: Request) -> ProfileStore:
    store: ProfileStore = request.app.state.profile_store
    return store


def _invalid(error: ValidationError) -> HTTPException:
    details = [
        {
            "loc": list(item["loc"]),
            "msg": item["msg"],
            "type": item["type"],
        }
        for item in error.errors(include_url=False)
    ]
    return HTTPException(status_code=422, detail=details, headers={"Cache-Control": "no-store"})


def _conflict(error: ProfileVersionConflict) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "error": "profile_version_conflict",
            "expected_version": error.expected,
            "current_version": error.current,
        },
        headers={"Cache-Control": "no-store"},
    )


async def limit_body(request: Request) -> None:
    """Refuse any request body above the 64 KiB cap before parsing it."""

    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(
            status_code=413,
            detail="request body exceeds 64 KiB",
            headers={"Cache-Control": "no-store"},
        )


@router.get("/api/settings/profile", response_model=ProfileSnapshot)
async def read_profile(
    request: Request, response: Response, user: User = Depends(identity)
) -> ProfileSnapshot:
    response.headers["Cache-Control"] = "no-store"
    return await _store(request).get(user.id)


@router.put("/api/settings/profile", response_model=ProfileSnapshot)
async def write_profile(
    patch: ProfilePatch,
    request: Request,
    response: Response,
    user: User = Depends(identity),
    _: None = Depends(limit_body),
) -> ProfileSnapshot:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        return await _store(request).update(user.id, patch)
    except ValidationError as error:
        raise _invalid(error) from error
    except ProfileVersionConflict as error:
        raise _conflict(error) from error
    except ProfileLimitError as error:
        raise HTTPException(
            status_code=422, detail=str(error), headers={"Cache-Control": "no-store"}
        ) from error


def _limit_error(error: ProfileLimitError) -> HTTPException:
    return HTTPException(status_code=422, detail=str(error), headers={"Cache-Control": "no-store"})


def _toml_response(rendered: str, version: int) -> Response:
    return Response(
        content=rendered,
        media_type="application/toml",
        headers={
            "Cache-Control": "no-store",
            "X-Profile-Version": str(version),
        },
    )


@router.post("/api/settings/profile/export")
async def export_profile(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> Response:
    response.headers["Cache-Control"] = "no-store"
    try:
        rendered, version = await _store(request).export_toml(user.id)
    except ProfileLimitError as error:
        raise _limit_error(error) from error
    return _toml_response(rendered, version)


async def _import_result(
    store: ProfileStore, user: User, body: ProfileImportRequest
) -> ProfileImportResult:
    try:
        return await store.import_toml(
            user.id,
            body.toml,
            dry_run=body.dry_run,
            expected_version=body.expected_version,
        )
    except ValidationError as error:
        raise _invalid(error) from error
    except ProfileTomlError:
        raise HTTPException(
            status_code=422,
            detail="TOML document is invalid",
            headers={"Cache-Control": "no-store"},
        ) from None
    except ProfileLimitError as error:
        raise HTTPException(
            status_code=422, detail=str(error), headers={"Cache-Control": "no-store"}
        ) from error
    except ProfileVersionConflict as error:
        raise _conflict(error) from error


@router.post("/api/settings/profile/import", response_model=ProfileImportResult)
async def import_profile(
    body: ProfileImportRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
    _: None = Depends(limit_body),
) -> ProfileImportResult:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    return await _import_result(_store(request), user, body)


@router.get("/api/profile")
async def read_raw_profile(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> Response:
    response.headers["Cache-Control"] = "no-store"
    try:
        rendered, version = await _store(request).export_toml(user.id)
    except ProfileLimitError as error:
        raise _limit_error(error) from error
    return _toml_response(rendered, version)


@router.post("/api/profile", response_model=ProfileImportResult)
async def write_raw_profile(
    body: ProfileImportRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
    _: None = Depends(limit_body),
) -> ProfileImportResult:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    return await _import_result(_store(request), user, body)


@router.delete("/api/settings/profile/backup", response_model=BackupState)
async def disable_backup(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> BackupState:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    enabled = await _store(request).set_backup_enabled(user.id, False)
    return BackupState(backup_enabled=enabled)


@router.put("/api/settings/profile/backup", response_model=BackupState)
async def enable_backup(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> BackupState:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    enabled = await _store(request).set_backup_enabled(user.id, True)
    return BackupState(backup_enabled=enabled)
