"""Narrow MCP setup tools backed by application services.

The setup server can read the caller's settings, choose job sources, check
hardware and recommend a local model, pull a model only after explicit
confirmation, set up a CV only when the owner chose local model processing, and
start discovery through the same engine the UI uses. No tool accepts a URL, a
path, a credential, or another user's id, and no tool returns an API key or CV
text. Arguments are validated with ``extra="forbid"``, so an unexpected key such
as ``url`` is refused before any work happens.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import text

from app.config import Settings as RuntimeSettings
from app.db import session_scope
from app.profile_store import ProfileStore, ProfileVersionConflict
from app.services.discovery import DiscoveryService, start_discovery
from app.settings_store import SOURCE_NAMES, SettingsPatch, SettingsStore, UserSettings
from app.tables.identity import get_or_create_owner
from domain.llm import LlmSettingsStore
from domain.profile import CandidateProfile

MAX_CV_BYTES = 64 * 1024
MAX_PULL_SECONDS = 300.0
_MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}")

ModelPuller = Callable[[str], Awaitable[dict[str, Any]]]


class ToolError(Exception):
    """A tool refused the call; the message is safe to show the operator."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class UnknownTool(ToolError):
    def __init__(self, name: str) -> None:
        super().__init__("unknown_tool", f"unknown tool: {name}")


@dataclass
class McpContext:
    """Explicit dependencies; no ambient configuration is read by a tool."""

    settings: RuntimeSettings
    settings_store: SettingsStore
    profile_store: ProfileStore
    discovery: DiscoveryService | None = None
    puller: ModelPuller | None = None
    readiness: Callable[[], bool] | None = None


class _Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _PullModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    confirm: bool = False

    def checked_model(self) -> str:
        if (
            not _MODEL_PATTERN.fullmatch(self.model)
            or "://" in self.model
            or self.model.lower().startswith(("http", "ftp"))
        ):
            raise ToolError("invalid_params", "model name is malformed")
        return self.model


class _SetupCv(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profile: dict[str, Any]
    expected_version: int | None = None


class _ChooseSources(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: dict[str, bool]


class _StartDiscovery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["lite", "standard"] = "lite"


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "status",
        "description": "Report database readiness, mode, model configuration and source state.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "hardware_check",
        "description": "Report local CPU, memory and whether this machine can run a local model.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "recommend_model",
        "description": "Recommend a local model for this machine's measured memory.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "pull_model",
        "description": (
            "Pull a local model. Requires confirm=true; no URL or arbitrary source is "
            "accepted."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "model": {"type": "string", "maxLength": 120},
                "confirm": {"type": "boolean", "default": False},
            },
            "required": ["model"],
            "additionalProperties": False,
        },
    },
    {
        "name": "setup_cv",
        "description": (
            "Store a structured CV profile. Refused unless local model processing is "
            "approved; never returns the CV text."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "profile": {"type": "object"},
                "expected_version": {"type": "integer", "minimum": 0},
            },
            "required": ["profile"],
            "additionalProperties": False,
        },
    },
    {
        "name": "read_settings",
        "description": "Read the caller's settings and enabled sources; never returns keys.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "choose_sources",
        "description": "Enable or disable job sources. All sources start disabled.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sources": {
                    "type": "object",
                    "additionalProperties": {"type": "boolean"},
                }
            },
            "required": ["sources"],
            "additionalProperties": False,
        },
    },
    {
        "name": "start_discovery",
        "description": (
            "Queue a discovery/ingest run through the shared engine; an open run is "
            "returned instead of a second one."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["lite", "standard"], "default": "lite"}
            },
            "additionalProperties": False,
        },
    },
]

_ARGUMENTS: dict[str, type[BaseModel]] = {
    "status": _Empty,
    "hardware_check": _Empty,
    "recommend_model": _Empty,
    "pull_model": _PullModel,
    "setup_cv": _SetupCv,
    "read_settings": _Empty,
    "choose_sources": _ChooseSources,
    "start_discovery": _StartDiscovery,
}


async def _owner(context: McpContext) -> Any:
    if not context.settings.local_single_user:
        raise ToolError(
            "local_mode_required",
            "the MCP setup server is available in local mode only",
        )
    async with session_scope() as session:
        return await get_or_create_owner(session)


def _memory_bytes() -> int | None:
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError):
        return None
    if not isinstance(pages, int) or not isinstance(page_size, int):
        return None
    return pages * page_size


def _hardware() -> dict[str, Any]:
    memory = _memory_bytes()
    memory_gb = round(memory / (1024**3), 1) if memory else None
    cpu_count = os.cpu_count() or 0
    return {
        "platform": platform.system(),
        "machine": platform.machine(),
        "cpu_count": cpu_count,
        "memory_gb": memory_gb,
        "supports_local_model": bool(memory_gb and memory_gb >= 8 and cpu_count >= 4),
    }


def _recommendation() -> dict[str, Any]:
    memory_gb = _hardware()["memory_gb"] or 0
    if memory_gb >= 32:
        model, reason = "qwen2.5:14b-instruct", "32 GB or more of memory"
    elif memory_gb >= 16:
        model, reason = "qwen2.5:7b-instruct", "16 GB or more of memory"
    elif memory_gb >= 8:
        model, reason = "qwen2.5:3b-instruct", "at least 8 GB of memory"
    else:
        model, reason = "qwen2.5:1.5b-instruct", "less than 8 GB of memory"
    return {
        "model": model,
        "reason": reason,
        "requires_pull": True,
        "requires_confirmation": True,
    }


