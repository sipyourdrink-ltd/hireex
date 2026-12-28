"""The one-tap onboarding path: free-model recommendation and key honesty.

Tests use a synthetic public catalog for Lite and a small executable script
for installations with an external catalog tool. The key check goes
through the same async transport seam the rest of the LLM routes use.
"""

from __future__ import annotations

import stat
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.main import create_app
from app.routes import llm as llm_routes
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_llm_local_options import application
from test_settings import settings_database as settings_database

SECRET_KEY = "sk-or-v1-onboarding-path-secret"
AUTH_KEY_URL = "https://openrouter.ai/api/v1/auth/key"
CATALOG_LINES = [
    "nvidia/nemotron-3-ultra-550b-a55b:free                  ctx= 1000000  tools=True   free",
    "google/gemma-4-31b-it:free                              ctx=  262144  tools=True   free",
    "~recursive/flint-latest:free                            ctx=  262144  tools=True   free",
    "openai/no-tools-model:free                              ctx=  131072  tools=False  free",
]


class KeyTransport(httpx.AsyncBaseTransport):
    def __init__(self, responder: Callable[[httpx.Request], httpx.Response]):
        self.responder = responder
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responder(request)


def _key_response(
    is_free_tier: bool = False, request: httpx.Request | None = None
) -> httpx.Response:
    return httpx.Response(
        200,
        request=request,
        json={
            "data": {
                "label": SECRET_KEY,
                "usage": 0.01,
                "limit": 0.1,
                "limit_remaining": 0.09,
                "is_free_tier": is_free_tier,
                "is_management_key": False,
                "is_provisioning_key": False,
            }
        },
    )


def _write_harness(tmp_path: Path, body: str) -> Path:
    binary = tmp_path / "openrouter-harness"
    binary.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    return binary


def _catalog_harness(tmp_path: Path, record: Path | None = None) -> Path:
    lines = "\n".join(CATALOG_LINES)
    if record is None:
        body = f"cat <<'EOF'\n{lines}\nEOF\n"
    else:
        body = f"printf '%s\\n' \"$@\" > {record}\ncat <<'EOF'\n{lines}\nEOF\n"
    return _write_harness(tmp_path, body)


async def _grant_user_settings(database_url: str) -> None:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("GRANT SELECT, INSERT, UPDATE, DELETE ON user_settings TO hireex_app")
            )
    finally:
        await engine.dispose()


