"""Model list, test, and per-user model-settings endpoints.

The router never creates its own transport defaults: tests install
``app.state.llm_transport`` and ``app.state.llm_resolver``, and production only
uses the explicitly configured local base URL. An authenticated deployment may
not choose or receive a local base URL. The API key is accepted on write and is
never echoed; reads report ``api_key_configured`` instead. Missing configuration
answers ``422`` and an unreachable provider ``503`` before any call is made.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, SecretStr, field_validator

from app.auth import identity
from app.demo import require_not_demo
from app.settings_store import SettingsStore
from app.tables.identity import User
from domain.llm import (
    COMPATIBLE_PROVIDER_NAMES,
    DEFAULT_APPLE_LOCAL_MODEL,
    DEFAULT_OWN_KEY_MODEL,
    OPENROUTER_ENDPOINT,
    OWN_KEY_MODEL_ALIAS,
    AppleLocalModelClient,
    BackgroundConsentConflict,
    LlmSettingsPatch,
    LlmSettingsStore,
    LlmSettingsView,
    LocalModelClient,
    ModelConfigurationError,
    ModelError,
    ModelMessage,
    ModelRequest,
    ModelUnavailable,
    ProviderName,
    UnsafeLlmPath,
    Usage,
    build_configured_client,
    configured_api_key,
    model_configuration_verified,
    supports_json_mode,
    validate_custom_base_url,
    validate_local_base_url,
)
from domain.local_models import (
    DEFAULT_LOCAL_URL,
    LOCAL_MODEL_PRESETS,
    LocalModelOption,
    model_choices,
    recommended_model,
    server_memory_gb,
)

router = APIRouter()

OPENROUTER_KEY_ENDPOINT = "https://openrouter.ai/api/v1/auth/key"
OPENROUTER_KEYS_PAGE = "https://openrouter.ai/sign-in?redirect_url=%2Fworkspace-redirect%2Fkeys"
OPENROUTER_MODELS_ENDPOINT = "https://openrouter.ai/api/v1/models?supported_parameters=tools"
HARNESS_BIN_ENV = "HIREEX_OPENROUTER_HARNESS"
HARNESS_BIN_NAME = "openrouter-harness"
HARNESS_TIMEOUT_SECONDS = 10.0
HARNESS_MAX_OUTPUT_BYTES = 64 * 1024
RECOMMENDED_MODEL_LIMIT = 5
FREE_REQUESTS_PER_DAY = 50
FREE_REQUESTS_PER_DAY_PURCHASED = 1000
FREE_REQUESTS_PER_MINUTE = 20

# ``<model-id>  ctx= 262144  tools=True  free``; only ids the settings store
# accepts are kept, because the recommendation is written back as the model.
_HARNESS_LINE = re.compile(
    r"^(?P<id>[A-Za-z0-9][A-Za-z0-9._:/-]{0,119})\s+ctx=\s*(?P<ctx>\d+)\s+"
    r"tools=(?P<tools>True|False)\b"
)

PROVIDER_LABELS: dict[ProviderName, str] = {
    "none": "No model",
    "local": "Local (Ollama)",
    "own_key": "Own key (OpenRouter)",
    "apple_local": "On-device (Apple Foundation Models)",
    "openai_compatible": "Custom OpenAI-compatible",
    "anthropic_compatible": "Custom Anthropic-compatible",
    "huggingface": "Hugging Face Inference Providers",
    "cloudflare_workers_ai": "Cloudflare Workers AI",
}


class ModelOption(BaseModel):
    id: str
    label: str


class ProviderCatalog(BaseModel):
    id: ProviderName
    label: str
    available: bool
    models: list[ModelOption]
    unavailable_reason: str | None = None
    supported: bool = True
    configured: bool = False
    verified: bool = False
    supports_json_mode: bool = False


class ModelCatalog(BaseModel):
    providers: list[ProviderCatalog]


class LocalModelOptions(BaseModel):
    models: list[LocalModelOption]
    recommended_model: str
    server_memory_gb: float | None
    reachable: bool
    error: str | None = None


class LocalModelPull(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str
    model: str
    consent: Literal[True]

    @field_validator("model")
    @classmethod
    def _model(cls, value: str) -> str:
        patch = LlmSettingsPatch(model=value)
        assert patch.model is not None
        return patch.model


class LocalModelPullResult(BaseModel):
    ok: bool
    model: str


class ModelTestResult(BaseModel):
    ok: bool
    provider: ProviderName
    model: str
    latency_ms: float
    usage: Usage


class RecommendedModel(BaseModel):
    id: str
    tools: bool
    context_length: int


KeyStatus = Literal["ok", "unauthorized", "unreachable", "not_configured"]


class KeyAllowance(BaseModel):
    """What the user's OpenRouter key reports, never the key itself."""

    configured: bool
    checked: bool
    status: KeyStatus
    limit_usd: float | None
    limit_remaining_usd: float | None
    usage_usd: float | None
    is_free_tier: bool | None
    requests_today: int
    requests_per_minute: int
    basis: Literal["key", "default"]


