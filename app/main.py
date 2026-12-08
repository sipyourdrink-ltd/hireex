"""Application factory, lifespan, liveness, readiness, and UI gating.

Boot performs exactly two kinds of verification: it applies pending database
migrations and confirms the database answers with the identity schema present,
and it confirms a required static export is usable. Until both succeed, the
readiness endpoint and every exported UI route report ``503``; nothing is served
that would look like a working product. Startup opens no socket other than the
configured PostgreSQL connection.
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from sqlalchemy import text
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth import CredentialVerifier, session_verifier
from app.config import Settings
from app.db import close_database, configure_database, configured_database, upgrade_head
from app.middleware import HostAllowlistMiddleware
from app.profile_store import ProfileStore
from app.routes.account import router as account_router
from app.routes.actions import router as actions_router
from app.routes.admin import router as admin_router
from app.routes.agent_data import router as agent_data_router
from app.routes.auth import router as auth_router
from app.routes.billing import router as billing_router
from app.routes.discovery import router as discovery_router
from app.routes.events import router as events_router
from app.routes.ingest import router as ingest_router
from app.routes.jobs import router as jobs_router
from app.routes.llm import router as llm_router
from app.routes.notifications import router as notifications_router
from app.routes.onboarding import OnboardingDraftStore
from app.routes.onboarding import router as onboarding_router
from app.routes.operator import router as operator_router
from app.routes.posting_fields import router as posting_fields_router
from app.routes.privacy import router as privacy_router
from app.routes.profile import router as profile_router
from app.routes.profile_import import router as profile_import_router
from app.routes.saved_views import router as saved_views_router
from app.routes.scoring import router as scoring_router
from app.routes.settings import router as settings_router
from app.routes.setup import router as setup_router
from app.routes.stats import router as stats_router
from app.services.automation import AutomationRunner
from app.services.billing import BillingConfig
from app.services.discovery import DiscoveryService
from app.services.scheduler import Scheduler, ScheduleStore
from app.settings_store import SettingsStore, default_settings_data_dir
from domain.llm import LlmSettingsStore
from domain.sources.signals import build_signal_registry

logger = logging.getLogger("hireex.boot")

RUNTIME_ROLE = "hireex_app"

_PACKAGE_WEB_DIST = Path(__file__).resolve().parent / "web-dist"
_REPO_WEB_DIST = Path(__file__).resolve().parents[1] / "web" / "out"


@dataclass
class Readiness:
    """Component-level boot truth shared by the health route and the UI gate."""

    static_required: bool
    migrations: bool = False
    database: bool = False
    static_verified: bool = False
    errors: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        static_ok = self.static_verified or not self.static_required
        return self.migrations and self.database and static_ok

    def checks(self) -> dict[str, bool]:
        return {
            "migrations": self.migrations,
            "database": self.database,
            "static": self.static_verified or not self.static_required,
            "static_required": self.static_required,
        }


def default_web_dist() -> Path:
    """Locate the new repository's export, never a historical asset tree."""

    if _PACKAGE_WEB_DIST.is_dir():
        return _PACKAGE_WEB_DIST
    return _REPO_WEB_DIST


def _static_export_usable(web_dist: Path | None) -> bool:
    if web_dist is None:
        return False
    index = web_dist / "index.html"
    try:
        return index.is_file() and index.stat().st_size > 0
    except OSError:
        return False


def _refresh_static_readiness(readiness: Readiness, web_dist: Path | None) -> bool:
    if readiness.static_required:
        readiness.static_verified = _static_export_usable(web_dist)
    return readiness.ready


