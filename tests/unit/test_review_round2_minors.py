"""Minor findings of review round 2 (catalog call, default secrets, docs)."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import httpx
import pytest

from api.main import app
from api.routes import catalog

_REPO = Path(__file__).resolve().parents[2]


async def _catalog(monkeypatch: pytest.MonkeyPatch, row: dict[str, Any]) -> Any:
    from core import settings_store

    calls: list[str] = []

    async def _fetch() -> list[dict[str, Any]]:
        calls.append("openrouter")
        return [{"id": "vendor/model:free", "name": "Model", "pricing": {}}]

    monkeypatch.setattr(settings_store, "load_user_settings", lambda *_a, **_k: row)
    monkeypatch.setattr(catalog, "_fetch_openrouter_models", _fetch)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        r = await c.get("/openrouter/models")
    return r, calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "row",
    [
        {},  # no key: AI off
        {"backend": "ollama", "llm_local_model": "llama3.2"},
        {"backend": "none", "openrouter_api_key": "sk-or-own"},
    ],
)
async def test_provider_catalog_is_not_fetched_outside_own_key_mode(
    monkeypatch: pytest.MonkeyPatch, row: dict[str, Any]
) -> None:
    r, calls = await _catalog(monkeypatch, row)
    assert r.status_code == 409
    assert r.json()["detail"]["kind"] == "catalog_needs_own_key"
    assert calls == []


@pytest.mark.asyncio
async def test_provider_catalog_in_own_key_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r, calls = await _catalog(
        monkeypatch, {"backend": "openrouter", "openrouter_api_key": "sk-or-own"}
    )
    assert r.status_code == 200, r.text
    assert calls == ["openrouter"]


def test_compose_ships_no_default_database_passwords() -> None:
    compose = (_REPO / "docker-compose.yml").read_text(encoding="utf-8")
    assert not re.search(r"\$\{(POSTGRES|GOTRUE_DB)_PASSWORD:-", compose)
    env = (_REPO / ".env.example").read_text(encoding="utf-8")
    assert "POSTGRES_PASSWORD=postgres" not in env


def test_lite_docs_mention_the_embedding_model_download() -> None:
    docs = (_REPO / "docs" / "lite-mode.md").read_text(encoding="utf-8")
    assert "embedding model" in docs
    assert "Hugging Face" in docs