class ModelRecommendation(BaseModel):
    models: list[RecommendedModel]
    recommended_model: str | None
    key: KeyAllowance
    keys_url: str


class OpenRouterKeyCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_key: SecretStr

    @field_validator("api_key")
    @classmethod
    def _valid_key(cls, value: SecretStr) -> SecretStr:
        key = value.get_secret_value()
        if not key or len(key) > 4096 or not re.fullmatch(r"[!-~]+", key):
            raise ValueError("invalid OpenRouter key")
        return value


def _harness_path() -> Path | None:
    value = os.environ.get(HARNESS_BIN_ENV) or shutil.which(HARNESS_BIN_NAME)
    if not value:
        return None
    path = Path(value)
    return path if path.is_absolute() else None


def parse_harness_catalog(output: str, limit: int) -> list[RecommendedModel]:
    """Parse the harness's ``catalog list`` table; unknown lines are skipped."""

    models: list[RecommendedModel] = []
    seen: set[str] = set()
    for line in output.splitlines():
        match = _HARNESS_LINE.match(line.strip())
        if match is None or match.group("tools") != "True":
            continue
        identifier = match.group("id")
        if not identifier.endswith(":free") or identifier.count(":") != 1 or identifier in seen:
            continue
        seen.add(identifier)
        models.append(
            RecommendedModel(
                id=identifier,
                tools=True,
                context_length=int(match.group("ctx")),
            )
        )
        if len(models) >= limit:
            break
    return models


async def _lite_catalog(transport: httpx.AsyncBaseTransport | None) -> list[RecommendedModel]:
    """Stock Lite has no harness. Only Check key initiates this public request."""
    unavailable = HTTPException(
        status_code=503,
        detail="no eligible free model could be confirmed",
        headers={"Cache-Control": "no-store"},
    )
    try:
        async with (
            asyncio.timeout(HARNESS_TIMEOUT_SECONDS),
            httpx.AsyncClient(transport=transport, follow_redirects=False) as client,
            client.stream("GET", OPENROUTER_MODELS_ENDPOINT) as response,
        ):
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > 8 * 1024 * 1024:
                    raise unavailable
                body.extend(chunk)
        payload = json.loads(body)
    except (httpx.HTTPError, TimeoutError, ValueError, RecursionError):
        raise unavailable from None
    rows = payload.get("data") if isinstance(payload, dict) else None
    models: dict[str, RecommendedModel] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        identifier = row.get("id")
        context = row.get("context_length")
        supported = row.get("supported_parameters")
        pricing = row.get("pricing")
        if (
            isinstance(identifier, str)
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,114}:free", identifier)
            and type(context) is int
            and 0 < context <= 2**31 - 1
            and isinstance(supported, list)
            and "tools" in supported
            and isinstance(pricing, dict)
            and all(
                re.fullmatch(r"0(?:\.0+)?", str(pricing.get(key, "")))
                for key in ("prompt", "completion", "request")
            )
        ):
            models[identifier] = RecommendedModel(id=identifier, tools=True, context_length=context)
            if len(models) == RECOMMENDED_MODEL_LIMIT:
                break
    if not models:
        raise unavailable
    return list(models.values())


