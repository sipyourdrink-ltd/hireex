"""Agent web search runs only on the signed-in user's own Tavily key (review M1).

There is no installation-wide key: ``TAVILY_API_KEY``,
``AGENT_TOOLS_TAVILY_API_KEY`` and a ``tavily_api_key`` entry in
``settings.toml`` are ignored. Without a user key the feature is off and
says so; no Tavily request is made.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from core.agents.adapters import tavily as tavily_adapter
from core.agents.adapters.web_search import get_enabled_web_search
from core.agents.config import TAVILY_NO_USER_KEY_MESSAGE, AgentConfig, AgentTools
from core.agents.tavily_augment import fire_query_augment_seed
from core.agents.tavily_wallet import WalletDecision

# Captured before the autouse fixture swaps in the no-network client.
_RealAsyncClient = httpx.AsyncClient

_WITH_KEY = "00000000-0000-4000-8000-00000000c001"
_WITHOUT_KEY = "00000000-0000-4000-8000-00000000c002"
_USER_KEY = "tvly-user-own-key"
_ENV_KEYS = {
    "TAVILY_API_KEY": "tvly-installation-env",
    "AGENT_TOOLS_TAVILY_API_KEY": "tvly-installation-tools",
}


class _SpyTavily:
    """Records every construction and search; never touches the network."""

    built: list[str] = []
    searches: list[str] = []

    def __init__(self, api_key: str | None = None, **_kwargs: Any) -> None:
        if not api_key:
            raise tavily_adapter.TavilyUnavailable("Tavily API key missing")
        type(self).built.append(api_key)

    async def search(self, query: str, *, max_results: int = 10) -> list[Any]:
        type(self).searches.append(query)
        return []


class _AuditSpy:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def write(
        self, *, event: str, ref_ids: dict[str, Any] | None = None, **_: Any
    ) -> None:
        self.events.append({"event": event, "ref_ids": dict(ref_ids or {})})


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Installation keys in the env, one user with a key, no network."""
    for name, value in _ENV_KEYS.items():
        monkeypatch.setenv(name, value)
    from core import settings_store

    def _load(user_id: Any = None) -> dict[str, Any]:
        if user_id == _WITH_KEY:
            return {"tavily_api_key": _USER_KEY}
        return {"tavily_api_key": None}

    monkeypatch.setattr(settings_store, "load_user_settings", _load)
    _SpyTavily.built = []
    _SpyTavily.searches = []
    monkeypatch.setattr(tavily_adapter, "TavilyWebSearch", _SpyTavily)

    from core.agents import tavily_wallet as wallet_mod

    async def _allow(_self: Any, *, user_id: str | None) -> WalletDecision:
        return WalletDecision(allowed=True, reason="ok")

    monkeypatch.setattr(wallet_mod.TavilyWallet, "try_consume", _allow)

    def _no_network(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"unexpected HTTP request to {request.url}")

    def _client(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(_no_network)
        return _RealAsyncClient(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _client)


def test_installation_keys_are_ignored() -> None:
    tools = AgentTools(tavily_api_key="tvly-from-settings-toml")  # type: ignore[call-arg]
    assert not hasattr(tools, "tavily_api_key")
    assert tools.tavily_key_for_user(None) is None
    assert tools.resolve_tavily_key_with_source(None) is None
    assert tools.tavily_key_for_user(_WITHOUT_KEY) is None


def test_user_key_is_the_only_key() -> None:
    tools = AgentTools()
    assert tools.resolve_tavily_key_with_source(_WITH_KEY) == (_USER_KEY, "user")
    assert tools.tavily_key_for_user(_WITH_KEY) == _USER_KEY


def test_web_search_tool_off_without_user_key() -> None:
    cfg = AgentConfig(tools=AgentTools())
    assert get_enabled_web_search(cfg) is None
    assert get_enabled_web_search(cfg, user_id=_WITHOUT_KEY) is None
    assert _SpyTavily.built == []


def test_web_search_tool_uses_the_user_key() -> None:
    cfg = AgentConfig(tools=AgentTools())
    tool = get_enabled_web_search(cfg, user_id=_WITH_KEY)
    assert isinstance(tool, _SpyTavily)
    assert _SpyTavily.built == [_USER_KEY]


@pytest.mark.asyncio
async def test_no_tavily_request_for_user_without_key() -> None:
    audit = _AuditSpy()
    cfg = AgentConfig(tools=AgentTools(tavily_fire_query_augment=True))
    out = await fire_query_augment_seed(
        query_text="staff engineer",
        query_yield_count=0,
        config=cfg,
        budget=None,
        audit=audit,
        user_id=_WITHOUT_KEY,
    )
    assert out == []
    assert _SpyTavily.built == []
    assert _SpyTavily.searches == []
    assert audit.events[-1]["ref_ids"]["reason"] == "no_key"


@pytest.mark.asyncio
async def test_user_with_key_searches_on_their_key() -> None:
    audit = _AuditSpy()
    cfg = AgentConfig(tools=AgentTools(tavily_fire_query_augment=True))
    await fire_query_augment_seed(
        query_text="staff engineer",
        query_yield_count=0,
        config=cfg,
        budget=None,
        audit=audit,
        user_id=_WITH_KEY,
    )
    assert _SpyTavily.built == [_USER_KEY]
    assert _SpyTavily.searches == ["staff engineer"]
    for value in _ENV_KEYS.values():
        assert value not in _SpyTavily.built


@pytest.mark.asyncio
async def test_metrics_route_says_web_search_is_off_without_user_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.main import app
    from core.agents import tool_metrics

    async def _no_metrics(_name: str) -> dict[str, Any]:
        return {}

    monkeypatch.setattr(tool_metrics, "read_metrics", _no_metrics)
    transport = httpx.ASGITransport(app=app)
    async with _RealAsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/agent/tools/tavily/metrics")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "not_configured"
    assert body["source"] is None
    assert body["detail"] == TAVILY_NO_USER_KEY_MESSAGE
