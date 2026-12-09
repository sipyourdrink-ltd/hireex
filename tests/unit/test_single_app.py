"""Single-process app (:mod:`api.single`): API under ``/api``, web export at ``/``.

Offline. The web export is a fake directory created in ``tmp_path``; the
settings store is a dict and the current user a stub, so no database or
model server is reached.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from api.deps.auth import get_current_user
from api.routes import settings_llm, setup
from api.single import SingleApp, create_single_app
from core.config import _SETTINGS_CACHE
from core.db.models import User

LITE_ENV = {
    "HIREEX_AUTH__LOCAL_SINGLE_USER": "true",
    "HIREEX_AUTH__DEFAULT_USER": "owner@localhost",
    "HIREEX_AUTH__COOKIE_SECURE": "false",
}


@pytest.fixture
def lite_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name, value in LITE_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("HIREEX_AUTH__ALLOWED_HOSTS", raising=False)
    _SETTINGS_CACHE.clear()
    yield
    _SETTINGS_CACHE.clear()


@pytest.fixture
def export_dir(tmp_path: Path) -> Path:
    """A minimal static export: pages as ``<route>.html``, one trailing-slash page."""
    root = tmp_path / "export"
    (root / "_next" / "static").mkdir(parents=True)
    (root / "jobs").mkdir()
    (root / "help").mkdir()
    (root / "index.html").write_text("<!doctype html><title>home</title>")
    (root / "sources.html").write_text("<!doctype html><title>sources page</title>")
    (root / "jobs" / "detail.html").write_text(
        "<!doctype html><title>job detail</title>"
    )
    (root / "help" / "index.html").write_text("<!doctype html><title>help</title>")
    (root / "404.html").write_text("<!doctype html><title>not found page</title>")
    (root / "_next" / "static" / "app.js").write_text("console.log('ui')")
    (tmp_path / "secret.txt").write_text("outside the export")
    return root


def _stub_user() -> User:
    return User(id=uuid4(), email="owner@localhost", is_admin=True, plan="free")


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from core import settings_store

    row: dict[str, Any] = dict(settings_store._DEFAULTS)
    monkeypatch.setattr(settings_llm, "load_user_settings", lambda *_a: dict(row))
    monkeypatch.setattr(setup, "load_user_settings", lambda *_a, **_k: dict(row))
    return row


def _build(directory: Path | None) -> Any:
    app = create_single_app(directory)
    app.app.api.dependency_overrides[get_current_user] = _stub_user
    return app


async def _get(app: Any, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost:8080"
    ) as c:
        return await c.request(kwargs.pop("method", "GET"), path, **kwargs)


@pytest.mark.asyncio
async def test_root_serves_the_export_index(lite_env: None, export_dir: Path) -> None:
    resp = await _get(_build(export_dir), "/")
    assert resp.status_code == 200
    assert "<title>home</title>" in resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "title"),
    [
        ("/sources", "sources page"),
        ("/sources/", "sources page"),
        ("/jobs/detail", "job detail"),
        ("/help/", "help"),
    ],
)
async def test_exported_routes_resolve(
    lite_env: None, export_dir: Path, path: str, title: str
) -> None:
    resp = await _get(_build(export_dir), path)
    assert resp.status_code == 200, resp.text
    assert f"<title>{title}</title>" in resp.text


@pytest.mark.asyncio
async def test_directory_route_redirects_to_trailing_slash(
    lite_env: None, export_dir: Path
) -> None:
    resp = await _get(_build(export_dir), "/help?tab=1")
    assert resp.status_code == 307
    assert resp.headers["location"] == "/help/?tab=1"


@pytest.mark.asyncio
async def test_assets_are_served(lite_env: None, export_dir: Path) -> None:
    resp = await _get(_build(export_dir), "/_next/static/app.js")
    assert resp.status_code == 200
    assert resp.text == "console.log('ui')"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/no/such/page", "/sources/missing", "/index"])
async def test_unknown_paths_fall_back_to_404_page(
    lite_env: None, export_dir: Path, path: str
) -> None:
    resp = await _get(_build(export_dir), path)
    if path == "/index":
        # ``/index`` resolves to index.html like any ``<route>.html``.
        assert resp.status_code == 200
        return
    assert resp.status_code == 404
    assert "<title>not found page</title>" in resp.text


@pytest.mark.asyncio
async def test_404_without_404_page_is_plain(lite_env: None, export_dir: Path) -> None:
    (export_dir / "404.html").unlink()
    resp = await _get(_build(export_dir), "/no/such/page")
    assert resp.status_code == 404
    assert resp.text == "Not Found"


@pytest.mark.asyncio
async def test_paths_outside_the_export_are_refused(
    lite_env: None, export_dir: Path
) -> None:
    app = _build(export_dir)
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt"):
        resp = await _get(app, path)
        assert "outside the export" not in resp.text
        assert resp.status_code in (400, 404)


@pytest.mark.asyncio
async def test_static_files_answer_only_get_and_head(
    lite_env: None, export_dir: Path
) -> None:
    app = _build(export_dir)
    assert (await _get(app, "/sources", method="HEAD")).status_code == 200
    assert (await _get(app, "/sources", method="POST")).status_code == 405


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/health", "/api/healthz", "/healthz", "/health"])
async def test_liveness_reaches_the_api(
    lite_env: None, export_dir: Path, path: str
) -> None:
    resp = await _get(_build(export_dir), path)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_api_routes_answer_under_api_only(
    lite_env: None, export_dir: Path, store: dict[str, Any]
) -> None:
    app = _build(export_dir)
    status = await _get(app, "/api/setup/status")
    assert status.status_code == 200, status.text
    assert status.json()["auth_mode"] == "local_single_user"
    llm = await _get(app, "/api/settings/llm")
    assert llm.status_code == 200, llm.text
    # A root API path is a web path here: the export's 404 page answers.
    root_api = await _get(app, "/setup/status")
    assert root_api.status_code == 404
    assert "not found page" in root_api.text


@pytest.mark.asyncio
async def test_local_models_resolve_once_under_the_mount(
    lite_env: None, export_dir: Path, store: dict[str, Any]
) -> None:
    app = _build(export_dir)
    once = await _get(app, "/api/local-models/status")
    assert once.status_code == 200, once.text
    assert once.json()["mode"] == "none"
    twice = await _get(app, "/api/api/local-models/status")
    assert twice.status_code == 404
    assert twice.headers["content-type"].startswith("application/json")


@pytest.mark.asyncio
async def test_unknown_api_path_is_an_api_404(lite_env: None, export_dir: Path) -> None:
    resp = await _get(_build(export_dir), "/api/no-such-route")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Not Found"}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/", "/sources", "/api/healthz", "/healthz"])
async def test_host_allowlist_applies_to_web_and_api(
    lite_env: None, export_dir: Path, path: str
) -> None:
    resp = await _get(_build(export_dir), path, headers={"host": "rebind.example.com"})
    assert resp.status_code == 400
    assert resp.text == "Invalid host header"


@pytest.mark.asyncio
async def test_without_export_root_points_to_the_api(
    lite_env: None, tmp_path: Path
) -> None:
    app = _build(tmp_path / "missing")
    root = await _get(app, "/")
    assert root.status_code == 200
    assert root.json()["setup_status"] == "/api/setup/status"
    assert (await _get(app, "/sources")).status_code == 404
    assert (await _get(app, "/api/healthz")).json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_root_layout_is_unchanged(store: dict[str, Any]) -> None:
    from api.main import app

    assert (await _get(app, "/api/local-models/status")).status_code == 200
    assert (await _get(app, "/local-models/status")).status_code == 404
    assert (await _get(app, "/setup/status")).status_code == 200


@pytest.mark.asyncio
async def test_lifespan_is_handled_by_the_api() -> None:
    seen: list[str] = []

    async def api(scope: Any, receive: Any, send: Any) -> None:
        seen.append(f"api:{scope['type']}:{scope.get('root_path', '')}")

    async def web(scope: Any, receive: Any, send: Any) -> None:
        seen.append(f"web:{scope['type']}")

    single = SingleApp(api, web)  # type: ignore[arg-type]
    for scope in (
        {"type": "lifespan"},
        {"type": "http", "path": "/api/x", "root_path": ""},
        {"type": "http", "path": "/x", "root_path": ""},
    ):
        await single(scope, None, None)  # type: ignore[arg-type]
    assert seen == ["api:lifespan:", "api:http:/api", "web:http"]