async def _run_harness_catalog(limit: int) -> list[RecommendedModel]:
    """Run the harness with a hard deadline and no inherited secret variables."""

    binary = _harness_path()
    if binary is None or not binary.is_file() or not os.access(binary, os.X_OK):
        raise HTTPException(
            status_code=503,
            detail="the free-model catalog tool is not installed",
            headers={"Cache-Control": "no-store"},
        )
    environment = {key: value for key, value in os.environ.items() if key != "OPENROUTER_API_KEY"}
    try:
        process = await asyncio.create_subprocess_exec(
            str(binary),
            "catalog",
            "list",
            "--free-only",
            "--require-tools",
            "--limit",
            str(limit),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env=environment,
        )
    except OSError:
        raise HTTPException(
            status_code=503,
            detail="the free-model catalog tool could not start",
            headers={"Cache-Control": "no-store"},
        ) from None
    try:
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=HARNESS_TIMEOUT_SECONDS)
    except TimeoutError:
        process.kill()
        await process.wait()
        raise HTTPException(
            status_code=503,
            detail="the free-model catalog check timed out",
            headers={"Cache-Control": "no-store"},
        ) from None
    text = (stdout or b"")[:HARNESS_MAX_OUTPUT_BYTES].decode("utf-8", "replace")
    models = parse_harness_catalog(text, limit)
    if not models:
        raise HTTPException(
            status_code=503,
            detail="the free-model catalog returned no tool-capable models",
            headers={"Cache-Control": "no-store"},
        )
    return models


def _optional_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _requests_today(is_free_tier: bool | None) -> int:
    # OpenRouter reports ``is_free_tier`` as false once credits were purchased,
    # which is the only signal a non-management key exposes about the lifetime
    # purchase that raises the free-model daily ceiling.
    return FREE_REQUESTS_PER_DAY_PURCHASED if is_free_tier is False else FREE_REQUESTS_PER_DAY


def _unchecked_allowance(status: KeyStatus) -> KeyAllowance:
    return KeyAllowance(
        configured=status != "not_configured",
        checked=False,
        status=status,
        limit_usd=None,
        limit_remaining_usd=None,
        usage_usd=None,
        is_free_tier=None,
        requests_today=FREE_REQUESTS_PER_DAY,
        requests_per_minute=FREE_REQUESTS_PER_MINUTE,
        basis="default",
    )


async def _check_openrouter_key(
    api_key: str, transport: httpx.AsyncBaseTransport | None
) -> KeyAllowance:
    """Ask OpenRouter what this key may spend; failures never leak the key."""

    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    try:
        async with httpx.AsyncClient(
            transport=transport, timeout=HARNESS_TIMEOUT_SECONDS, follow_redirects=False
        ) as client:
            response = await client.get(OPENROUTER_KEY_ENDPOINT, headers=headers)
    except httpx.HTTPError:
        return _unchecked_allowance("unreachable")
    if response.status_code in (401, 403):
        return _unchecked_allowance("unauthorized")
    if response.status_code != 200:
        return _unchecked_allowance("unreachable")
    try:
        payload = response.json()
    except ValueError:
        return _unchecked_allowance("unreachable")
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return _unchecked_allowance("unreachable")
    free_tier = data.get("is_free_tier")
    is_free_tier = free_tier if isinstance(free_tier, bool) else None
    return KeyAllowance(
        configured=True,
        checked=True,
        status="ok",
        limit_usd=_optional_float(data.get("limit")),
        limit_remaining_usd=_optional_float(data.get("limit_remaining")),
        usage_usd=_optional_float(data.get("usage")),
        is_free_tier=is_free_tier,
        requests_today=_requests_today(is_free_tier),
        requests_per_minute=FREE_REQUESTS_PER_MINUTE,
        basis="key",
    )


def _store(request: Request) -> LlmSettingsStore:
    settings_store: SettingsStore = request.app.state.settings_store
    return LlmSettingsStore(settings_store.data_dir)