@pytest.fixture
async def recommend_api(
    settings_database: str, tmp_path: Path
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    await _grant_user_settings(settings_database)
    app = create_app(
        Settings(database_url=settings_database),
        require_web=False,
        data_dir=tmp_path / "users",
    )
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield app, client


def test_free_catalog_excludes_paid_ids_even_when_the_harness_calls_them_free() -> None:
    output = "\n".join([
        "example/paid ctx= 4096 tools=True free",
        "example/model:free:paid ctx= 4096 tools=True free",
        "example/model:paid:free ctx= 4096 tools=True free",
        "example/no-tools:free ctx= 4096 tools=False free",
        "example/eligible:free ctx= 4096 tools=True free",
    ])
    models = llm_routes.parse_harness_catalog(output, limit=1)
    assert [model.id for model in models] == ["example/eligible:free"]


@pytest.mark.parametrize("status", [200, 401, 503])
async def test_free_model_preview_checks_only_the_supplied_key_without_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    transport = KeyTransport(
        lambda request: _key_response(request=request)
        if status == 200 else httpx.Response(status, request=request)
    )
    app, user = application(tmp_path, transport)
    store = LlmSettingsStore(tmp_path)
    store.write(user.id, LlmSettingsPatch(
        provider="own_key", model="example/previous", api_key="synthetic-previous-key"
    ))
    before = store.path(user.id).read_bytes()
    monkeypatch.setenv(llm_routes.HARNESS_BIN_ENV, str(_catalog_harness(tmp_path)))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = await client.post("/api/llm/recommend", json={"api_key": SECRET_KEY})
        assert result.status_code == 200
        assert result.headers["cache-control"] == "no-store"
        assert SECRET_KEY not in result.text and "synthetic-previous-key" not in result.text
        expected = {200: "ok", 401: "unauthorized", 503: "unreachable"}
        assert result.json()["key"]["status"] == expected[status]
        assert result.json()["recommended_model"].endswith(":free")
        assert len(transport.requests) == 1
        assert transport.requests[0].url == httpx.URL(AUTH_KEY_URL)
        assert transport.requests[0].headers["authorization"] == f"Bearer {SECRET_KEY}"

        monkeypatch.setenv(llm_routes.HARNESS_BIN_ENV, str(tmp_path / "missing"))
        unavailable = await client.post("/api/llm/recommend", json={"api_key": SECRET_KEY})
        assert unavailable.status_code == 503
        assert SECRET_KEY not in unavailable.text
        assert len(transport.requests) == 1
        assert store.path(user.id).read_bytes() == before


@pytest.mark.parametrize("mode", ["valid", "paid", "no-tools", "malformed", "redirect", "outage"])
async def test_stock_lite_checks_the_public_catalog_without_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.delenv(llm_routes.HARNESS_BIN_ENV, raising=False)
    monkeypatch.setattr(llm_routes, "_harness_path", lambda: None)

    def reply(request: httpx.Request) -> httpx.Response:
        if str(request.url) == AUTH_KEY_URL:
            assert mode == "valid"
            assert request.headers["authorization"] == f"Bearer {SECRET_KEY}"
            return _key_response(request=request)
        assert request.method == "GET"
        assert str(request.url) == "https://openrouter.ai/api/v1/models?supported_parameters=tools"
        assert "authorization" not in request.headers and not request.content
        if mode == "redirect":
            return httpx.Response(302, headers={"location": "https://example.invalid"})
        if mode == "outage":
            return httpx.Response(503)
        if mode == "malformed":
            return httpx.Response(200, content=b"not JSON")
        model = {
            "id": "test/lite:free",
            "context_length": 8192,
            "supported_parameters": [] if mode == "no-tools" else ["tools"],
            "pricing": {
                "prompt": "0", "completion": "0.0", "request": "1" if mode == "paid" else "0"
            },
        }
        return httpx.Response(200, json={"data": [dict(model, id="test/paid"), model, model]})

    transport = KeyTransport(reply)
    app, user = application(tmp_path, transport)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post("/api/llm/recommend", json={"api_key": SECRET_KEY})
    assert SECRET_KEY not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert not LlmSettingsStore(tmp_path).path(user.id).exists()
    if mode == "valid":
        assert response.status_code == 200 and len(transport.requests) == 2
        assert response.json()["recommended_model"] == "test/lite:free"
        assert len(response.json()["models"]) == 1
    else:
        assert response.status_code == 503 and len(transport.requests) == 1


async def test_recommend_returns_tool_models_while_no_key_is_configured(
    recommend_api: tuple[Any, httpx.AsyncClient],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, client = recommend_api
    arguments = tmp_path / "arguments.txt"
    monkeypatch.setenv(
        llm_routes.HARNESS_BIN_ENV, str(_catalog_harness(tmp_path, arguments))
    )

    response = await client.get("/api/llm/recommend")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert [model["id"] for model in body["models"]] == [
        "nvidia/nemotron-3-ultra-550b-a55b:free",
        "google/gemma-4-31b-it:free",
    ]
    assert body["models"][0]["context_length"] == 1000000
    assert body["recommended_model"] == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert body["key"] == {
        "configured": False,
        "checked": False,
        "status": "not_configured",
        "limit_usd": None,
        "limit_remaining_usd": None,
        "usage_usd": None,
        "is_free_tier": None,
        "requests_today": 50,
        "requests_per_minute": 20,
        "basis": "default",
    }
    assert body["keys_url"].startswith("https://openrouter.ai/sign-in?redirect_url=")
    assert arguments.read_text().split() == [
        "catalog",
        "list",
        "--free-only",
        "--require-tools",
        "--limit",
        "5",
    ]
    assert app.state.settings_store.data_dir is not None


async def test_saved_key_reports_allowance_without_echoing_it(
    recommend_api: tuple[Any, httpx.AsyncClient],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, client = recommend_api
    monkeypatch.setenv(llm_routes.HARNESS_BIN_ENV, str(_catalog_harness(tmp_path)))
    app.state.llm_transport = transport = KeyTransport(
        lambda request: _key_response(is_free_tier=False, request=request)
    )

    saved = await client.put(
        "/api/llm/settings",
        json={
            "provider": "own_key",
            "api_key": SECRET_KEY,
            "model": "nvidia/nemotron-3-ultra-550b-a55b:free",
        },
    )
    assert saved.status_code == 200
    assert SECRET_KEY not in saved.text

    response = await client.get("/api/llm/recommend")

    assert response.status_code == 200
    assert SECRET_KEY not in response.text
    assert transport.requests[0].url == httpx.URL(AUTH_KEY_URL)
    assert transport.requests[0].headers["authorization"] == f"Bearer {SECRET_KEY}"
    key = response.json()["key"]
    assert key["status"] == "ok"
    assert key["checked"] is True
    assert key["limit_usd"] == pytest.approx(0.1)
    assert key["limit_remaining_usd"] == pytest.approx(0.09)
    assert key["usage_usd"] == pytest.approx(0.01)
    assert key["is_free_tier"] is False
    assert key["requests_today"] == 1000
    assert key["basis"] == "key"


async def test_free_tier_key_reports_fifty_requests_and_a_rejected_key_is_honest(
    recommend_api: tuple[Any, httpx.AsyncClient],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, client = recommend_api
    monkeypatch.setenv(llm_routes.HARNESS_BIN_ENV, str(_catalog_harness(tmp_path)))
    app.state.llm_transport = KeyTransport(
        lambda request: _key_response(is_free_tier=True, request=request)
    )

    await client.put(
        "/api/llm/settings", json={"provider": "own_key", "api_key": SECRET_KEY}
    )
    allowed = (await client.get("/api/llm/recommend")).json()["key"]
    assert allowed["requests_today"] == 50
    assert allowed["is_free_tier"] is True

    app.state.llm_transport = KeyTransport(
        lambda request: httpx.Response(
            401, request=request, json={"error": {"message": "invalid key"}}
        )
    )
    rejected = await client.get("/api/llm/recommend")
    assert rejected.status_code == 200
    body = rejected.json()
    assert body["key"]["status"] == "unauthorized"
    assert body["key"]["checked"] is False
    assert body["key"]["requests_today"] == 50
    assert body["recommended_model"] == "nvidia/nemotron-3-ultra-550b-a55b:free"
    assert SECRET_KEY not in rejected.text


async def test_missing_harness_answers_503_honestly(
    recommend_api: tuple[Any, httpx.AsyncClient],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _app, client = recommend_api
    monkeypatch.setenv(llm_routes.HARNESS_BIN_ENV, str(tmp_path / "absent-harness"))

    response = await client.get("/api/llm/recommend")

    assert response.status_code == 503
    assert response.json()["detail"] == "the free-model catalog tool is not installed"
    assert response.headers["cache-control"] == "no-store"


async def test_harness_timeout_is_bounded(
    recommend_api: tuple[Any, httpx.AsyncClient],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _app, client = recommend_api
    monkeypatch.setenv(
        llm_routes.HARNESS_BIN_ENV,
        str(_write_harness(tmp_path, "sleep 5\nprintf 'should not wait' \n")),
    )
    monkeypatch.setattr(llm_routes, "HARNESS_TIMEOUT_SECONDS", 0.2)

    response = await client.get("/api/llm/recommend")

    assert response.status_code == 503
    assert response.json()["detail"] == "the free-model catalog check timed out"


def test_harness_table_parser_skips_unsupported_and_unstorable_ids() -> None:
    models = llm_routes.parse_harness_catalog("\n".join(CATALOG_LINES), 5)

    assert [(model.id, model.context_length) for model in models] == [
        ("nvidia/nemotron-3-ultra-550b-a55b:free", 1000000),
        ("google/gemma-4-31b-it:free", 262144),
    ]
