"""Model list, test, and per-user model-settings endpoints.

The router never creates its own transport defaults: tests install
``app.state.llm_transport`` and ``app.state.llm_resolver``, and production only
uses the explicitly configured local base URL. An authenticated deployment may
not choose or receive a local base URL. The API key is accepted on write and is
never echoed; reads report ``api_key_configured`` instead. Missing configuration
answers ``422`` and an unreachable provider ``503`` before any call is made.
"""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from app.auth import identity
from app.settings_store import SettingsStore
from app.tables.identity import User
from domain.llm import (
    DEFAULT_APPLE_LOCAL_MODEL,
    DEFAULT_OWN_KEY_MODEL,
    OPENROUTER_ENDPOINT,
    OWN_KEY_MODEL_ALIAS,
    AppleLocalModelClient,
    LlmSettingsPatch,
    LlmSettingsStore,
    LlmSettingsView,
    LocalModelClient,
    ModelClient,
    ModelConfigurationError,
    ModelError,
    ModelMessage,
    ModelRequest,
    ModelUnavailable,
    OwnKeyClient,
    ProviderName,
    UnsafeLlmPath,
    Usage,
    validate_local_base_url,
)

router = APIRouter()

PROVIDER_LABELS: dict[ProviderName, str] = {
    "none": "No model",
    "local": "Local (Ollama)",
    "own_key": "Own key (OpenRouter)",
    "apple_local": "On-device (Apple Foundation Models)",
}


class ModelOption(BaseModel):
    id: str
    label: str


class ProviderCatalog(BaseModel):
    id: ProviderName
    label: str
    available: bool
    models: list[ModelOption]


class ModelCatalog(BaseModel):
    providers: list[ProviderCatalog]


class ModelTestResult(BaseModel):
    ok: bool
    provider: ProviderName
    model: str
    latency_ms: float
    usage: Usage


def _store(request: Request) -> LlmSettingsStore:
    settings_store: SettingsStore = request.app.state.settings_store
    return LlmSettingsStore(settings_store.data_dir)


def _http_error(error: ModelError) -> HTTPException:
    if isinstance(error, ModelConfigurationError):
        status = 422
    elif isinstance(error, ModelUnavailable):
        status = 503
    else:
        status = 502
    return HTTPException(
        status_code=status,
        detail=str(error),
        headers={"Cache-Control": "no-store"},
    )


def _resolver(request: Request) -> Any:
    return getattr(request.app.state, "llm_resolver", None)


def _transport(request: Request) -> httpx.AsyncBaseTransport | None:
    transport = getattr(request.app.state, "llm_transport", None)
    return transport if isinstance(transport, httpx.AsyncBaseTransport) else None


@router.get("/api/llm/models", response_model=ModelCatalog)
async def list_models(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> ModelCatalog:
    response.headers["Cache-Control"] = "no-store"
    try:
        view = _store(request).view(user.id)
    except (ModelError, UnsafeLlmPath):
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None
    local_allowed = request.app.state.settings.local_single_user and view.local_base_url is not None
    local_models = (
        [ModelOption(id=view.model, label=view.model)] if local_allowed and view.model else []
    )
    providers = [
        ProviderCatalog(id="none", label=PROVIDER_LABELS["none"], available=True, models=[]),
        ProviderCatalog(
            id="local",
            label=PROVIDER_LABELS["local"],
            available=local_allowed,
            models=local_models,
        ),
        ProviderCatalog(
            id="apple_local",
            label=PROVIDER_LABELS["apple_local"],
            available=request.app.state.settings.local_single_user,
            models=[
                ModelOption(
                    id=DEFAULT_APPLE_LOCAL_MODEL,
                    label="Apple Foundation Model",
                )
            ],
        ),
        ProviderCatalog(
            id="own_key",
            label=PROVIDER_LABELS["own_key"],
            available=view.api_key_configured,
            models=[
                ModelOption(id=DEFAULT_OWN_KEY_MODEL, label="DeepSeek V4.1 Flash"),
                ModelOption(id=OWN_KEY_MODEL_ALIAS, label="DeepSeek V4.1 Flash (dated alias)"),
            ],
        ),
    ]
    return ModelCatalog(providers=providers)


@router.get("/api/llm/settings", response_model=LlmSettingsView)
async def read_model_settings(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> LlmSettingsView:
    response.headers["Cache-Control"] = "no-store"
    try:
        return _store(request).view(user.id)
    except (ModelError, UnsafeLlmPath):
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None


@router.put("/api/llm/settings", response_model=LlmSettingsView)
async def write_model_settings(
    patch: LlmSettingsPatch,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> LlmSettingsView:
    response.headers["Cache-Control"] = "no-store"
    settings = request.app.state.settings
    if not settings.local_single_user and (
        patch.provider in ("local", "apple_local") or patch.local_base_url is not None
    ):
        raise HTTPException(
            status_code=422,
            detail="a remote user cannot choose a local model base URL",
            headers={"Cache-Control": "no-store"},
        )
    try:
        if patch.local_base_url is not None:
            validate_local_base_url(patch.local_base_url, resolver=_resolver(request))
        stored = _store(request).write(user.id, patch)
    except ModelError as error:
        raise _http_error(error) from None
    except UnsafeLlmPath:
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None
    return LlmSettingsView(
        provider=stored.provider,
        model=stored.model,
        local_base_url=stored.local_base_url,
        num_ctx=stored.num_ctx,
        reasoning=stored.reasoning,
        api_key_configured=stored.api_key is not None,
        updated_at=stored.updated_at,
    )


@router.post("/api/llm/test", response_model=ModelTestResult)
async def test_model(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> ModelTestResult:
    response.headers["Cache-Control"] = "no-store"
    store = _store(request)
    try:
        stored = store.read(user.id)
    except UnsafeLlmPath:
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None

    if stored.provider == "none":
        raise _http_error(ModelConfigurationError("no model provider is configured"))
    if stored.provider == "local" and not request.app.state.settings.local_single_user:
        raise _http_error(ModelConfigurationError("a remote deployment cannot use a local model"))
    if stored.provider == "apple_local" and not request.app.state.settings.local_single_user:
        raise _http_error(
            ModelConfigurationError("a remote deployment cannot use an on-device model")
        )
    if stored.provider == "own_key" and not stored.api_key:
        raise _http_error(ModelConfigurationError("an OpenRouter API key is required"))
    if stored.provider == "local" and not stored.local_base_url:
        raise _http_error(ModelConfigurationError("a local base URL is required"))
    if stored.provider == "local" and not stored.model:
        raise _http_error(ModelConfigurationError("a local model name is required"))

    client: ModelClient
    if stored.provider == "local":
        client = LocalModelClient(
            stored.local_base_url or "",
            transport=_transport(request),
            resolver=_resolver(request),
        )
    elif stored.provider == "apple_local":
        client = AppleLocalModelClient()
    else:
        client = OwnKeyClient(
            stored.api_key or "",
            model=stored.model,
            transport=_transport(request),
        )

    probe = ModelRequest(
        messages=[
            ModelMessage(
                role="user",
                content="Reply with the single word OK. Do not add anything else.",
            )
        ],
        model=stored.model,
        num_ctx=stored.num_ctx,
        reasoning=stored.reasoning,
        max_output_tokens=16,
    )
    try:
        result = await client.complete(probe)
    except ModelError as error:
        raise _http_error(error) from None
    finally:
        await client.aclose()

    return ModelTestResult(
        ok=True,
        provider=result.provider,
        model=result.model,
        latency_ms=result.latency_ms,
        usage=result.usage,
    )


__all__ = ["OPENROUTER_ENDPOINT", "router"]
