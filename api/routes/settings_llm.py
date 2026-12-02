"""Model-provider and service-key settings.

Route family:

- ``GET``/``PUT /settings/llm`` — the user's LLM mode: ``local`` (their own
  Ollama server), ``own_key`` (their own OpenRouter key) or ``none``. The
  key is write-only: accepted on ``PUT`` under ``own_key.key`` and never
  returned; responses carry ``own_key.key_set`` only.
- ``GET /settings/llm/local/models`` — the models an Ollama server offers.
- ``POST /settings/llm/local/test`` — send a one-line prompt to a model.
- ``GET /settings/keys`` + ``PUT /settings/keys/{service}`` — per-service
  status for every keyed service (OpenRouter, Tavily). Each runs only on
  the key the user enters here; without it the feature is off.
- ``GET /api/local-models/status`` + ``POST /api/local-models/test`` — the
  stable contract for an external UI client: the saved mode and whether it
  is usable now, and a test of a local model. They reuse the helpers above
  and serve the same in the normal API and the single image.

The ``/local`` and ``/api/local-models`` endpoints fetch a user-supplied
URL (status only in local mode). They accept only
``http``/``https`` without credentials, never follow redirects and time
out within seconds (:mod:`core.llm.local`). On a self-hosted or lite
install they are expected to reach the user's own machine.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from api.deps.auth import CurrentUser, forbid_llm_during_impersonation
from core.agents.config import user_tavily_key
from core.llm.local import (
    BACKEND_FOR_MODE,
    MODE_LOCAL,
    MODE_OWN_KEY,
    LLMMode,
    LocalModelError,
    check_local_model,
    default_local_base_url,
    list_local_models,
    llm_mode,
    normalize_base_url,
)
from core.settings_store import load_user_settings, save_user_settings

router = APIRouter(tags=["settings"])

TAVILY_NOTICE = "Search queries are sent to Tavily and may be used to train its models."


# ---------------------------------------------------------------------------
# schemas
# ---------------------------------------------------------------------------


class LocalLLMSettings(BaseModel):
    """Local model server (Ollama) as stored for the user."""

    base_url: str = Field(description="Ollama address, e.g. http://localhost:11434")
    model: str | None = Field(default=None, description="Chosen model; null = none yet")


class OwnKeyStatus(BaseModel):
    """Own-key status; the key itself is never returned."""

    key_set: bool


class LLMSettings(BaseModel):
    """``GET``/``PUT /settings/llm`` response."""

    mode: LLMMode
    local: LocalLLMSettings
    own_key: OwnKeyStatus


class LocalLLMSettingsUpdate(BaseModel):
    """Local model fields; omitted fields keep their stored value."""

    base_url: str | None = None
    model: str | None = None


class OwnKeyUpdate(BaseModel):
    """Write-only key field."""

    key: str | None = Field(
        default=None,
        description="Write-only. An empty string removes the stored key.",
        json_schema_extra={"writeOnly": True},
    )


class LLMSettingsUpdate(BaseModel):
    """``PUT /settings/llm`` request."""

    mode: LLMMode
    local: LocalLLMSettingsUpdate | None = None
    own_key: OwnKeyUpdate | None = None


class LocalModels(BaseModel):
    """``GET /settings/llm/local/models`` response."""

    models: list[str]


class LocalModelTest(BaseModel):
    """``POST /settings/llm/local/test`` request."""

    base_url: str
    model: str


class LocalModelTestResult(BaseModel):
    """``POST /settings/llm/local/test`` response."""

    ok: bool
    message: str


class ServiceKeyStatus(BaseModel):
    """One keyed service. ``enabled`` is true only with the user's own key."""

    key_set: bool
    enabled: bool
    used_for: str
    notice: str | None = None


class ServiceKeys(BaseModel):
    """``GET /settings/keys`` response: every keyed service."""

    openrouter: ServiceKeyStatus
    tavily: ServiceKeyStatus


class ServiceKeyUpdate(BaseModel):
    """``PUT /settings/keys/{service}`` request."""

    key: str = Field(
        description="Write-only. An empty string removes the stored key.",
        json_schema_extra={"writeOnly": True},
    )


class LocalModelsStatus(BaseModel):
    """``GET /api/local-models/status`` response."""

    mode: LLMMode
    available: bool = Field(description="AI features can run in the saved mode now")
    base_url: str | None = Field(description="Saved Ollama address; null = none saved")
    model: str | None = Field(description="Saved local model; null = none chosen")
    reachable: bool | None = Field(
        description="Ollama answered /v1/models; null when the mode is not local",
    )
    message: str


