from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.main import create_app, default_web_dist

INDEX_MARKER = "static-index-fixture"
ONBOARDING_MARKER = "static-onboarding-fixture"
RU_MARKER = "static-ru-fixture"
HE_MARKER = "static-he-fixture"
NOT_FOUND_MARKER = "static-not-found-fixture"
SECRET = "outside-export-secret"


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _make_export(tmp_path: Path, *, include_not_found: bool = True) -> Path:
    dist = tmp_path / "web-out"
    dist.mkdir()
    _write(dist / "index.html", f"<!doctype html><main>{INDEX_MARKER}</main>")
    _write(
        dist / "onboarding.html",
        f"<!doctype html><main>{ONBOARDING_MARKER}</main>",
    )
    _write(dist / "ru" / "index.html", f"<!doctype html><main>{RU_MARKER}</main>")
    _write(
        dist / "ru" / "onboarding.html",
        f"<!doctype html><main>{ONBOARDING_MARKER}-ru</main>",
    )
    _write(dist / "he" / "index.html", f"<!doctype html><main>{HE_MARKER}</main>")
    _write(
        dist / "he" / "onboarding.html",
        f"<!doctype html><main>{ONBOARDING_MARKER}-he</main>",
    )
    _write(dist / "docs" / "index.html", "<!doctype html><main>docs-index</main>")
    _write(dist / "docs" / "guide.html", "<!doctype html><main>docs-guide</main>")
    _write(dist / "_next" / "static" / "chunks" / "app-abc.js", "console.log('asset')")
    _write(
        dist / "assets" / "logo.svg",
        '<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"></svg>',
    )
    _write(dist / "robots.txt", "User-agent: *\n")
    if include_not_found:
        _write(dist / "404.html", f"<!doctype html><main>{NOT_FOUND_MARKER}</main>")
    return dist


def _ready(app: object) -> None:
    readiness = app.state.readiness  # type: ignore[attr-defined]
    readiness.migrations = True
    readiness.database = True
    readiness.static_verified = True


def _app(dist: Path, *, require_web: bool = True):
    app = create_app(
        Settings(database_url="postgresql+asyncpg://unused@127.0.0.1:1/unused"),
        web_dist=dist,
        require_web=require_web,
    )
    if require_web:
        _ready(app)
    return app


def _client(app: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        follow_redirects=False,
    )


async def _raw_request(
    app: object,
    path: str,
    *,
    method: str = "GET",
    raw_path: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    messages: list[dict[str, object]] = []

    received = False

    async def receive() -> dict[str, object]:
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict[str, object]) -> None:
        messages.append(message)

    encoded = raw_path if raw_path is not None else path.encode("utf-8")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": encoded,
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"localhost")],
    }
    await app(scope, receive, send)  # type: ignore[operator]
    start = next(message for message in messages if message["type"] == "http.response.start")
    body = b"".join(
        message.get("body", b"")  # type: ignore[union-attr]
        for message in messages
        if message["type"] == "http.response.body"
    )
    headers = {
        key.decode("latin-1").lower(): value.decode("latin-1")
        for key, value in start["headers"]  # type: ignore[union-attr]
    }
    return int(start["status"]), headers, body  # type: ignore[arg-type]


async def test_export_routes_serve_html_and_assets(tmp_path: Path) -> None:
    app = _app(_make_export(tmp_path))
    async with _client(app) as client:
        cases = [
            ("/", INDEX_MARKER, "text/html"),
            ("/onboarding", ONBOARDING_MARKER, "text/html"),
            ("/onboarding/", ONBOARDING_MARKER, "text/html"),
            ("/onboarding.html", ONBOARDING_MARKER, "text/html"),
            ("/ru", RU_MARKER, "text/html"),
            ("/ru/", RU_MARKER, "text/html"),
            ("/ru/index.html", RU_MARKER, "text/html"),
            ("/ru/onboarding", f"{ONBOARDING_MARKER}-ru", "text/html"),
            ("/ru/onboarding.html", f"{ONBOARDING_MARKER}-ru", "text/html"),
            ("/he", HE_MARKER, "text/html"),
            ("/he/onboarding", f"{ONBOARDING_MARKER}-he", "text/html"),
            ("/docs", "docs-index", "text/html"),
            ("/docs/guide", "docs-guide", "text/html"),
            ("/_next/static/chunks/app-abc.js", "console.log('asset')", "javascript"),
            ("/assets/logo.svg", "<svg", "image/svg+xml"),
            ("/robots.txt", "User-agent", "text/plain"),
        ]
        for path, marker, media_type in cases:
            response = await client.get(path)
            assert response.status_code == 200, path
            assert marker in response.text, path
            assert media_type in response.headers["content-type"], path
            if media_type == "text/html":
                cache = response.headers.get("cache-control", "")
                assert "immutable" not in cache, path
                assert "no-cache" in cache, path


async def test_root_asset_directory_with_a_dot_in_its_name(tmp_path: Path) -> None:
    dist = _make_export(tmp_path).rename(tmp_path / "release.20261208T081933Z")
    app = _app(dist)
    async with _client(app) as client:
        response = await client.get("/")
    assert response.status_code == 200
    assert INDEX_MARKER in response.text


async def test_head_returns_headers_without_a_body(tmp_path: Path) -> None:
    app = _app(_make_export(tmp_path))
    async with _client(app) as client:
        for path in ("/", "/onboarding", "/ru/onboarding", "/assets/logo.svg"):
            response = await client.head(path)
            assert response.status_code == 200, path
            assert response.content == b"", path