async def _verify_database(readiness: Readiness, database_url: str) -> bool:
    """Run migrations, then prove the connection answers with the schema present.

    Returns whether this lifespan now owns the process-wide database. Driver
    construction, connection, and migration failures all leave readiness false
    and never escape the lifespan; only an existing configured database is the
    special case that is reported without taking ownership.
    """

    owns_database = False
    try:
        try:
            configure_database(database_url, runtime_role=RUNTIME_ROLE)
        except RuntimeError as exc:
            if "already configured" in str(exc):
                readiness.errors.append("database is already configured")
                return False
            raise
        owns_database = True
        await upgrade_head(database_url)
        readiness.migrations = True
        async with configured_database().session_scope() as session:
            await session.execute(text("SELECT 1"))
            present = await session.scalar(text("SELECT to_regclass('public.users') IS NOT NULL"))
        readiness.database = bool(present)
        if not present:
            readiness.errors.append("identity schema is missing after migration")
    except Exception:
        readiness.errors.append("database startup verification failed")
        logger.warning("database startup verification failed", exc_info=True)
    return owns_database


def _lifespan(
    settings: Settings,
    readiness: Readiness,
    web_dist: Path | None,
) -> object:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if readiness.static_required:
            readiness.static_verified = _static_export_usable(web_dist)
            if not readiness.static_verified:
                readiness.errors.append("static export is missing or empty")

        owns_database = await _verify_database(readiness, settings.database_url)
        app.state.owns_database = owns_database
        runner = getattr(app.state, "automation_runner", None)
        # Never start background collection/scoring when the database could
        # not be verified; static/web readiness is not required for backend work.
        if isinstance(runner, AutomationRunner) and readiness.migrations and readiness.database:
            await runner.start()
        try:
            yield
        finally:
            if isinstance(runner, AutomationRunner):
                await runner.stop()
            if owns_database:
                await close_database()

    return lifespan


_HTML_SUFFIXES = frozenset({".html", ".htm"})
_NEXT_IMMUTABLE_PREFIX = "_next/static/"
_DEFAULT_ASSET_CACHE = "public, max-age=3600"
_IMMUTABLE_ASSET_CACHE = "public, max-age=31536000, immutable"


def _resolve_export_file(web_dist: Path | None, requested: str) -> Path | None:
    """Resolve one request path inside the export, or return ``None``.

    Resolution is intentionally conservative: backslashes, NUL bytes, dot
    segments and any symlink whose target leaves the export root are refused.
    Extensionless paths try ``path.html`` and then ``path/index.html``; a real
    exported file is never replaced by an SPA fallback.
    """

    if web_dist is None or "\x00" in requested or "\\" in requested:
        return None
    segments = [segment for segment in requested.split("/") if segment]
    if any(segment in {".", ".."} for segment in segments):
        return None
    try:
        root = web_dist.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not root.is_dir():
        return None

    base = root
    for segment in segments:
        base = base / segment
    candidates = [base]
    if base.suffix == "":
        candidates.append(Path(f"{base}.html"))
    if base.is_dir() or base.suffix == "":
        candidates.append(base / "index.html")

    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if not resolved.is_relative_to(root) or not resolved.is_file():
            continue
        return resolved
    return None


def _file_response(path: Path, *, status_code: int = 200) -> FileResponse:
    relative = path.as_posix()
    if path.suffix in _HTML_SUFFIXES:
        headers = {"Cache-Control": "no-cache"}
        media_type = "text/html"
    elif f"/{_NEXT_IMMUTABLE_PREFIX}" in relative:
        headers = {"Cache-Control": _IMMUTABLE_ASSET_CACHE}
        media_type = None
    else:
        headers = {"Cache-Control": _DEFAULT_ASSET_CACHE}
        media_type = None
    return FileResponse(
        path,
        status_code=status_code,
        media_type=media_type,
        headers=headers,
    )


def _is_api_path(path: str) -> bool:
    return path == "/api" or path.startswith("/api/")


