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
import os
import re
import shutil
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from app.auth import identity
from app.demo import require_not_demo
from app.settings_store import SettingsStore
from app.tables.identity import User
from domain.llm import (
    CUSTOM_PROVIDER_NAMES,
    DEFAULT_APPLE_LOCAL_MODEL,
    DEFAULT_OWN_KEY_MODEL,
    OPENROUTER_ENDPOINT,
    OWN_KEY_MODEL_ALIAS,
    AnthropicCompatibleClient,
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
    OpenAiCompatibleClient,
    OwnKeyClient,
    ProviderName,
    UnsafeLlmPath,
    Usage,
    validate_custom_base_url,
    validate_local_base_url,
)
from domain.local_models import pull_model as _pull_model
from domain.local_models import recommendations_payload

router = APIRouter()

OPENROUTER_KEY_ENDPOINT = "https://openrouter.ai/api/v1/auth/key"
OPENROUTER_KEYS_PAGE = "https://openrouter.ai/sign-in?redirect_url=%2Fworkspace-redirect%2Fkeys"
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


class LocalHardwareSnapshot(BaseModel):
    platform: str
    machine: str
    cpu_count: int
    memory_gb: float | None
    supports_local_model: bool


class LocalRecommendations(BaseModel):
    hardware: LocalHardwareSnapshot
    recommended_model: str
    reason: str
    requires_pull: bool
    requires_confirmation: bool
    known_models: list[str]
    ollama_installed: bool


class LocalPullRequest(BaseModel):
    model: str
    confirm: bool = False


class LocalPullResult(BaseModel):
    ok: bool
    status: str
    model: str | None
    message: str | None = None


def _harness_path() -> Path | None:
    """Fixed trusted catalog binary: absolute env override, else ``PATH`` lookup.

    No request input can select the executable. A ``PATH`` hit is accepted
    only when it is already absolute, so a relative ``PATH`` entry (which
    could resolve inside the working directory) is ignored rather than
    silently downgraded. Returns ``None`` when nothing usable is installed.
    """

    override = os.environ.get(HARNESS_BIN_ENV)
    if override:
        return Path(override)
    found = shutil.which(HARNESS_BIN_NAME)
    if found is None:
        return None
    candidate = Path(found)
    return candidate if candidate.is_absolute() else None


