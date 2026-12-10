"""Single-process app for the one-image install: the API and the web UI on one port.

Lite mode (``deploy/lite/entrypoint.sh``) serves this app instead of
:data:`api.main.app`:

- ``/api/...`` — the API (:func:`api.main.create_app` with
  ``api_mounted=True``). Every API route answers under this prefix, with the
  same auth as the root layout; ``/api/local-models/*`` resolves once.
- ``/healthz`` and ``/health`` — the API's liveness probe, also at the root
  so the container health check is the same in every mode.
- everything else — the static web export (``next build`` with
  ``NEXT_OUTPUT=export``), copied into the image at ``HIREEX_WEB_DIR``
  (default ``/app/web-dist``). Without an export (an image built with
  ``WITH_WEB=0``), ``/`` answers a small JSON pointer to the API instead.

The ``Host`` allowlist (:class:`api.middleware.host_allowlist.HostAllowlistMiddleware`)
wraps the whole app, so it applies to the static files as well as the API.
The root layout (:data:`api.main.app`: routes at the root) is unchanged and
remains what the image runs with external services.
"""

from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import Any

import anyio
from fastapi import FastAPI
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Receive, Scope, Send

from api.main import create_app
from api.middleware.host_allowlist import HostAllowlistMiddleware
from api.routes.setup import web_dir

API_PREFIX = "/api"
ROOT_LIVENESS_PATHS = frozenset({"/health", "/healthz"})


class WebExport(StaticFiles):
    """Files of a Next.js static export.

    ``GET /<route>`` is answered with the first that exists:

    1. the file ``<route>`` itself (assets, ``index.html`` for ``/``);
    2. ``<route>.html`` — the page file the export writes for each route;
    3. ``<route>/index.html`` — the page file when the export uses trailing
       slashes (``/<route>`` redirects to ``/<route>/`` first);
    4. ``404.html`` with status 404 when the export has one, else a plain 404.

    Paths are resolved by :meth:`StaticFiles.lookup_path`, which refuses
    anything outside the export directory. Only ``GET`` and ``HEAD`` are
    served. Errors are returned as responses, not raised, because this app is
    not wrapped in Starlette's exception middleware.
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        super().__init__(directory=directory, html=True, check_dir=True)

    async def _lookup(self, path: str) -> tuple[str, os.stat_result | None]:
        try:
            return await anyio.to_thread.run_sync(self.lookup_path, path)
        except OSError:
            return "", None

    async def _file(self, path: str) -> tuple[str, os.stat_result] | None:
        full_path, stat_result = await self._lookup(path)
        if stat_result is not None and stat.S_ISREG(stat_result.st_mode):
            return full_path, stat_result
        return None

    async def get_response(self, path: str, scope: Scope) -> Response:
        if scope["method"] not in ("GET", "HEAD"):
            return PlainTextResponse("Method Not Allowed", status_code=405)
        found = await self._file(path)
        if found is not None:
            return self.file_response(*found, scope)
        if path not in ("", ".") and not path.endswith(".html"):
            page = await self._file(f"{path}.html")
            if page is not None:
                return self.file_response(*page, scope)
        _, dir_stat = await self._lookup(path)
        if dir_stat is not None and stat.S_ISDIR(dir_stat.st_mode):
            index = await self._file(f"{path}/index.html")
            if index is not None:
                if not scope["path"].endswith("/"):
                    return Response(
                        status_code=307, headers={"location": _with_slash(scope)}
                    )
                return self.file_response(*index, scope)
        missing = await self._file("404.html")
        if missing is not None:
            return FileResponse(missing[0], stat_result=missing[1], status_code=404)
        return PlainTextResponse("Not Found", status_code=404)


def _with_slash(scope: Scope) -> str:
    """The request path plus a trailing slash, with the query string kept."""
    location = str(scope["path"]) + "/"
    query = scope.get("query_string", b"")
    if query:
        location += "?" + query.decode("latin-1")
    return location


async def _no_export(scope: Scope, receive: Receive, send: Send) -> None:
    """``/`` when the image carries no web export; 404 for other paths."""
    if scope["path"] in ("", "/"):
        response: Response = JSONResponse(
            {
                "name": "HireEx",
                "ui": "not bundled in this image",
                "setup_status": f"{API_PREFIX}/setup/status",
                "api_docs": f"{API_PREFIX}/docs",
            }
        )
    else:
        response = JSONResponse({"detail": "Not Found"}, status_code=404)
    await response(scope, receive, send)


class SingleApp:
    """Route ``/api`` to the API and every other path to the web files."""

    def __init__(self, api: FastAPI, web: ASGIApp) -> None:
        self.api = api
        self.web = web

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            # The API owns startup and shutdown (database, caches, probes).
            await self.api(scope, receive, send)
            return
        root_path = scope.get("root_path", "")
        path = scope.get("path", "")
        relative = (
            path[len(root_path) :] if root_path and path.startswith(root_path) else path
        )
        if relative == API_PREFIX or relative.startswith(API_PREFIX + "/"):
            # ASGI: ``path`` keeps the full path; the API routes on the part
            # after ``root_path``.
            child: dict[str, Any] = dict(scope)
            child["root_path"] = root_path + API_PREFIX
            await self.api(child, receive, send)
        elif relative in ROOT_LIVENESS_PATHS:
            await self.api(scope, receive, send)
        elif scope["type"] == "http":
            await self.web(scope, receive, send)
        else:
            await send({"type": "websocket.close", "code": 1000})


def create_single_app(web_directory: str | os.PathLike[str] | None = None) -> ASGIApp:
    """Build the single-process app.

    ``web_directory`` defaults to :func:`api.routes.setup.web_dir`; it is
    served when it contains ``index.html``.
    """
    directory = Path(web_directory) if web_directory is not None else web_dir()
    web: ASGIApp = (
        WebExport(directory) if (directory / "index.html").is_file() else _no_export
    )
    return HostAllowlistMiddleware(SingleApp(create_app(api_mounted=True), web))


app = create_single_app()

__all__ = ["API_PREFIX", "SingleApp", "WebExport", "app", "create_single_app"]