class StaticExportMiddleware:
    """Serve the exported Next files without intercepting API or health routes.

    Routes keep priority: only non-API GET/HEAD requests are answered here, so
    later-registered API routes and the liveness/readiness endpoints still reach
    the FastAPI router. The host allowlist remains the outer middleware.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        web_dist: Path | None,
        readiness: Readiness,
        require_web: bool,
    ) -> None:
        self.app = app
        self.web_dist = web_dist
        self.readiness = readiness
        self.require_web = require_web

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") not in {"GET", "HEAD"}
            or not self.require_web
        ):
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path", "/"))
        if _is_api_path(path) or path == "/healthz":
            await self.app(scope, receive, send)
            return

        response: Response
        if not _refresh_static_readiness(self.readiness, self.web_dist):
            response = HTMLResponse(
                (
                    "<!doctype html><html><head><meta charset=\"utf-8\">"
                    "<meta http-equiv=\"refresh\" content=\"2\">"
                    "<title>Hireex is starting</title></head>"
                    "<body><main><h1>Hireex is starting</h1>"
                    "<p>This page refreshes automatically.</p></main></body></html>"
                ),
                status_code=503,
                headers={"Cache-Control": "no-store", "Retry-After": "2"},
            )
        else:
            resolved = _resolve_export_file(self.web_dist, path.lstrip("/"))
            if resolved is not None:
                response = _file_response(resolved)
            else:
                not_found = _resolve_export_file(self.web_dist, "404.html")
                response = (
                    _file_response(not_found, status_code=404)
                    if not_found is not None
                    else JSONResponse({"detail": "Not Found"}, status_code=404)
                )
        await response(scope, receive, send)


def create_app(
    settings: Settings,
    *,
    web_dist: Path | None = None,
    require_web: bool = True,
    verifier: CredentialVerifier | None = None,
    data_dir: Path | None = None,
) -> FastAPI:
    """Build the FastAPI application for validated settings.

    ``require_web=False`` is the explicit API-only mode: readiness depends on
    the database alone, no static export is retained or served, and the UI root
    answers ``404`` even if a ``web_dist`` path was supplied. With the default
    ``require_web=True`` the export is mandatory, and when ``web_dist`` is not
    given the factory points at this repository's ``web/out`` or an installed
    ``app/web-dist`` package directory.

    ``verifier`` is the explicit authenticated-mode credential verifier. When it
    is absent every authenticated-mode request is ``401``; when supplied it must
    be callable, otherwise construction fails immediately with ``TypeError``.

    ``data_dir`` is the explicit root for per-user settings mirror files. An
    explicit argument must agree with ``Settings.data_dir`` when both are set,
    otherwise construction fails. When neither is set, Lite development falls
    back to this repository's ignored ``data/users`` directory; remote mode
    requires an explicit data directory in configuration and never uses that
    fallback.
    """

    if verifier is not None and not callable(verifier):
        raise TypeError("credential verifier must be callable")

    effective_web_dist: Path | None
    if require_web:
        effective_web_dist = web_dist if web_dist is not None else default_web_dist()
    else:
        effective_web_dist = None

    if (
        data_dir is not None
        and settings.data_dir is not None
        and Path(data_dir).resolve() != settings.data_dir.resolve()
    ):
        raise ValueError("explicit data_dir conflicts with Settings.data_dir")

    readiness = Readiness(static_required=require_web)
    effective_data_dir = data_dir if data_dir is not None else settings.data_dir
    resolved_data_dir = (
        effective_data_dir if effective_data_dir is not None else default_settings_data_dir()
    )
    settings_store = SettingsStore(resolved_data_dir)
    profile_store = ProfileStore(resolved_data_dir)

    app = FastAPI(
        title="Hireex",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan(settings, readiness, effective_web_dist),  # type: ignore[arg-type]
    )
    app.state.settings = settings
    app.state.readiness = readiness
    app.state.web_dist = effective_web_dist
    app.state.settings_store = settings_store
    app.state.profile_store = profile_store
    app.state.onboarding_store = OnboardingDraftStore(resolved_data_dir)
    # No app-level extractor: onboarding resolves the caller's own model client,
    # and tests may still set an explicit override on app.state.
    app.state.onboarding_extractor = None
    app.state.onboarding_extraction_timeout = 120.0
    app.state.onboarding_embedding_timeout = 5.0
    app.state.onboarding_embedding_refresh = None
    app.state.owns_database = False
    # Public HN collection needs no API key: the registry reads the public HN
    # Algolia search index through the shared robots/budget machinery, exactly
    # like an explicitly injected test double. A test may still replace it.
    app.state.signal_registry_factory = build_signal_registry
    # Authenticated mode uses the real session verifier; Lite keeps its explicit
    # local identity. No bearer string is trusted on its own.
    app.state.credential_verifier = (
        verifier
        if verifier is not None or settings.local_single_user
        else session_verifier
    )
    app.state.billing = BillingConfig.from_mapping(dict(os.environ))
    # Automatic Discovery + Match. The same service instance is shared with
    # the discovery router (which falls back to a fresh service only when
    # ``discovery_service`` is unset), and the scheduler drains here.
    automation_service = DiscoveryService(settings_store)

    # Type the predicate on UUID to satisfy the Scheduler contract cleanly.
    from uuid import UUID as _UUID

    async def _auto_pipeline_eligible(uid: _UUID) -> bool:
        s = await settings_store.get(uid)
        return bool(s.auto_pipeline)

    automation_scheduler = Scheduler(
        store=ScheduleStore(resolved_data_dir),
        discovery=automation_service,
        eligible=_auto_pipeline_eligible,
    )
    app.state.discovery_service = automation_service
    app.state.discovery_scheduler = automation_scheduler
    app.state.schedule_store = automation_scheduler.store
    app.state.automation_runner = AutomationRunner(
        discovery=automation_service,
        settings_store=settings_store,
        profile_store=profile_store,
        llm_store=LlmSettingsStore(resolved_data_dir),
        scheduler=automation_scheduler,
        local_single_user=settings.local_single_user,
    )

    app.add_middleware(
        StaticExportMiddleware,
        web_dist=effective_web_dist,
        readiness=readiness,
        require_web=require_web,
    )
    app.add_middleware(HostAllowlistMiddleware, allowed_hosts=settings.allowed_hosts)
    app.include_router(setup_router)
    app.include_router(account_router)
    app.include_router(settings_router)
    app.include_router(llm_router)
    app.include_router(profile_router)
    app.include_router(profile_import_router)
    app.include_router(onboarding_router)
    app.include_router(operator_router)
    app.include_router(actions_router)
    app.include_router(admin_router)
    app.include_router(agent_data_router)
    app.include_router(auth_router)
    app.include_router(billing_router)
    app.include_router(discovery_router)
    app.include_router(events_router)
    app.include_router(ingest_router)
    app.include_router(notifications_router)
    app.include_router(posting_fields_router)
    app.include_router(privacy_router)
    app.include_router(saved_views_router)
    app.include_router(stats_router)
    app.include_router(scoring_router)
    app.include_router(jobs_router)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        headers = (
            {"Cache-Control": "no-store"}
            if request.url.path.startswith("/api/settings")
            or request.url.path == "/api/profile"
            or request.url.path.startswith("/api/profile/import")
            or request.url.path.startswith("/api/onboarding")
            or request.url.path.startswith("/api/llm")
            else None
        )
        details = [
            {
                "loc": list(item.get("loc", ())),
                "msg": item.get("msg", "invalid value"),
                "type": item.get("type", "value_error"),
            }
            for item in error.errors()
        ]
        return JSONResponse(
            {"detail": jsonable_encoder(details)},
            status_code=422,
            headers=headers,
        )

    @app.get("/healthz")
    async def liveness() -> JSONResponse:
        return JSONResponse({"status": "ok", "service": "hireex"})

    @app.get("/api/healthz")
    async def readiness_check() -> JSONResponse:
        ready = _refresh_static_readiness(readiness, effective_web_dist)
        payload = {
            "status": "ready" if ready else "not_ready",
            "ready": ready,
            "checks": readiness.checks(),
        }
        return JSONResponse(payload, status_code=200 if ready else 503)

    return app
