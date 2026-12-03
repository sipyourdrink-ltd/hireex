"""``GET /sources``: the job sources and agent signals a settings UI lists.

Offline: the settings row is an in-memory dict; the route reads settings and
makes no network call.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from api.main import app
from core import settings_store
from core.sources import registry

KEPT = ["greenhouse", "lever", "ashby", "remoteok"]


@pytest.fixture
def row(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    data: dict[str, Any] = {}
    monkeypatch.setattr(registry, "load_user_settings", lambda *_a, **_k: dict(data))
    monkeypatch.setattr(
        settings_store, "load_user_settings", lambda *_a, **_k: dict(data)
    )
    for name in (
        "AGENT_SIGNALS_HN_WHO_HIRING",
        "AGENT_SIGNALS_FUNDING_RSS",
        "AGENT_TOOLS_TAVILY_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    return data


async def _get() -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost:8080"
    ) as c:
        return await c.get("/sources")


@pytest.mark.asyncio
async def test_lists_only_the_kept_sources_all_off(row: dict[str, Any]) -> None:
    resp = await _get()
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] == KEPT
    assert body["enabled"] == []
    assert [s["id"] for s in body["data"]] == KEPT
    names = {s["id"]: s["display_name"] for s in body["data"]}
    assert names == {
        "greenhouse": "Greenhouse",
        "lever": "Lever",
        "ashby": "Ashby",
        "remoteok": "Remote OK",
    }
    for source in body["data"]:
        assert source["enabled"] is False
        assert source["needs_key"] is False
        assert source["attribution"]
        # Fields the existing settings UI reads stay in place.
        assert {"name", "label", "requires_auth", "default_on"} <= set(source)
    remoteok = next(s for s in body["data"] if s["id"] == "remoteok")
    assert "credits Remote OK" in remoteok["attribution"]


@pytest.mark.asyncio
async def test_enabled_follows_the_users_toggles(row: dict[str, Any]) -> None:
    row["source_enabled"] = {
        "remoteok": True,
        "lever": True,
        "greenhouse": False,
        "elsewhere": True,
    }
    body = (await _get()).json()
    assert body["enabled"] == ["lever", "remoteok"]
    assert "elsewhere" not in body["available"]


@pytest.mark.asyncio
async def test_signals_are_listed_separately(
    row: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    body = (await _get()).json()
    signals = {s["id"]: s for s in body["signals"]}
    assert list(signals) == ["hn_who_hiring", "funding_rss", "web_search"]
    assert not set(signals) & set(body["available"])
    assert signals["web_search"]["needs_key"] is True
    assert signals["web_search"]["enabled"] is False  # no Tavily key stored
    assert signals["hn_who_hiring"]["needs_key"] is False
    for signal in signals.values():
        assert set(signal) == {
            "id",
            "display_name",
            "enabled",
            "needs_key",
            "attribution",
        }
        assert signal["attribution"]

    row["tavily_api_key"] = "tvly-user-own"
    monkeypatch.setenv("AGENT_SIGNALS_FUNDING_RSS", "false")
    body = (await _get()).json()
    signals = {s["id"]: s for s in body["signals"]}
    assert signals["web_search"]["enabled"] is True
    assert signals["funding_rss"]["enabled"] is False
    assert "tvly-user-own" not in str(body)