class LocalModelsTestRequest(BaseModel):
    """``POST /api/local-models/test`` request; null fields use saved values."""

    base_url: str | None = None
    model: str | None = None


class LocalModelsTestResult(BaseModel):
    """``POST /api/local-models/test`` response."""

    ok: bool
    message: str
    models: list[str]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _has(value: Any) -> bool:
    return bool((value or "").strip()) if isinstance(value, str) else bool(value)


def _llm_view(user: dict[str, Any]) -> LLMSettings:
    model = (user.get("llm_local_model") or "").strip() or None
    return LLMSettings(
        mode=llm_mode(user),
        local=LocalLLMSettings(
            base_url=(user.get("llm_local_base_url") or "").strip()
            or default_local_base_url(),
            model=model,
        ),
        own_key=OwnKeyStatus(key_set=_has(user.get("openrouter_api_key"))),
    )


def _keys_view(user: dict[str, Any]) -> ServiceKeys:
    or_set = _has(user.get("openrouter_api_key"))
    tv_set = user_tavily_key(user) is not None
    return ServiceKeys(
        openrouter=ServiceKeyStatus(
            key_set=or_set,
            enabled=or_set and llm_mode(user) == MODE_OWN_KEY,
            used_for="AI provider (own key)",
        ),
        tavily=ServiceKeyStatus(
            key_set=tv_set,
            enabled=tv_set,
            used_for="web search",
            notice=TAVILY_NOTICE,
        ),
    )


def _bad_request(message: str, kind: str = "invalid_settings") -> HTTPException:
    return HTTPException(
        status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail={"kind": kind, "detail": message},
    )


def _stored(user: dict[str, Any], field: str) -> str | None:
    return (user.get(field) or "").strip() or None


def _validated_base_url(base_url: str) -> str:
    """Return ``base_url`` normalised; 422 ``invalid_base_url`` when invalid."""
    try:
        return normalize_base_url(base_url)
    except LocalModelError as exc:
        raise _bad_request(str(exc), "invalid_base_url") from exc


def _listed(model: str, models: list[str]) -> bool:
    """Whether ``model`` is on the server; a bare name matches its ``:latest``."""
    return model in models or (":" not in model and f"{model}:latest" in models)


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------


@router.get("/settings/llm", response_model=LLMSettings)
async def read_llm_settings(current_user: CurrentUser) -> LLMSettings:
    """Return the user's LLM mode and local-model settings (no key)."""
    return _llm_view(load_user_settings(current_user.id))


@router.put("/settings/llm", response_model=LLMSettings)
async def write_llm_settings(
    body: LLMSettingsUpdate,
    current_user: CurrentUser,
) -> LLMSettings:
    """Switch the LLM mode; store local-model fields and the write-only key."""
    current = load_user_settings(current_user.id)
    data: dict[str, Any] = {"backend": BACKEND_FOR_MODE[body.mode]}

    if body.local is not None:
        if body.local.base_url is not None:
            try:
                data["llm_local_base_url"] = normalize_base_url(body.local.base_url)
            except LocalModelError as exc:
                raise _bad_request(str(exc), "invalid_base_url") from exc
        if body.local.model is not None:
            data["llm_local_model"] = body.local.model.strip()

    key_after = current.get("openrouter_api_key")
    if body.own_key is not None and body.own_key.key is not None:
        data["openrouter_api_key"] = body.own_key.key.strip()
        key_after = data["openrouter_api_key"]

    if body.mode == MODE_OWN_KEY and not _has(key_after):
        raise _bad_request(
            "Own-key mode needs your model-provider key: send it in own_key.key.",
            "llm_key_missing",
        )
    if body.mode == MODE_LOCAL and "llm_local_base_url" not in data:
        stored = (current.get("llm_local_base_url") or "").strip()
        if not stored:
            data["llm_local_base_url"] = normalize_base_url(default_local_base_url())

    save_user_settings(current_user.id, data)
    return _llm_view(load_user_settings(current_user.id))


@router.get("/settings/llm/local/models", response_model=LocalModels)
async def read_local_models(
    current_user: CurrentUser,
    base_url: str | None = Query(default=None, description="Ollama address"),
) -> LocalModels:
    """List the models the Ollama server at ``base_url`` offers.

    ``base_url`` defaults to the user's stored address. Answers 422 for an
    invalid address and 502 when the server cannot be reached.
    """
    target = base_url or (
        load_user_settings(current_user.id).get("llm_local_base_url")
        or default_local_base_url()
    )
    _validated_base_url(target)
    try:
        models = await list_local_models(target)
    except LocalModelError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            detail={"kind": "local_model_unreachable", "detail": str(exc)},
        ) from exc
    return LocalModels(models=models)