def _http_error(error: ModelError) -> HTTPException:
    if isinstance(error, BackgroundConsentConflict):
        status = 409
    elif isinstance(error, ModelConfigurationError):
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
        stored = _store(request).read(user.id)
    except (ModelError, UnsafeLlmPath):
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None
    local_allowed = request.app.state.settings.local_single_user
    local_models = [ModelOption(id=item.id, label=item.label) for item in LOCAL_MODEL_PRESETS]
    if (
        view.provider == "local"
        and view.model
        and view.model not in {item.id for item in local_models}
    ):
        local_models.append(ModelOption(id=view.model, label=view.model))
    apple_availability = (
        await AppleLocalModelClient.availability(
            transport=_transport(request), resolver=_resolver(request)
        )
        if local_allowed
        else None
    )
    providers = [
        ProviderCatalog(id="none", label=PROVIDER_LABELS["none"], available=True, models=[]),
        ProviderCatalog(
            id="local",
            label=PROVIDER_LABELS["local"],
            available=local_allowed,
            models=local_models if local_allowed else [],
        ),
        ProviderCatalog(
            id="apple_local",
            label=PROVIDER_LABELS["apple_local"],
            available=bool(apple_availability and apple_availability.available),
            unavailable_reason=(
                apple_availability.reason if apple_availability else "local_deployment_required"
            ),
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
            available=configured_api_key(stored.model_copy(update={"provider": "own_key"}))
            is not None,
            models=[
                ModelOption(id=DEFAULT_OWN_KEY_MODEL, label="DeepSeek V4.1 Flash"),
                ModelOption(id=OWN_KEY_MODEL_ALIAS, label="DeepSeek V4.1 Flash (dated alias)"),
            ],
        ),
    ]
    for provider in sorted(COMPATIBLE_PROVIDER_NAMES):
        selected = stored.provider == provider
        configured = selected and bool(view.model and view.api_key_configured)
        providers.append(
            ProviderCatalog(
                id=provider,
                label=PROVIDER_LABELS[provider],
                available=configured,
                models=[ModelOption(id=view.model, label=view.model)]
                if selected and view.model
                else [],
                configured=configured,
                unavailable_reason=None if configured else "configuration_required",
            )
        )
    for item in providers:
        item.supports_json_mode = supports_json_mode(
            item.id, stored.model if item.id == stored.provider else None
        )
        if item.id == stored.provider:
            item.configured = item.available and item.id != "none"
            item.verified = model_configuration_verified(stored)
    return ModelCatalog(providers=providers)


@router.get("/api/llm/local/options", response_model=LocalModelOptions)
async def local_model_options(
    request: Request,
    response: Response,
    base_url: str | None = None,
    user: User = Depends(identity),
) -> LocalModelOptions:
    """Inspect the draft endpoint; never save a provider, model or address."""

    response.headers["Cache-Control"] = "no-store"
    if not request.app.state.settings.local_single_user:
        raise _http_error(ModelConfigurationError("a remote deployment cannot use a local model"))
    try:
        stored = _store(request).read(user.id)
    except UnsafeLlmPath:
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None
    endpoint = base_url or stored.local_base_url or DEFAULT_LOCAL_URL
    try:
        # Reject an invalid address; an unavailable valid server still gets presets.
        validate_local_base_url(endpoint, resolver=_resolver(request))
    except ModelError as error:
        raise _http_error(error) from None
    model_client = LocalModelClient(
        endpoint,
        transport=_transport(request),
        resolver=_resolver(request),
        timeout=5.0,
    )
    failure: str | None = None
    installed: dict[str, int] = {}
    try:
        installed = await model_client.installed_models()
    except ModelError as error:
        failure = str(error)
    finally:
        await model_client.aclose()
    memory = server_memory_gb()
    return LocalModelOptions(
        models=model_choices(installed, stored.model if stored.provider == "local" else None),
        recommended_model=recommended_model(memory),
        server_memory_gb=memory,
        reachable=failure is None,
        error=failure,
    )


