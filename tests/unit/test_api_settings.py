"""Unit tests for ``GET /settings`` and ``POST /settings``.

The routes delegate to ``core.settings_store`` (one ``user_settings`` row
per user). The store functions are replaced with an in-memory row that
keeps the UPSERT contract (a ``None`` value keeps the stored one), so the
test never touches a database.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from api.main import app
from api.routes import settings as settings_route
from core import settings_store


@pytest.fixture
def stored(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """In-memory ``user_settings`` row behind the settings routes."""
    row: dict[str, Any] = {}

    def _load(_user_id: Any = None) -> dict[str, Any]:
        return {**settings_store._DEFAULTS, **row}

    def _save(_user_id: Any, data: dict[str, Any]) -> None:
        row.update({k: v for k, v in data.items() if v is not None})

    monkeypatch.setattr(settings_route, "load_user_settings", _load)
    monkeypatch.setattr(settings_route, "save_user_settings", _save)
    return row


@pytest.mark.asyncio
async def test_get_settings_returns_defaults(stored: dict[str, Any]) -> None:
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
async def test_post_settings_persists(stored: dict[str, Any]) -> None:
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
    body = resp.json()
    assert {k: body[k] for k in payload} == payload
    # the row was actually written
    assert {k: stored[k] for k in payload} == payload
    # and GET returns it
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        read = await client.get("/settings")
    assert read.json()["model_default"] == "openai/gpt-oss-120b:free"
    assert read.json()["model_fallback"] == "openai/gpt-oss-20b:free"


@pytest.mark.asyncio
async def test_post_settings_rejects_bad_backend(stored: dict[str, Any]) -> None:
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
    assert stored == {}