@router.post(
    "/settings/llm/local/test",
    response_model=LocalModelTestResult,
    # Runs a model for the user: refused while an admin impersonates.
    dependencies=[Depends(forbid_llm_during_impersonation)],
)
async def run_local_model_test(
    body: LocalModelTest,
    current_user: CurrentUser,
) -> LocalModelTestResult:
    """Send a one-line prompt to ``model`` on ``base_url``; report the outcome."""
    ok, message = await check_local_model(body.base_url, body.model)
    return LocalModelTestResult(ok=ok, message=message)


@router.get("/settings/keys", response_model=ServiceKeys)
async def read_service_keys(current_user: CurrentUser) -> ServiceKeys:
    """Return ``key_set``/``enabled`` per keyed service (keys never returned)."""
    return _keys_view(load_user_settings(current_user.id))


@router.put("/settings/keys/{service}", response_model=ServiceKeyStatus)
async def write_service_key(
    service: Literal["openrouter", "tavily"],
    body: ServiceKeyUpdate,
    current_user: CurrentUser,
) -> ServiceKeyStatus:
    """Store (or, with an empty string, remove) the user's key for ``service``."""
    column = {"openrouter": "openrouter_api_key", "tavily": "tavily_api_key"}[service]
    save_user_settings(current_user.id, {column: body.key.strip()})
    view = _keys_view(load_user_settings(current_user.id))
    return getattr(view, service)


# ---------------------------------------------------------------------------
# integration contract for an external UI client
# ---------------------------------------------------------------------------


@router.get(
    "/api/local-models/status",
    response_model=LocalModelsStatus,
    tags=["local-models"],
)
async def local_models_status(current_user: CurrentUser) -> LocalModelsStatus:
    """Return the saved LLM mode and whether AI features can run now.

    No network call unless the mode is ``local``; then one probe of
    ``<base_url>/v1/models`` with the short probe timeout. In local mode
    ``base_url`` is the address probed (saved, else the default); in the
    other modes it is the saved address or null. Never fails because the
    model server is down: ``available`` is false and ``message`` says why.
    """
    user = load_user_settings(current_user.id)
    mode = llm_mode(user)
    base_url = _stored(user, "llm_local_base_url")
    model = _stored(user, "llm_local_model")
    if mode != MODE_LOCAL:
        own_key = mode == MODE_OWN_KEY
        return LocalModelsStatus(
            mode=mode,
            available=own_key,
            base_url=base_url,
            model=model,
            reachable=None,
            message=(
                "AI features run on your own provider key."
                if own_key
                else "AI features are off: choose a local model or add your own key."
            ),
        )
    target = base_url or default_local_base_url()
    try:
        models = await list_local_models(target)
    except LocalModelError as exc:
        return LocalModelsStatus(
            mode=mode,
            available=False,
            base_url=target,
            model=model,
            reachable=False,
            message=str(exc),
        )
    if model is None:
        available, message = False, "Ollama is reachable. Choose a model."
    elif _listed(model, models):
        available, message = True, f"{model} is ready."
    else:
        available = False
        message = f"{model} is not on this Ollama server. Pull it or choose another."
    return LocalModelsStatus(
        mode=mode,
        available=available,
        base_url=target,
        model=model,
        reachable=True,
        message=message,
    )


@router.post(
    "/api/local-models/test",
    response_model=LocalModelsTestResult,
    tags=["local-models"],
    # Runs a model for the user: refused while an admin impersonates.
    dependencies=[Depends(forbid_llm_during_impersonation)],
)
async def local_models_test(
    body: LocalModelsTestRequest,
    current_user: CurrentUser,
) -> LocalModelsTestResult:
    """List the server's models, then send a one-line prompt to ``model``.

    Null ``base_url``/``model`` use the saved values (the address falls back
    to the default). An invalid address answers 422 ``invalid_base_url``
    like ``GET /settings/llm/local/models``; an unreachable server or a
    failed prompt answers 200 with ``ok: false``.
    """
    user = load_user_settings(current_user.id)
    target = _validated_base_url(
        (body.base_url or "").strip()
        or _stored(user, "llm_local_base_url")
        or default_local_base_url(),
    )
    model = (body.model or "").strip() or _stored(user, "llm_local_model")
    try:
        models = await list_local_models(target)
    except LocalModelError as exc:
        return LocalModelsTestResult(ok=False, message=str(exc), models=[])
    if model is None:
        return LocalModelsTestResult(
            ok=False, message="Choose a model first.", models=models
        )
    ok, message = await check_local_model(target, model)
    return LocalModelsTestResult(ok=ok, message=message, models=models)


__all__ = ["TAVILY_NOTICE", "router"]