def parse_harness_catalog(output: str, limit: int) -> list[RecommendedModel]:
    """Parse the harness's ``catalog list`` table; unknown lines are skipped."""

    models: list[RecommendedModel] = []
    seen: set[str] = set()
    for line in output.splitlines():
        match = _HARNESS_LINE.match(line.strip())
        if match is None or match.group("tools") != "True":
            continue
        identifier = match.group("id")
        if identifier in seen:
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
        ProviderCatalog(
            id="openai_compatible",
            label=PROVIDER_LABELS["openai_compatible"],
            available=view.provider == "openai_compatible"
            and view.custom_base_url is not None
            and view.api_key_configured,
            models=(
                [ModelOption(id=view.model, label=view.model)]
                if view.provider == "openai_compatible" and view.model
                else []
            ),
        ),
        ProviderCatalog(
            id="anthropic_compatible",
            label=PROVIDER_LABELS["anthropic_compatible"],
            available=view.provider == "anthropic_compatible"
            and view.custom_base_url is not None
            and view.api_key_configured,
            models=(
                [ModelOption(id=view.model, label=view.model)]
                if view.provider == "anthropic_compatible" and view.model
                else []
            ),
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
            validate_custom_base_url(patch.custom_base_url, resolver=_resolver(request))
        stored = _store(request).write(user.id, patch)
    except ModelError as error:
        raise _http_error(error) from None
    except UnsafeLlmPath:
        raise HTTPException(status_code=500, detail="model settings are unavailable") from None
    return LlmSettingsView(
        provider=stored.provider,
        model=stored.model,
        local_base_url=stored.local_base_url,
        custom_base_url=stored.custom_base_url,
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
    require_not_demo(request)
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
    if stored.provider in CUSTOM_PROVIDER_NAMES:
        if not stored.custom_base_url:
            raise _http_error(ModelConfigurationError("a custom base URL is required"))
        if not stored.model:
            raise _http_error(ModelConfigurationError("a model name is required"))
        if not stored.api_key:
            raise _http_error(ModelConfigurationError("an API key is required"))

    client: ModelClient
    if stored.provider == "local":
        client = LocalModelClient(
            stored.local_base_url or "",
            transport=_transport(request),
            resolver=_resolver(request),
        )
    elif stored.provider == "apple_local":
        client = AppleLocalModelClient()
    elif stored.provider == "openai_compatible":
        client = OpenAiCompatibleClient(
            stored.api_key or "",
            stored.custom_base_url or "",
            model=stored.model,
            transport=_transport(request),
            resolver=_resolver(request),
        )
    elif stored.provider == "anthropic_compatible":
        client = AnthropicCompatibleClient(
            stored.api_key or "",
            stored.custom_base_url or "",
            model=stored.model,
            transport=_transport(request),
            resolver=_resolver(request),
        )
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
        reasoning="off",
        max_output_tokens=64,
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

    models = await _run_harness_catalog(RECOMMENDED_MODEL_LIMIT)
    if stored.provider == "own_key" and stored.api_key:
        allowance = await _check_openrouter_key(stored.api_key, _transport(request))
    else:
        allowance = _unchecked_allowance("not_configured")
    return ModelRecommendation(
        models=models,
        recommended_model=models[0].id if models else None,
        key=allowance,
        keys_url=OPENROUTER_KEYS_PAGE,
    )


def _require_local_single_user(request: Request) -> None:
    if not request.app.state.settings.local_single_user:
        raise HTTPException(
            status_code=422,
            detail="local model setup is available in local single-user mode only",
            headers={"Cache-Control": "no-store"},
        )


def _local_pull_runner(request: Request) -> Any:
    """Test seam: ``app.state.local_pull_runner`` when a test installs one."""

    runner = getattr(request.app.state, "local_pull_runner", None)
    return runner if callable(runner) else None


@router.get("/api/llm/local/recommendations", response_model=LocalRecommendations)
async def local_recommendations(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> LocalRecommendations:
    """Hardware snapshot + memory-tier recommendation; never pulls anything."""

    _require_local_single_user(request)
    response.headers["Cache-Control"] = "no-store"
    payload = recommendations_payload()
    hardware = payload["hardware"]
    return LocalRecommendations(
        hardware=LocalHardwareSnapshot(
            platform=str(hardware["platform"]),
            machine=str(hardware["machine"]),
            cpu_count=int(hardware["cpu_count"]),
            memory_gb=hardware["memory_gb"],
            supports_local_model=bool(hardware["supports_local_model"]),
        ),
        recommended_model=str(payload["recommended_model"]),
        reason=str(payload["reason"]),
        requires_pull=bool(payload["requires_pull"]),
        requires_confirmation=bool(payload["requires_confirmation"]),
        known_models=[str(model) for model in payload["known_models"]],
        ollama_installed=bool(payload["ollama_installed"]),
    )


@router.post("/api/llm/local/pull", response_model=LocalPullResult)
async def local_pull(
    body: LocalPullRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> LocalPullResult:
    """Download one allowlisted model after explicit confirmation.

    No provider/model fallback: the exact allowlisted ``model`` is pulled
    once, or a safe status explains why not. Pulling never changes the
    saved provider/model settings -- that stays a separate explicit Save.
    """

    require_not_demo(request)
    _require_local_single_user(request)
    response.headers["Cache-Control"] = "no-store"
    if body.confirm is not True:
        return LocalPullResult(
            ok=False,
            status="confirmation_required",
            model=body.model,
            message="confirm=true is required to download the model",
        )
    result = await _pull_model(body.model, runner=_local_pull_runner(request))
    return LocalPullResult(
        ok=bool(result.get("ok")),
        status=str(result.get("status", "failed")),
        model=result.get("model") if isinstance(result.get("model"), str) else None,
        message=result.get("message") if isinstance(result.get("message"), str) else None,
    )


__all__ = ["OPENROUTER_ENDPOINT", "router"]