async def _status(context: McpContext) -> dict[str, Any]:
    if not context.settings.local_single_user:
        raise ToolError(
            "local_mode_required",
            "the MCP setup server is available in local mode only",
        )
    try:
        async with session_scope() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        return {
            "database": "unavailable",
            "mode": "local",
            "ready": False,
            "model_configured": False,
            "model_provider": None,
            "enabled_sources": [],
            "latest_run": None,
        }
    user = await _owner(context)
    settings = await context.settings_store.get(user.id)
    stored_model = LlmSettingsStore(context.settings_store.data_dir).view(user.id)
    enabled = [name for name in SOURCE_NAMES if getattr(settings.sources, name)]
    latest_run: dict[str, Any] | None = None
    if context.discovery is not None:
        try:
            page = await context.discovery.history(user.id, page=1, page_size=1)
        except Exception:
            page = None
        if page is not None and page.items:
            run = page.items[0]
            latest_run = {"run_id": str(run.id), "status": run.status}
    return {
        "database": "ok",
        "mode": "local",
        "ready": context.readiness() if context.readiness is not None else True,
        "model_configured": stored_model.provider != "none",
        "model_provider": stored_model.provider,
        "enabled_sources": enabled,
        "latest_run": latest_run,
    }


def _settings_view(settings: UserSettings) -> dict[str, Any]:
    document = settings.model_dump(mode="json")
    document["enabled_sources"] = [
        name for name in SOURCE_NAMES if getattr(settings.sources, name)
    ]
    return document


async def _read_settings(context: McpContext) -> dict[str, Any]:
    user = await _owner(context)
    return _settings_view(await context.settings_store.get(user.id))


async def _choose_sources(context: McpContext, args: _ChooseSources) -> dict[str, Any]:
    user = await _owner(context)
    unknown = sorted(set(args.sources) - set(SOURCE_NAMES))
    if unknown:
        raise ToolError("invalid_params", f"unknown source: {unknown[0]}")
    if not args.sources:
        raise ToolError("invalid_params", "at least one source must be chosen")
    try:
        updated = await context.settings_store.update(
            user.id, SettingsPatch(sources=args.sources)
        )
    except ValidationError as error:
        raise ToolError("invalid_params", "source selection is invalid") from error
    return _settings_view(updated)


async def _pull_model(context: McpContext, args: _PullModel) -> dict[str, Any]:
    model = args.checked_model()
    if args.confirm is not True:
        return {
            "ok": False,
            "status": "confirmation_required",
            "model": model,
            "message": "call again with confirm=true to download the model",
        }
    puller = context.puller
    if puller is None:
        return {
            "ok": False,
            "status": "not_configured",
            "model": model,
            "message": "no model puller is configured on this machine",
        }
    try:
        async with asyncio.timeout(MAX_PULL_SECONDS):
            result = await puller(model)
    except TimeoutError:
        return {"ok": False, "status": "timeout", "model": model}
    except Exception:
        return {"ok": False, "status": "failed", "model": model}
    return {"ok": True, "status": "pulled", "model": model, "result": result}


async def _setup_cv(context: McpContext, args: _SetupCv) -> dict[str, Any]:
    if not context.settings.local_single_user:
        raise ToolError(
            "local_processing_required",
            "CV setup is refused unless this machine processes the profile locally",
        )
    encoded = json.dumps(args.profile, ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_CV_BYTES:
        raise ToolError("invalid_params", "profile exceeds 64 KiB")
    user = await _owner(context)
    stored = LlmSettingsStore(context.settings_store.data_dir).read(user.id)
    if stored.provider != "local":
        raise ToolError(
            "local_processing_required",
            "CV setup requires the local model provider; no profile content was sent",
        )
    try:
        profile = CandidateProfile.model_validate(args.profile)
    except ValidationError as error:
        raise ToolError("invalid_params", "profile is invalid") from error
    try:
        snapshot = await context.profile_store.replace(
            user.id, profile, expected_version=args.expected_version
        )
    except ProfileVersionConflict as error:
        raise ToolError(
            "version_conflict",
            f"profile version {error.current} is newer than {error.expected}",
        ) from error
    return {"ok": True, "version": snapshot.version, "stored": True}


async def _start_discovery(context: McpContext, args: _StartDiscovery) -> dict[str, Any]:
    user = await _owner(context)
    engine = (
        context.discovery
        if context.discovery is not None
        else DiscoveryService(context.settings_store)
    )
    run = await start_discovery(
        context.settings_store, user.id, mode=args.mode, service=engine
    )
    return {"run_id": str(run.id), "status": run.status, "mode": args.mode}


async def call_tool(
    context: McpContext, name: object, arguments: object
) -> dict[str, Any]:
    """Validate and run one named tool; failures raise :class:`ToolError`."""

    if not isinstance(name, str) or name not in _ARGUMENTS:
        raise UnknownTool(str(name))
    model = _ARGUMENTS[name]
    payload = {} if arguments is None else arguments
    if not isinstance(payload, dict):
        raise ToolError("invalid_params", "arguments must be an object")
    try:
        args = model.model_validate(payload)
    except ValidationError as error:
        raise ToolError("invalid_params", "arguments are invalid") from error

    if name == "status":
        return await _status(context)
    if name == "hardware_check":
        return _hardware()
    if name == "recommend_model":
        return _recommendation()
    if name == "pull_model":
        return await _pull_model(context, args)  # type: ignore[arg-type]
    if name == "setup_cv":
        return await _setup_cv(context, args)  # type: ignore[arg-type]
    if name == "read_settings":
        return await _read_settings(context)
    if name == "choose_sources":
        return await _choose_sources(context, args)  # type: ignore[arg-type]
    return await _start_discovery(context, args)  # type: ignore[arg-type]


__all__ = [
    "MAX_CV_BYTES",
    "MAX_PULL_SECONDS",
    "McpContext",
    "TOOL_DEFINITIONS",
    "ToolError",
    "UnknownTool",
    "call_tool",
]
