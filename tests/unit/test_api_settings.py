"""Unit tests for ``GET /settings`` and ``POST /settings``.

The routes delegate to ``core.settings_store``; we patch the module-level
path constants so the test never touches the real ``config/`` directory.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from api.main import app
from core import settings_store


@pytest.fixture
def redirect_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    live = tmp_path / "user_settings.json"
    example = tmp_path / "user_settings.example.json"
    monkeypatch.setattr(settings_store, "_PATH", live)
    monkeypatch.setattr(settings_store, "_EXAMPLE", example)
    return live


@pytest.mark.asyncio
async def test_get_settings_returns_defaults(redirect_settings: Path) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/settings")
    assert resp.status_code == 200
    body = resp.json()
    assert body["backend"] == "openrouter"
    assert body["model_default"] == "inclusionai/ling-2.6-flash:free"
    assert body["model_fallback"] == "openai/gpt-oss-120b:free"
    assert body["base_url"].startswith("https://openrouter.ai")


@pytest.mark.asyncio
async def test_post_settings_persists(redirect_settings: Path) -> None:
    transport = httpx.ASGITransport(app=app)
    payload = {
        "backend": "openrouter",
        "model_default": "openai/gpt-oss-120b:free",
        "model_fallback": "openai/gpt-oss-20b:free",
        "base_url": "https://openrouter.ai/api/v1",
    }
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/settings", json=payload)
    assert resp.status_code == 200
    assert resp.json() == payload
    # file was actually written
    assert redirect_settings.exists()
    # and GET returns it
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        read = await client.get("/settings")
    assert read.json()["model_default"] == "minimax/minimax-m2.5"


@pytest.mark.asyncio
async def test_post_settings_rejects_bad_backend(redirect_settings: Path) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/settings",
            json={
                "backend": "something-else",
                "model_default": "foo",
                "model_fallback": "bar",
                "base_url": "https://example.com",
            },
        )
    assert resp.status_code == 422
