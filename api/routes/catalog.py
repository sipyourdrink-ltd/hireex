"""Catalog routes: upstream provider metadata (OpenRouter models).

Thin proxy over the OpenRouter public ``/models`` endpoint with in-memory
TTL caching. The settings page uses this to populate a typeahead
dropdown; caching avoids hammering the upstream on every keystroke.

The catalog is considered public data — no API key is required to list
models — but we still serve it via our own API so the web client stays
origin-locked to its own backend.
"""

from __future__ import annotations

import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
import httpx

from api.deps.auth import get_current_user
from core.db.models import User

router = APIRouter(tags=["catalog"])

_OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
_CACHE_TTL_SECONDS = 300

_cache: dict[str, Any] = {"data": None, "expires_at": 0.0}


async def _fetch_openrouter_models() -> list[dict[str, Any]]:
    now = time.time()
    if _cache["data"] is not None and now < _cache["expires_at"]:
        return _cache["data"]  # type: ignore[return-value]
    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            response = await client.get(_OPENROUTER_MODELS_URL)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=502,
                detail=f"upstream OpenRouter /models failed: {exc}",
            ) from exc
    payload = response.json()
    models = payload.get("data", []) if isinstance(payload, dict) else []
    _cache["data"] = models
    _cache["expires_at"] = now + _CACHE_TTL_SECONDS
    return models


def _is_free_model(model: dict[str, Any]) -> bool:
    """Return ``True`` if both prompt and completion pricing are zero."""
    model_id = str(model.get("id", "")).lower()
    if model_id.endswith(":free"):
        return True
    pricing = model.get("pricing") or {}
    if not isinstance(pricing, dict):
        return False
    try:
        prompt_cost = float(pricing.get("prompt", 0) or 0)
        completion_cost = float(pricing.get("completion", 0) or 0)
    except (TypeError, ValueError):
        return False
    # Cost is non-negative — use ``<= 0.0`` instead of float-equality
    # so a stray ``-0.0`` / parsing artefact still classifies as free
    # (Sonar S1244).
    return prompt_cost <= 0.0 and completion_cost <= 0.0


@router.get("/sources")
async def list_sources(
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """Job sources and agent signal channels with this user's state.

    Consumed by the Settings UI (T-405) to render the per-source
    toggle grid. MT-112: scope ``describe_sources`` to the caller so
    per-tenant ``source_enabled`` overrides actually appear in the UI.

    ``data``: the job sources this build ships (Greenhouse, Lever, Ashby,
    Remote OK), each ``{id, name, display_name, label, enabled, needs_key,
    requires_auth, default_on, attribution}``; ``available`` and ``enabled``
    list their ids; ``signals``: the discovery agent's signal channels,
    separate from the job sources, each ``{id, display_name, enabled,
    needs_key, attribution}``. Every source is off until the user turns it on
    (``POST /settings`` with ``source_enabled``). No network call.
    """
    from core.agents.signal_catalog import describe_signals
    from core.settings_store import load_user_settings
    from core.sources import describe_sources

    sources = describe_sources(user_id=current_user.id)
    return {
        "data": sources,
        "available": [s["id"] for s in sources],
        "enabled": [s["id"] for s in sources if s["enabled"]],
        "signals": describe_signals(load_user_settings(current_user.id)),
    }


@router.get(
    "/openrouter/models",
    responses={
        409: {"description": "The caller is not in own-key mode."},
        502: {"description": "Upstream OpenRouter /models call failed."},
    },
)
async def list_openrouter_models(
    current_user: Annotated[User, Depends(get_current_user)],
    free_only: Annotated[
        bool,
        Query(description="Only return models with zero prompt + completion pricing."),
    ] = False,
    search: Annotated[
        str | None,
        Query(description="Case-insensitive substring match against id + name."),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=2000)] = 500,
) -> dict[str, Any]:
    """Return the OpenRouter models catalog, optionally filtered.

    Only in own-key mode (review round 2): for a local-model or no-key user
    the route answers 409 ``catalog_needs_own_key`` and makes no call to
    the provider.
    """
    from core.llm.local import MODE_OWN_KEY, llm_mode
    from core.settings_store import load_user_settings

    if llm_mode(load_user_settings(current_user.id)) != MODE_OWN_KEY:
        raise HTTPException(
            409,
            detail={
                "kind": "catalog_needs_own_key",
                "detail": "The provider's model list is shown in own-key mode only.",
            },
        )
    models = await _fetch_openrouter_models()

    if free_only:
        models = [m for m in models if _is_free_model(m)]

    if search:
        needle = search.strip().lower()
        if needle:
            models = [
                m
                for m in models
                if needle in str(m.get("id", "")).lower()
                or needle in str(m.get("name", "")).lower()
            ]

    return {
        "data": models[:limit],
        "total": len(models),
        "free_only": free_only,
        "search": search,
    }
