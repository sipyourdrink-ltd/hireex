"""Local Ollama recommendations/pull endpoints + domain allowlist.

No real model is ever downloaded: every pull goes through a fake runner
installed on ``app.state.local_pull_runner`` (or injected into
``domain.local_models.pull_model``), so no network and no subprocess run
in these tests. Pulling must never change the saved provider/model
settings -- that stays a separate explicit Save.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.main import create_app
from app.routes.llm import router as llm_router
from domain.local_models import (
    KNOWN_MODELS,
    LocalModelError,
    checked_model,
    pull_model,
)
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_settings import settings_database as settings_database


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
async def llm_api(
    settings_database: str, tmp_path: Path
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    await _grant_user_settings(settings_database)
    app = create_app(
        Settings(database_url=settings_database),
        require_web=False,
        data_dir=tmp_path / "users",
    )
    app.include_router(llm_router)
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield app, client


# ---------------------------------------------------------------------------
# Domain allowlist
# ---------------------------------------------------------------------------


def test_checked_model_allows_only_the_known_allowlist() -> None:
    for name in KNOWN_MODELS:
        assert checked_model(name) == name
    for bad in (
        "qwen2.5:7b",
        "llama3.2",
        "https://evil.example/model",
        "evil.example/qwen2.5:7b-instruct",
        "",
        None,
        123,
    ):
        with pytest.raises(LocalModelError):
            checked_model(bad)


async def test_pull_model_never_falls_back_and_never_touches_runner_for_unknown() -> None:
    calls: list[str] = []

    async def fake(model: str) -> dict[str, Any]:
        calls.append(model)
        return {"ok": True, "status": "pulled", "model": model}

    refused = await pull_model("not-a-known-model", runner=fake)
    assert refused["ok"] is False
    assert refused["status"] == "invalid_model"
    assert calls == []

    pulled = await pull_model("qwen2.5:7b-instruct", runner=fake)
    assert pulled == {"ok": True, "status": "pulled", "model": "qwen2.5:7b-instruct"}
    assert calls == ["qwen2.5:7b-instruct"]


async def test_pull_model_reports_timeout_and_failure_without_fallback() -> None:
    async def slow(model: str) -> dict[str, Any]:
        raise TimeoutError

    async def boom(model: str) -> dict[str, Any]:
        raise RuntimeError("synthetic failure")

    assert (await pull_model("qwen2.5:3b-instruct", runner=slow))["status"] == "timeout"
    assert (await pull_model("qwen2.5:3b-instruct", runner=boom))["status"] == "failed"


# ---------------------------------------------------------------------------
# HTTP surface
# ---------------------------------------------------------------------------


async def test_local_recommendations_report_hardware_and_tier(
    llm_api: tuple[Any, httpx.AsyncClient],
) -> None:
    _app, client = llm_api
    response = await client.get("/api/llm/local/recommendations")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert set(body) == {
        "hardware",
        "recommended_model",
        "reason",
        "requires_pull",
        "requires_confirmation",
        "known_models",
        "ollama_installed",
    }
    hardware = body["hardware"]
    assert set(hardware) == {
        "platform",
        "machine",
        "cpu_count",
        "memory_gb",
        "supports_local_model",
    }
    assert body["recommended_model"] in KNOWN_MODELS
    assert body["requires_pull"] is True
    assert body["requires_confirmation"] is True
    assert body["known_models"] == list(KNOWN_MODELS)


async def test_local_pull_requires_explicit_confirmation(
    llm_api: tuple[Any, httpx.AsyncClient],
) -> None:
    app, client = llm_api
    calls: list[str] = []

    async def fake(model: str) -> dict[str, Any]:
        calls.append(model)
        return {"ok": True, "status": "pulled", "model": model}

    app.state.local_pull_runner = fake

    unconfirmed = await client.post(
        "/api/llm/local/pull", json={"model": "qwen2.5:7b-instruct"}
    )
    assert unconfirmed.status_code == 200
    assert unconfirmed.json()["ok"] is False
    assert unconfirmed.json()["status"] == "confirmation_required"
    assert calls == []

    pulled = await client.post(
        "/api/llm/local/pull",
        json={"model": "qwen2.5:7b-instruct", "confirm": True},
    )
    assert pulled.status_code == 200
    assert pulled.json() == {
        "ok": True,
        "status": "pulled",
        "model": "qwen2.5:7b-instruct",
        "message": None,
    }
    assert calls == ["qwen2.5:7b-instruct"]


async def test_local_pull_refuses_unknown_models_without_calling_runner(
    llm_api: tuple[Any, httpx.AsyncClient],
) -> None:
    app, client = llm_api
    calls: list[str] = []

    async def fake(model: str) -> dict[str, Any]:
        calls.append(model)
        return {"ok": True, "status": "pulled", "model": model}

    app.state.local_pull_runner = fake

    for bad in ("llama3.2", "https://evil.example/model", "qwen2.5:7b"):
        response = await client.post(
            "/api/llm/local/pull", json={"model": bad, "confirm": True}
        )
        assert response.status_code == 200
        assert response.json()["ok"] is False
        assert response.json()["status"] == "invalid_model"
    assert calls == []


async def test_local_pull_does_not_change_saved_settings(
    llm_api: tuple[Any, httpx.AsyncClient],
) -> None:
    app, client = llm_api

    async def fake(model: str) -> dict[str, Any]:
        return {"ok": True, "status": "pulled", "model": model}

    app.state.local_pull_runner = fake

    before = await client.get("/api/llm/settings")
    assert before.status_code == 200
    pulled = await client.post(
        "/api/llm/local/pull",
        json={"model": "qwen2.5:7b-instruct", "confirm": True},
    )
    assert pulled.status_code == 200
    after = await client.get("/api/llm/settings")
    assert after.status_code == 200
    assert after.json() == before.json()
