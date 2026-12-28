"""The caller's own settings and public source flags.

Every route resolves the request identity first, so a caller can only ever read
or change the row its transaction is stamped for. Responses are the sanitized
DTOs below; they carry no database URL, data-directory path, key, or other
server-side value.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError

from app.auth import identity
from app.demo import require_not_demo
from app.pack_subscription import PackSubscriptionConfig, PackSubscriptionStatus
from app.services.pack_subscriptions import PackSubscriptionConflict, PackSubscriptions
from app.services.source_sync import resting_sources
from app.settings_store import SettingsPatch, SettingsStore, SourceBoardsConflict, UserSettings
from app.tables.identity import User
from domain.llm import LlmSettingsStore, ModelError, RemoteCvConsentTarget, UnsafeLlmPath
from domain.packs.index import Fingerprint
from domain.sources.registry import list_adapters

router = APIRouter()


class SettingsWithCvTarget(UserSettings):
    """The MCP read view adds only the public destination, never the model key."""

    remote_cv_consent_for: RemoteCvConsentTarget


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
    # Set while the source rests after refusing a request.
    resting_until: datetime | None = None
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


@router.get(
    "/api/settings",
    response_model=UserSettings | SettingsWithCvTarget,
    response_model_exclude={"pack_subscription"},
)
async def read_settings(
    request: Request,
    response: Response,
    user: User = Depends(identity),
    include_cv_target: bool = False,
) -> UserSettings:
    response.headers["Cache-Control"] = "no-store"
    store = _store(request)
    settings = await store.get(user.id)
    if not include_cv_target:
        return settings
    try:
        view = LlmSettingsStore(store.data_dir).view(user.id)
    except (ModelError, UnsafeLlmPath):
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None
    target = RemoteCvConsentTarget.from_settings(view) if view.api_key_configured else None
    if target is None:
        return settings
    return SettingsWithCvTarget(**settings.model_dump(), remote_cv_consent_for=target)


@router.put(
    "/api/settings", response_model=UserSettings, response_model_exclude={"pack_subscription"}
)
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
    except SourceBoardsConflict as error:
        raise HTTPException(
            status_code=409,
            detail=str(error),
            headers={"Cache-Control": "no-store"},
        ) from error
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
    resting = await resting_sources([entry.name for entry in list_adapters()], datetime.now(UTC))
    return [
        SourceState(
            id=entry.name,
            label=entry.label,
            available=entry.available,
            enabled=bool(flags.get(entry.name, entry.enabled_by_default)),
            description=entry.description,
            reason=None if entry.available else entry.unavailable_reason,
            resting_until=resting.get(entry.name),
            enabled_by_default=entry.enabled_by_default,
            base_url=entry.base_url,
            slug_pattern=entry.slug_pattern,
            board_kind=entry.board_kind,
        )
        for entry in list_adapters()
    ]


def _subscriptions(request: Request) -> PackSubscriptions:
    service: PackSubscriptions = request.app.state.pack_subscriptions
    return service


class RemovePackSubscription(BaseModel):
    model_config = ConfigDict(extra="forbid")
    keep_imported: StrictBool


class ConfirmPackSubscription(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_publisher_key: Fingerprint
    preview_id: UUID


@router.get("/api/settings/pack-subscription", response_model=PackSubscriptionStatus | None)
async def read_pack_subscription(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> PackSubscriptionStatus | None:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    return await _subscriptions(request).get(user.id)


@router.put("/api/settings/pack-subscription", response_model=PackSubscriptionStatus)
async def configure_pack_subscription(
    config: PackSubscriptionConfig,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> PackSubscriptionStatus:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    return await _subscriptions(request).configure(user.id, config)


@router.post(
    "/api/settings/pack-subscription/refresh", response_model=PackSubscriptionStatus | None
)
async def refresh_pack_subscription(
    request: Request,
    response: Response,
    user: User = Depends(identity),
    confirmation: ConfirmPackSubscription | None = None,
) -> PackSubscriptionStatus | None:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    service = _subscriptions(request)
    if confirmation is None:
        return await service.refresh(user.id)
    try:
        return await service.refresh(
            user.id,
            confirm_publisher_key=confirmation.confirm_publisher_key,
            preview_id=confirmation.preview_id,
        )
    except PackSubscriptionConflict as error:
        raise HTTPException(
            status_code=409, detail=str(error), headers={"Cache-Control": "no-store"}
        ) from error


@router.delete(
    "/api/settings/pack-subscription/preview", response_model=PackSubscriptionStatus | None
)
async def cancel_pack_subscription_preview(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> PackSubscriptionStatus | None:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    return await _subscriptions(request).cancel_preview(user.id)


@router.delete("/api/settings/pack-subscription", status_code=204)
async def remove_pack_subscription(
    selection: RemovePackSubscription,
    request: Request,
    user: User = Depends(identity),
) -> Response:
    require_not_demo(request)
    await _subscriptions(request).remove(user.id, keep_imported=selection.keep_imported)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
