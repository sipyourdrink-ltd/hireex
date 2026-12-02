"""Tavily T-1/T-2: user key only; queries carry company/job terms only.

The user's settings, CV/profile and notes are seeded with unique canary
strings. Every Tavily call site runs against a mocked Tavily endpoint and
no request body may contain a canary.
"""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import httpx
import pytest
import respx

from core.agents.adapters import tavily as tavily_adapter
from core.agents.adapters.web_search import get_enabled_web_search
from core.agents.config import AgentConfig, AgentTools
from core.agents.tavily_augment import (
    boot_decomposition_fresh_news,
    fire_query_augment_seed,
)

pytestmark = pytest.mark.asyncio

USER = "00000000-0000-0000-0000-0000000000cc"
CANARIES = (
    "CANARY-CV-5d1e9b",
    "CANARY-PROFILE-a27f04",
    "CANARY-NOTES-c3b8e2",
)


@pytest.fixture(autouse=True)
def _seeded_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """User row with an own Tavily key and canary text everywhere else."""
    from core import profile, settings_store

    row = {
        "tavily_api_key": "tvly-user-own",
        "archetype": CANARIES[1],
        "notes": CANARIES[2],
        "resume_text": CANARIES[0],
    }
    monkeypatch.setattr(
        settings_store,
        "load_user_settings",
        lambda user_id=None: dict(row) if user_id else {},
    )
    # Any profile read returns canary text (must never be consulted).
    monkeypatch.setattr(
        profile, "load_profile", lambda *a, **k: {"summary": CANARIES[0]}
    )
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-env-must-not-be-used")
    # The per-domain token bucket is shared across tests; keep it open here.
    from core.agents.adapters import tavily as tavily_mod

    async def _allow(*_a: object, **_k: object) -> bool:
        return True

    monkeypatch.setattr(tavily_mod.TokenBucket, "acquire", _allow)


def _bodies(router: respx.MockRouter) -> list[str]:
    return [call.request.content.decode("utf-8") for call in router.calls]


async def test_tavily_queries_never_carry_profile_text() -> None:
    cfg = AgentConfig(
        tools=AgentTools(tavily_boot_decomp=True, tavily_fire_query_augment=True)
    )
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        router.post(tavily_adapter.TavilyWebSearch._ENDPOINT).mock(
            return_value=httpx.Response(200, json={"results": []})
        )
        await boot_decomposition_fresh_news(
            company_domain="acme.example.com",
            config=cfg,
            budget=None,
            user_id=USER,
        )
        await fire_query_augment_seed(
            query_text="senior python engineer",
            query_yield_count=0,
            config=cfg,
            budget=None,
            user_id=USER,
        )
        tool = get_enabled_web_search(cfg, user_id=USER)
        assert tool is not None
        await tool.search("acme.example.com careers", max_results=3)
        bodies = _bodies(router)
        auth = {call.request.headers.get("authorization") for call in router.calls}

    assert len(bodies) == 3
    for body in bodies:
        for canary in CANARIES:
            assert canary not in body
    queries = [json.loads(b)["query"] for b in bodies]
    assert queries[0].startswith("acme.example.com")
    assert queries[1] == "senior python engineer"
    # Only the user's own key; the env key is never sent.
    assert auth == {"Bearer tvly-user-own"}


async def test_without_a_user_key_no_tavily_request_is_made(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core import settings_store

    monkeypatch.setattr(settings_store, "load_user_settings", lambda user_id=None: {})
    cfg = AgentConfig(
        tools=AgentTools(tavily_boot_decomp=True, tavily_fire_query_augment=True)
    )
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        route = router.route(
            host=urlsplit(tavily_adapter.TavilyWebSearch._BASE).hostname
        ).mock(return_value=httpx.Response(200, json={"results": []}))
        out = await boot_decomposition_fresh_news(
            company_domain="acme.example.com", config=cfg, budget=None, user_id=USER
        )
        assert out == []
        assert get_enabled_web_search(cfg, user_id=USER) is None
        assert route.call_count == 0
