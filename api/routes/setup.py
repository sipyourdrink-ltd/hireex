"""First-run status and the root path.

- ``GET /setup/status`` — what a fresh install still needs: the LLM mode
  (local model, own key or off) and the job sources. In lite mode the
  single local user is resolved without a login, so this answers right
  after ``docker run``.
- ``GET /`` — serves the bundled web build when the image carries one
  (``HIREEX_WEB_DIR``, default ``/app/web-dist``); otherwise a small JSON
  answer that points to ``/setup/status``. No HTML is generated here.

This ``/`` belongs to the root layout (:data:`api.main.app`). Lite mode runs
:mod:`api.single` instead: the API under ``/api`` and the web export at
``/`` with page-route resolution.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from api.deps.auth import CurrentUser
from core.config import get_settings
from core.llm.local import MODE_LOCAL, MODE_NONE, llm_mode
from core.settings_store import load_user_settings

router = APIRouter(tags=["setup"])

WEB_DIR_ENV = "HIREEX_WEB_DIR"
DEFAULT_WEB_DIR = "/app/web-dist"


class LLMStatus(BaseModel):
    mode: str
    configured: bool


class SetupStep(BaseModel):
    id: str
    done: bool
    settings_path: str


class SetupStatus(BaseModel):
    """``GET /setup/status`` response."""

    first_run: bool
    auth_mode: str
    llm: LLMStatus
    sources_enabled: list[str]
    sources_available: list[str]
    steps: list[SetupStep]


def _llm_status(user: dict[str, Any]) -> LLMStatus:
    mode = llm_mode(user)
    if mode == MODE_LOCAL:
        configured = bool((user.get("llm_local_model") or "").strip())
    else:
        configured = mode != MODE_NONE
    return LLMStatus(mode=mode, configured=configured)


@router.get("/setup/status", response_model=SetupStatus)
async def setup_status(current_user: CurrentUser) -> SetupStatus:
    """Report what the first-run flow still has to do for this user."""
    user = load_user_settings(current_user.id)
    llm = _llm_status(user)
    # Every source is off until the user turns it on (verdict 187); the
    # "sources" step stays open until at least one is enabled in settings
    # (``POST /settings`` with ``source_enabled``).
    available = get_enabled_names_all()
    flags = user.get("source_enabled") or {}
    enabled = sorted(name for name, on in flags.items() if on and name in available)
    steps = [
        SetupStep(id="llm", done=llm.configured, settings_path="/settings/llm"),
        SetupStep(id="sources", done=bool(enabled), settings_path="/settings"),
    ]
    auth_mode = (
        "local_single_user" if get_settings().auth.local_single_user else "session"
    )
    return SetupStatus(
        first_run=not llm.configured and not bool(user.get("skipped_onboarding")),
        auth_mode=auth_mode,
        llm=llm,
        sources_enabled=enabled,
        sources_available=available,
        steps=steps,
    )


def get_enabled_names_all() -> list[str]:
    """Every registered job source, enabled or not (registration order)."""
    from core.sources import all_sources

    return list(all_sources())


def web_dir() -> Path:
    """Directory of the bundled web build (may not exist)."""
    return Path(os.environ.get(WEB_DIR_ENV) or DEFAULT_WEB_DIR)


def mount_root(app: FastAPI) -> None:
    """Serve the web build at ``/`` when present, else a JSON pointer.

    Called after every API router is included, so API paths keep priority
    over the static mount.
    """
    directory = web_dir()
    if (directory / "index.html").is_file():
        app.mount("/", StaticFiles(directory=directory, html=True), name="web")
        return

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {
            "name": "HireEx",
            "ui": "not bundled in this image",
            "setup_status": "/setup/status",
            "api_docs": "/docs",
        }


__all__ = ["SetupStatus", "mount_root", "router", "web_dir"]
