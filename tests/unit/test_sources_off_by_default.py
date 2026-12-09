"""Every job source is off until the user turns it on (review round 2, verdict 187).

A fresh user's settings enable no source, discovery builds no adapter,
``/setup/status`` reports the sources as off with an open ``sources`` step,
and the user turns sources on in settings.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from api.main import app
from api.routes import settings as settings_route, setup
from core import settings_store
from core.sources import all_sources, registry


@pytest.fixture
def row(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A fresh user's settings row (the store defaults), saved in memory."""
    data: dict[str, Any] = {
        k: (dict(v) if isinstance(v, dict) else v)
        for k, v in settings_store._DEFAULTS.items()
    }

    def _load(*_a: Any, **_k: Any) -> dict[str, Any]:
        return dict(data)

    def _save(_uid: object, update: dict[str, Any]) -> None:
        data.update({k: v for k, v in update.items() if v is not None})

    for module in (setup, settings_route, registry):
        monkeypatch.setattr(module, "load_user_settings", _load)
    monkeypatch.setattr(settings_route, "save_user_settings", _save)
    return data


async def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as c:
        return await c.request(method, path, **kwargs)


def test_defaults_enable_no_source() -> None:
    flags = settings_store._DEFAULTS["source_enabled"]
    assert set(flags) == set(all_sources())
    assert not any(flags.values())


def test_a_fresh_user_has_no_enabled_adapter(row: dict[str, Any]) -> None:
    assert registry.get_enabled_names("00000000-0000-4000-8000-000000000001") == []
    assert registry.get_enabled_adapters("00000000-0000-4000-8000-000000000001") == []
    assert not any(s["enabled"] for s in registry.describe_sources("u"))


@pytest.mark.asyncio
async def test_setup_status_reports_sources_off_with_a_step(
    row: dict[str, Any],
) -> None:
    r = await _call("GET", "/setup/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["sources_enabled"] == []
    assert body["sources_available"] == list(all_sources())
    step = next(s for s in body["steps"] if s["id"] == "sources")
    assert step == {"id": "sources", "done": False, "settings_path": "/settings"}


@pytest.mark.asyncio
async def test_the_user_turns_sources_on_in_settings(row: dict[str, Any]) -> None:
    current = (await _call("GET", "/settings")).json()
    current["source_enabled"] = {"remoteok": True}
    saved = await _call("POST", "/settings", json=current)
    assert saved.status_code == 200, saved.text
    status = (await _call("GET", "/setup/status")).json()
    assert status["sources_enabled"] == ["remoteok"]
    assert next(s for s in status["steps"] if s["id"] == "sources")["done"] is True
    assert registry.get_enabled_names("u") == ["remoteok"]


@pytest.mark.asyncio
async def test_tavily_key_via_settings_needs_the_notice(row: dict[str, Any]) -> None:
    current = (await _call("GET", "/settings")).json()
    current["tavily_api_key"] = "tvly-own-key"
    refused = await _call("POST", "/settings", json=current)
    assert refused.status_code == 422
    assert refused.json()["detail"]["kind"] == "notice_not_acknowledged"
    assert not row.get("tavily_api_key")
    current["tavily_notice_acknowledged"] = True
    ok = await _call("POST", "/settings", json=current)
    assert ok.status_code == 200, ok.text
    assert row["tavily_api_key"] == "tvly-own-key"
    assert "tavily_notice_acknowledged" not in row
