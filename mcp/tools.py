"""Narrow MCP setup tools backed by the running Hireex app.

The setup server can read the caller's settings, choose job sources, check
hardware and recommend a local model, pull a model only after explicit
confirmation, set up a CV only when the owner chose local model processing, and
start discovery through the same engine the UI uses. In production every
durable operation goes over a validated loopback HTTP client
(:mod:`mcp.client`) to the already-running app; the server never configures a
database, never exposes a host credential, and never falls back to a provider.
The direct ``SettingsStore`` / ``ProfileStore`` / extractor paths below remain
only as an explicit test and development seam on :class:`McpContext`. No tool
accepts a URL, a path, a credential, or another user's id, and no tool returns
an API key or CV text. Arguments are validated with ``extra="forbid"``, so an
unexpected key such as ``url`` is refused before any work happens.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx
from mcp.client import AppApiError, AppNotRunning
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import text

from app.config import Settings as RuntimeSettings
from app.db import session_scope
from app.profile_store import ProfileStore, ProfileVersionConflict
from app.services.discovery import DiscoveryService, start_discovery
from app.settings_store import SOURCE_NAMES, SettingsPatch, SettingsStore, UserSettings
from app.tables.identity import get_or_create_owner
from domain.extract import (
    ExtractionLimits,
    ExtractionTextTooLarge,
    ExtractionTooLarge,
    SelectedExtractor,
    UnavailableCompleter,
    UploadedDocument,
    build_selected_extractor,
)
from domain.llm import LlmSettingsStore
from domain.local_models import _hardware, _recommendation
from domain.onboarding import MAX_FILE_BYTES, MAX_TEXT_BYTES, SUPPORTED_MEDIA_TYPES
from domain.profile import CandidateProfile

if TYPE_CHECKING:
    from mcp.client import HireexApiClient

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
    """Explicit dependencies; no ambient configuration is read by a tool.

    ``client`` is the production path: a validated loopback client to the
    running Hireex app. When it is set, durable tools use it and the direct
    store fields are not touched (they may be ``None``). When it is absent,
    ``settings`` / ``settings_store`` / ``profile_store`` must be supplied:
    that is the explicit test and development seam only.
    """

    settings: RuntimeSettings | None = None
    settings_store: SettingsStore | None = None
    profile_store: ProfileStore | None = None
    discovery: DiscoveryService | None = None
    puller: ModelPuller | None = None
    readiness: Callable[[], bool] | None = None
    cv_allowed_root: Path | None = None
    transport: httpx.AsyncBaseTransport | None = None
    resolver: Callable[[str, int], Any] | None = None
    extractor_factory: Callable[..., SelectedExtractor | None] | None = None
    client: HireexApiClient | None = None

    def _require_direct(self) -> tuple[RuntimeSettings, SettingsStore, ProfileStore]:
        if (
            self.settings is None
            or self.settings_store is None
            or self.profile_store is None
        ):
            raise ToolError(
                "not_configured",
                "no loopback app client is configured for this server",
            )
        assert self.settings is not None
        assert self.settings_store is not None
        assert self.profile_store is not None
        return self.settings, self.settings_store, self.profile_store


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


class _ExtractCv(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str | None = None
    text: str | None = None
    confirm_remote_cv: bool = False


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
            "Pull a local model. Requires confirm=true; no URL or arbitrary source is accepted."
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
        "name": "extract_cv",
        "description": (
            "Extract a sanitized CV profile for review from one local file path OR pasted "
            "text (exactly one of path/text). Files are parsed locally only; the profile "
            "is returned for review and stored only via setup_cv. The current user's "
            "stored model is used: local/apple_local stay on this device; own_key and "
            "custom providers send the CV to the stored provider and require "
            "confirm_remote_cv=true. No URL, no arbitrary directory, no symlink, and no "
            "raw CV is returned."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "maxLength": 1024},
                "text": {"type": "string", "maxLength": MAX_TEXT_BYTES},
                "confirm_remote_cv": {"type": "boolean", "default": False},
            },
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
    "extract_cv": _ExtractCv,
    "read_settings": _Empty,
    "choose_sources": _ChooseSources,
    "start_discovery": _StartDiscovery,
}


def _settings_view(settings: UserSettings) -> dict[str, Any]:
    document = settings.model_dump(mode="json")
    document["enabled_sources"] = [name for name in SOURCE_NAMES if getattr(settings.sources, name)]
    return document


def _settings_document(payload: Any) -> dict[str, Any]:
    """Shape a settings API document into the established tool result."""

    if not isinstance(payload, dict):
        raise ToolError("app_error", "the Hireex app returned an invalid settings document")
    document = dict(payload)
    raw_sources = payload.get("sources")
    sources = raw_sources if isinstance(raw_sources, dict) else {}
    document["enabled_sources"] = [name for name in SOURCE_NAMES if sources.get(name) is True]
    return document


async def _app_call(awaitable: Awaitable[Any]) -> Any:
    """Run one loopback app request and map its failures to tool errors."""

    try:
        return await awaitable
    except AppNotRunning as error:
        raise ToolError(
            "app_not_running",
            "the Hireex app is not running at the configured loopback address; "
            "start the app and retry",
        ) from error
    except AppApiError as error:
        if error.code == "profile_version_conflict":
            raise ToolError(
                "version_conflict",
                "profile version is newer than the expected version",
            ) from error
        raise ToolError(
            "invalid_params" if error.status_code == 422 else "app_error",
            f"the Hireex app refused the call (status {error.status_code})",
        ) from error


async def _owner(context: McpContext) -> Any:
    settings, _, _ = context._require_direct()
    if not settings.local_single_user:
        raise ToolError(
            "local_mode_required",
            "the MCP setup server is available in local mode only",
        )
    async with session_scope() as session:
        return await get_or_create_owner(session)


def _app_unavailable_status() -> dict[str, Any]:
    return {
        "database": "unavailable",
        "mode": "local",
        "ready": False,
        "model_configured": False,
        "model_provider": None,
        "enabled_sources": [],
        "latest_run": None,
    }


async def _status_via_app(context: McpContext) -> dict[str, Any]:
    client = context.client
    assert client is not None
    setup = await _app_call(client.setup_status())
    if not isinstance(setup, dict):
        raise ToolError("app_error", "the Hireex app returned an invalid setup status")
    try:
        health = await client.health()
    except (AppNotRunning, AppApiError):
        health = {}
    raw_checks = health.get("checks") if isinstance(health, dict) else None
    checks = raw_checks if isinstance(raw_checks, dict) else None
    database_ok = bool(checks.get("database")) if checks is not None else None
    raw_llm = setup.get("llm")
    llm = raw_llm if isinstance(raw_llm, dict) else {}
    raw_sources = setup.get("sources")
    sources = raw_sources if isinstance(raw_sources, list) else []
    enabled = [
        str(entry["id"])
        for entry in sources
        if isinstance(entry, dict) and entry.get("enabled") is True and entry.get("id")
    ]
    latest_run: dict[str, Any] | None = None
    try:
        history = await client.discovery_history()
    except (AppNotRunning, AppApiError):
        history = None
    if isinstance(history, dict) and isinstance(history.get("items"), list) and history["items"]:
        first = history["items"][0]
        if isinstance(first, dict) and first.get("id") and first.get("status"):
            latest_run = {"run_id": str(first["id"]), "status": str(first["status"])}
    return {
        "database": "ok" if database_ok is not False else "unavailable",
        "mode": "local",
        "ready": bool(setup.get("ready")),
        "model_configured": bool(llm.get("configured")),
        "model_provider": llm.get("provider"),
        "enabled_sources": enabled,
        "latest_run": latest_run,
    }


async def _status(context: McpContext) -> dict[str, Any]:
    if context.client is not None:
        return await _status_via_app(context)
    settings, settings_store, _ = context._require_direct()
    if not settings.local_single_user:
        raise ToolError(
            "local_mode_required",
            "the MCP setup server is available in local mode only",
        )
    try:
        async with session_scope() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        return _app_unavailable_status()
    user = await _owner(context)
    settings_doc = await settings_store.get(user.id)
    stored_model = LlmSettingsStore(settings_store.data_dir).view(user.id)
    enabled = [name for name in SOURCE_NAMES if getattr(settings_doc.sources, name)]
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
        "model_configured": stored_model.provider != "none" and not settings.demo_mode,
        "model_provider": (None if settings.demo_mode else stored_model.provider),
        "enabled_sources": enabled,
        "latest_run": latest_run,
    }


async def _read_settings(context: McpContext) -> dict[str, Any]:
    if context.client is not None:
        return _settings_document(await _app_call(context.client.read_settings()))
    _, settings_store, _ = context._require_direct()
    user = await _owner(context)
    return _settings_view(await settings_store.get(user.id))


async def _choose_sources(context: McpContext, args: _ChooseSources) -> dict[str, Any]:
    unknown = sorted(set(args.sources) - set(SOURCE_NAMES))
    if unknown:
        raise ToolError("invalid_params", f"unknown source: {unknown[0]}")
    if not args.sources:
        raise ToolError("invalid_params", "at least one source must be chosen")
    if context.client is not None:
        return _settings_document(await _app_call(context.client.choose_sources(args.sources)))
    _, settings_store, _ = context._require_direct()
    user = await _owner(context)
    try:
        updated = await settings_store.update(user.id, SettingsPatch(sources=args.sources))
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
    if context.client is not None:
        result = await _app_call(context.client.pull_model(model, args.confirm))
        if not isinstance(result, dict):
            raise ToolError("app_error", "the Hireex app returned an invalid pull result")
        return {
            "ok": bool(result.get("ok")),
            "status": result.get("status", "failed"),
            "model": model,
            "result": result,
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


async def _recommend_model(context: McpContext) -> dict[str, Any]:
    """Recommend from the running app; fall back only for the integer seam."""

    if context.client is not None:
        payload = await _app_call(context.client.local_recommendations())
        if not isinstance(payload, dict) or not isinstance(payload.get("recommended_model"), str):
            raise ToolError("app_error", "the Hireex app returned an invalid recommendation")
        return {
            "model": payload["recommended_model"],
            "reason": payload.get("reason"),
            "requires_pull": bool(payload.get("requires_pull")),
            "requires_confirmation": bool(payload.get("requires_confirmation")),
        }
    return _recommendation()


REMOTE_CV_PROVIDERS = frozenset({"own_key", "openai_compatible", "anthropic_compatible"})
LOCAL_CV_PROVIDERS = frozenset({"local", "apple_local"})


def _resolve_cv_path(context: McpContext, raw_path: str) -> tuple[Path, str]:
    if "\x00" in raw_path or not raw_path.strip():
        raise ToolError("invalid_params", "path is invalid")
    candidate = Path(raw_path)
    if candidate.is_absolute():
        raise ToolError("invalid_params", "path must be relative to the allowed directory")
    if "://" in raw_path:
        raise ToolError("invalid_params", "path must be a local file, not a URL")
    root = context.cv_allowed_root
    if root is None:
        raise ToolError(
            "cv_path_not_configured",
            "no CV directory is configured for this server; paste the CV text instead",
        )
    root = Path(root)
    if root.is_symlink():
        raise ToolError("invalid_params", "CV directory must not be a symlink")
    try:
        root_resolved = root.resolve()
    except (OSError, RuntimeError):
        raise ToolError("invalid_params", "CV directory is unavailable") from None
    if ".." in candidate.parts:
        raise ToolError("invalid_params", "path must stay inside the allowed directory")
    target = root_resolved / candidate
    if not target.is_relative_to(root_resolved):
        raise ToolError("invalid_params", "path must stay inside the allowed directory")
    if target.is_symlink():
        raise ToolError("invalid_params", "CV file must not be a symlink")
    if not target.is_file():
        raise ToolError("invalid_params", "CV file was not found")
    if "." not in target.name:
        raise ToolError("invalid_params", "CV file type is unsupported")
    extension = Path(target.name).suffix.lower()
    if extension not in SUPPORTED_MEDIA_TYPES:
        raise ToolError("invalid_params", "CV file type is unsupported")
    return target, target.name


async def _extract_cv_via_app(
    context: McpContext,
    args: _ExtractCv,
    files: list[UploadedDocument],
    pasted: str,
) -> dict[str, Any]:
    """Extract through the app's profile-import endpoint; sanitized profile only.

    The file bytes are read under the same path bounds as the direct seam and
    sent base64-encoded; raw CV text is never read back here. Remote-provider
    consent (``confirm_remote_cv``, default false) is enforced before anything
    is sent and forwarded to the app only when the caller confirmed it.
    """

    client = context.client
    assert client is not None
    model_settings = await _app_call(client.llm_settings())
    if not isinstance(model_settings, dict):
        raise ToolError("app_error", "the Hireex app returned an invalid model setting")
    provider = model_settings.get("provider")
    model = model_settings.get("model")
    if provider not in {*LOCAL_CV_PROVIDERS, *REMOTE_CV_PROVIDERS}:
        raise ToolError(
            "model_not_configured",
            "no model is configured; nothing was sent. Configure or pull a model first.",
        )
    if provider in REMOTE_CV_PROVIDERS and not args.confirm_remote_cv:
        raise ToolError(
            "remote_cv_consent_required",
            "this model sends the CV to the stored remote provider; "
            "call again with confirm_remote_cv=true to agree, or select a local model",
        )
    if args.path is not None:
        encoded_files: list[dict[str, Any]] | None = [
            {
                "name": item.name,
                "content_base64": base64.b64encode(item.data).decode("ascii"),
            }
            for item in files
        ]
        encoded_text: str | None = None
    else:
        encoded_files = None
        encoded_text = pasted
    outcome = await _app_call(
        client.extract_profile(
            files=encoded_files,
            text=encoded_text,
            confirm_remote_cv=bool(args.confirm_remote_cv),
        )
    )
    if not isinstance(outcome, dict):
        raise ToolError("extraction_failed", "extraction did not produce a profile")
    raw_draft = outcome.get("draft")
    draft = raw_draft if isinstance(raw_draft, dict) else {}
    profile = draft.get("extracted")
    if draft.get("extraction_status") != "ok" or not isinstance(profile, dict):
        raw_errors = draft.get("errors")
        errors = raw_errors if isinstance(raw_errors, list) else []
        first = errors[0] if errors else None
        code = first.get("code") if isinstance(first, dict) else None
        raise ToolError(
            "extraction_failed",
            f"extraction did not produce a profile ({code or 'extraction_failed'})"
            "; paste the CV text or retry",
        )
    raw_files_out = draft.get("files")
    file_infos = raw_files_out if isinstance(raw_files_out, list) else []
    return {
        "ok": True,
        "status": "ok",
        "provider": provider,
        "model": model,
        "profile": profile,
        "files": [
            {
                "name": str(item.get("name", "")),
                "media_type": item.get("media_type"),
                "size": item.get("size"),
            }
            for item in file_infos
            if isinstance(item, dict)
        ],
        "stored": False,
        "note": "profile is for review only; call setup_cv with this profile to store it",
    }


async def _extract_cv(context: McpContext, args: _ExtractCv) -> dict[str, Any]:
    has_path = args.path is not None
    has_text = args.text is not None
    if has_path == has_text:
        raise ToolError(
            "invalid_params", "pass exactly one of path or text, not both and not neither"
        )
    if has_text and len((args.text or "").encode("utf-8")) > MAX_TEXT_BYTES:
        raise ToolError("invalid_params", "text exceeds 10 MiB")
    raw_files: list[UploadedDocument] = []
    pasted = ""
    if has_path:
        target, file_name = _resolve_cv_path(context, args.path or "")
        if target.stat().st_size > MAX_FILE_BYTES:
            raise ToolError("invalid_params", "CV file exceeds 10 MiB")
        try:
            data = await asyncio.to_thread(target.read_bytes)
        except OSError:
            raise ToolError("invalid_params", "CV file could not be read") from None
        if len(data) > MAX_FILE_BYTES:
            raise ToolError("invalid_params", "CV file exceeds 10 MiB")
        raw_files = [UploadedDocument(name=file_name, data=data)]
    else:
        pasted = (args.text or "").strip()
        if not pasted:
            raise ToolError("invalid_params", "text is empty")

    if context.client is not None:
        return await _extract_cv_via_app(context, args, raw_files, pasted)

    settings, settings_store, _ = context._require_direct()
    if settings.demo_mode:
        raise ToolError(
            "demo_unavailable",
            "CV extraction is unavailable in demo mode; nothing was sent",
        )
    if not settings.local_single_user:
        raise ToolError(
            "local_mode_required",
            "CV extraction is available in local mode only; nothing was sent",
        )

    files = raw_files

    user = await _owner(context)
    factory = context.extractor_factory or build_selected_extractor
    factory_kwargs: dict[str, Any] = {
        "data_dir": settings_store.data_dir,
        "local_single_user": bool(settings.local_single_user),
    }
    if context.transport is not None:
        factory_kwargs["transport"] = context.transport
    if context.resolver is not None:
        factory_kwargs["resolver"] = context.resolver
    selected: SelectedExtractor | None = factory(user.id, **factory_kwargs)

    if selected is None:
        raise ToolError(
            "model_not_configured",
            "no model is configured; nothing was sent. Configure or pull a model first.",
        )
    provider = selected.provider
    if provider not in {*LOCAL_CV_PROVIDERS, *REMOTE_CV_PROVIDERS}:
        raise ToolError("model_not_configured", "the configured provider cannot extract a CV")
    if provider in REMOTE_CV_PROVIDERS and not args.confirm_remote_cv:
        raise ToolError(
            "remote_cv_consent_required",
            "this model sends the CV to the stored remote provider; "
            "call again with confirm_remote_cv=true to agree, or select a local model",
        )
    chain = selected.extractor
    chain.limits = ExtractionLimits(
        max_files=1,
        max_file_bytes=MAX_FILE_BYTES,
        max_total_bytes=MAX_FILE_BYTES,
        max_text_bytes=MAX_TEXT_BYTES,
    )
    if isinstance(chain._completer, UnavailableCompleter):
        raise ToolError(
            "model_not_configured",
            "the configured model is unavailable here; nothing was sent",
        )
    try:
        outcome = await chain.draft(
            files, pasted_text=pasted, provider=provider, model=selected.model
        )
    except (ExtractionTooLarge, ExtractionTextTooLarge):
        raise ToolError("invalid_params", "CV input is too large") from None
    if outcome.status != "ok" or outcome.profile is None:
        first = outcome.errors[0] if outcome.errors else None
        code = first.code if first is not None else "extraction_failed"
        msg = first.message if first is not None else "extraction failed"
        raise ToolError(
            "extraction_failed",
            f"extraction did not produce a profile ({code}): {msg}; paste the CV text or retry",
        )
    return {
        "ok": True,
        "status": "ok",
        "provider": provider,
        "model": selected.model,
        "profile": outcome.profile.model_dump(mode="json"),
        "files": [
            {"name": item.name, "media_type": item.media_type, "size": item.size}
            for item in outcome.files
        ],
        "stored": False,
        "note": "profile is for review only; call setup_cv with this profile to store it",
    }


async def _setup_cv_via_app(context: McpContext, args: _SetupCv) -> dict[str, Any]:
    client = context.client
    assert client is not None
    model_settings = await _app_call(client.llm_settings())
    if not isinstance(model_settings, dict):
        raise ToolError("app_error", "the Hireex app returned an invalid model setting")
    if model_settings.get("provider") != "local":
        raise ToolError(
            "local_processing_required",
            "CV setup requires the local model provider; no profile content was sent",
        )
    try:
        CandidateProfile.model_validate(args.profile)
    except ValidationError as error:
        raise ToolError("invalid_params", "profile is invalid") from error
    result = await _app_call(client.commit_profile(args.profile, args.expected_version))
    if not isinstance(result, dict) or not isinstance(result.get("version"), int):
        raise ToolError("app_error", "the Hireex app returned an invalid commit result")
    return {"ok": True, "version": result["version"], "stored": True}


async def _setup_cv(context: McpContext, args: _SetupCv) -> dict[str, Any]:
    encoded = json.dumps(args.profile, ensure_ascii=False).encode("utf-8")
    if len(encoded) > MAX_CV_BYTES:
        raise ToolError("invalid_params", "profile exceeds 64 KiB")
    if context.client is not None:
        return await _setup_cv_via_app(context, args)
    settings, settings_store, profile_store = context._require_direct()
    if not settings.local_single_user:
        raise ToolError(
            "local_processing_required",
            "CV setup is refused unless this machine processes the profile locally",
        )
    user = await _owner(context)
    stored = LlmSettingsStore(settings_store.data_dir).read(user.id)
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
        snapshot = await profile_store.replace(
            user.id, profile, expected_version=args.expected_version
        )
    except ProfileVersionConflict as error:
        raise ToolError(
            "version_conflict",
            f"profile version {error.current} is newer than {error.expected}",
        ) from error
    return {"ok": True, "version": snapshot.version, "stored": True}


async def _start_discovery(context: McpContext, args: _StartDiscovery) -> dict[str, Any]:
    if context.client is not None:
        run = await _app_call(context.client.start_discovery(args.mode))
        if not isinstance(run, dict) or not run.get("id") or not run.get("status"):
            raise ToolError("app_error", "the Hireex app returned an invalid discovery run")
        return {"run_id": str(run["id"]), "status": run["status"], "mode": args.mode}
    _, settings_store, _ = context._require_direct()
    user = await _owner(context)
    engine = (
        context.discovery
        if context.discovery is not None
        else DiscoveryService(settings_store)
    )
    run = await start_discovery(settings_store, user.id, mode=args.mode, service=engine)
    return {"run_id": str(run.id), "status": run.status, "mode": args.mode}


async def call_tool(context: McpContext, name: object, arguments: object) -> dict[str, Any]:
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
        return await _recommend_model(context)
    if name == "pull_model":
        return await _pull_model(context, args)  # type: ignore[arg-type]
    if name == "setup_cv":
        return await _setup_cv(context, args)  # type: ignore[arg-type]
    if name == "extract_cv":
        return await _extract_cv(context, args)  # type: ignore[arg-type]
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