@router.post("/api/llm/local/pull", response_model=LocalModelPullResult)
async def pull_local_model(
    body: LocalModelPull,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> LocalModelPullResult:
    """Download the selected model on Ollama only after the user's explicit click."""

    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    if not request.app.state.settings.local_single_user:
        raise _http_error(ModelConfigurationError("a remote deployment cannot use a local model"))
    model_client = LocalModelClient(
        body.base_url,
        transport=_transport(request),
        resolver=_resolver(request),
        timeout=300.0,
    )
    try:
        await model_client.pull_model(body.model)
    except ModelError as error:
        raise _http_error(error) from None
    finally:
        await model_client.aclose()
    return LocalModelPullResult(ok=True, model=body.model)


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
    require_not_demo(request)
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
        if patch.custom_base_url is not None:
            base = validate_custom_base_url(patch.custom_base_url)
            if not settings.local_single_user and base.startswith("http://"):
                raise ModelConfigurationError("remote model endpoints must use HTTPS")
        updated = _store(request).write(user.id, patch)
    except ModelError as error:
        raise _http_error(error) from None
    except UnsafeLlmPath:
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None
    return LlmSettingsView.from_stored(updated)


@router.post("/api/llm/test", response_model=ModelTestResult)
async def test_model(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> ModelTestResult:
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    store = _store(request)
    try:
        stored = store.read(user.id)
    except UnsafeLlmPath:
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None

    try:
        client = build_configured_client(
            stored,
            local_single_user=request.app.state.settings.local_single_user,
            transport=_transport(request),
            resolver=_resolver(request),
        )
    except ModelError as error:
        raise _http_error(error) from None

    probe = ModelRequest(
        messages=[
            ModelMessage(
                role="user",
                content="Reply with the single word OK. Do not add anything else.",
            )
        ],
        model=stored.model,
        num_ctx=stored.num_ctx,
        reasoning="off",
        max_output_tokens=64,
    )
    try:
        result = await client.complete(probe)
    except ModelError as error:
        raise _http_error(error) from None
    finally:
        await client.aclose()

    store.mark_verified(user.id, stored)
    return ModelTestResult(
        ok=True,
        provider=result.provider,
        model=result.model,
        latency_ms=result.latency_ms,
        usage=result.usage,
    )


@router.get("/api/llm/recommend", response_model=ModelRecommendation)
async def recommend_models(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> ModelRecommendation:
    """Suggest tool-capable free models and report this key's free allowance.

    The catalog is keyless; the allowance comes from the saved key through
    OpenRouter's key endpoint. Neither the key nor any request header carrying
    it is returned.
    """

    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        stored = _store(request).read(user.id)
    except (ModelError, UnsafeLlmPath):
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None

    openrouter_key = configured_api_key(stored.model_copy(update={"provider": "own_key"}))
    return await _recommend_for_key(request, openrouter_key)


@router.post("/api/llm/recommend", response_model=ModelRecommendation)
async def check_openrouter_key(
    body: OpenRouterKeyCheck,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> ModelRecommendation:
    """Check the supplied key and catalog before changing any saved settings."""
    require_not_demo(request)
    response.headers["Cache-Control"] = "no-store"
    return await _recommend_for_key(request, body.api_key.get_secret_value())


async def _recommend_for_key(request: Request, openrouter_key: str | None) -> ModelRecommendation:
    if request.method == "POST" and not os.environ.get(HARNESS_BIN_ENV) and _harness_path() is None:
        models = await _lite_catalog(_transport(request))
    else:
        models = await _run_harness_catalog(RECOMMENDED_MODEL_LIMIT)
    if openrouter_key:
        allowance = await _check_openrouter_key(openrouter_key, _transport(request))
    else:
        allowance = _unchecked_allowance("not_configured")
    return ModelRecommendation(
        models=models,
        recommended_model=models[0].id if models else None,
        key=allowance,
        keys_url=OPENROUTER_KEYS_PAGE,
    )


__all__ = ["OPENROUTER_ENDPOINT", "router"]