async def test_unknown_html_route_uses_exported_404(tmp_path: Path) -> None:
    app = _app(_make_export(tmp_path))
    async with _client(app) as client:
        response = await client.get("/does-not-exist")
        assert response.status_code == 404
        assert NOT_FOUND_MARKER in response.text
        assert "text/html" in response.headers["content-type"]


async def test_unknown_route_without_exported_404_is_sanitized_json(tmp_path: Path) -> None:
    app = _app(_make_export(tmp_path, include_not_found=False))
    async with _client(app) as client:
        response = await client.get("/does-not-exist")
        assert response.status_code == 404
        assert response.headers["content-type"].startswith("application/json")
        assert response.json() == {"detail": "Not Found"}
        assert "traceback" not in response.text.lower()


async def test_unknown_api_route_stays_json_even_with_404_html(tmp_path: Path) -> None:
    app = _app(_make_export(tmp_path))
    async with _client(app) as client:
        for path in ("/api/does-not-exist", "/api", "/api/onboarding/nope"):
            response = await client.get(path)
            assert response.status_code == 404, path
            assert response.headers["content-type"].startswith("application/json")
            assert NOT_FOUND_MARKER not in response.text


async def test_not_ready_export_routes_are_503(tmp_path: Path) -> None:
    app = create_app(
        Settings(database_url="postgresql+asyncpg://unused@127.0.0.1:1/unused"),
        web_dist=_make_export(tmp_path),
    )
    async with _client(app) as client:
        for path in ("/", "/onboarding", "/ru/onboarding", "/assets/logo.svg"):
            response = await client.get(path)
            assert response.status_code == 503, path
            assert ONBOARDING_MARKER not in response.text, path
            assert "synthetic" not in response.text, path
            if path.endswith(".svg"):
                assert response.headers["content-type"].startswith("text/html")
            assert "http-equiv=\"refresh\"" in response.text
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["retry-after"] == "2"
        readiness = await client.get("/api/healthz")
        assert readiness.status_code == 503
        assert readiness.json()["status"] == "not_ready"


async def test_api_only_never_serves_the_export(tmp_path: Path) -> None:
    app = create_app(
        Settings(database_url="postgresql+asyncpg://unused@127.0.0.1:1/unused"),
        web_dist=_make_export(tmp_path),
        require_web=False,
    )
    app.state.readiness.migrations = True
    app.state.readiness.database = True
    async with _client(app) as client:
        for path in ("/", "/onboarding", "/ru", "/assets/logo.svg"):
            response = await client.get(path)
            assert response.status_code == 404, path
            assert INDEX_MARKER not in response.text
            assert ONBOARDING_MARKER not in response.text
        readiness = await client.get("/api/healthz")
        assert readiness.status_code == 200


async def test_traversal_and_encoded_paths_are_rejected(tmp_path: Path) -> None:
    dist = _make_export(tmp_path)
    outside = tmp_path / "secret.txt"
    outside.write_text(SECRET, encoding="utf-8")
    (dist / "escape.txt").symlink_to(outside)
    app = _app(dist)

    paths = [
        "/../secret.txt",
        "/onboarding/../../secret.txt",
        "/_next/../secret.txt",
        "/%2e%2e/secret.txt",
        "/..%2fsecret.txt",
        "/onboarding%00.html",
        "/onboarding\\..\\secret.txt",
        "/escape.txt",
        "/docs/../../secret.txt",
    ]
    for path in paths:
        status, _, body = await _raw_request(app, path)
        assert status == 404, path
        assert SECRET.encode() not in body, path

    status, _, body = await _raw_request(app, "/../secret.txt", method="HEAD")
    assert status == 404
    assert SECRET.encode() not in body


async def test_bad_host_cannot_read_the_export(tmp_path: Path) -> None:
    app = _app(_make_export(tmp_path))
    async with _client(app) as client:
        response = await client.get(
            "/onboarding", headers={"host": "evil.example"}
        )
        assert response.status_code == 400
        assert ONBOARDING_MARKER not in response.text


async def test_repository_export_serves_real_onboarding_routes() -> None:
    dist = default_web_dist()
    if not (dist / "onboarding.html").is_file():
        pytest.skip(f"no built static export at {dist}")
    app = _app(dist)
    async with _client(app) as client:
        for path in (
            "/onboarding",
            "/onboarding.html",
            "/ru/onboarding",
            "/ru/onboarding.html",
            "/he/onboarding",
            "/he/onboarding.html",
        ):
            response = await client.get(path)
            assert response.status_code == 200, path
            assert "text/html" in response.headers["content-type"], path


async def test_static_export_recovers_without_an_app_restart(tmp_path: Path) -> None:
    dist = tmp_path / "web-out"
    app = create_app(
        Settings(database_url="postgresql+asyncpg://unused@127.0.0.1:1/unused"),
        web_dist=dist,
        require_web=True,
    )
    app.state.readiness.migrations = True
    app.state.readiness.database = True
    app.state.readiness.static_verified = False

    async with _client(app) as client:
        assert (await client.get("/api/healthz")).status_code == 503
        assert (await client.get("/")).status_code == 503

        _make_export(tmp_path)

        recovered = await client.get("/api/healthz")
        assert recovered.status_code == 200
        assert recovered.json()["checks"]["static"] is True
        root = await client.get("/")
        assert root.status_code == 200
        assert INDEX_MARKER in root.text
