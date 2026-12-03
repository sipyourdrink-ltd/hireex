"""Unit tests for the A-07 :class:`BootDecompositionProbe`.

HTTP traffic is mocked with ``respx`` against the OpenRouter endpoint;
the DB session is replaced with an ``AsyncMock`` that services cache
lookups and insert/flush without a real Postgres. This keeps the suite
fast and keeps the ticket contract (fallback + merge + caching) fully
exercised end-to-end inside a single process.
"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import tomllib
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import httpx
from pydantic import BaseModel
import pytest
import respx

from core.agents.audit import canonical_form
from core.agents.boot_schemas import (
    BootInputs,
    BootPlan,
    ExpansionRule,
    NegativeFilter,
    SeedCompany,
    SeedQuery,
    SignalChannelSpec,
)
from core.agents.probes.boot_decomposition import (
    _DEFAULT_EXPANSION_RULES,
    _DEFAULT_SIGNAL_CHANNELS,
    BootDecompositionProbe,
    _extract_ladder_keywords,
)
from core.cache import redis_helper
from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import OpenRouterBackend

_REPO = Path(__file__).resolve().parents[2]
_PROMPT_FILE = _REPO / "prompts" / "agent_boot_decomposition.md"
_SEARCH_QUERIES_TOML = _REPO / "config" / "search_queries.example.toml"
_CANDIDATE_PROFILE_TOML = _REPO / "config" / "candidate_profile.example.toml"

_BOOT_URL = "https://openrouter.ai/api/v1/chat/completions"


# --------------------------------------------------------------------------- #
# Fixtures.
# --------------------------------------------------------------------------- #


class _FakeCache:
    """Dict-backed stand-in for ``core.cache.redis_helper.cache``."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get_llm_response(self, key: str) -> str | None:
        return self.store.get(key)

    async def set_llm_response(self, key: str, value: str) -> None:
        self.store[key] = value


# The probe runs on the backend of the user who owns the agent run; that
# user calls models on their own key (no installation-wide key).
_USER_ID = UUID("00000000-0000-4000-8000-0000000000b1")


@pytest.fixture(autouse=True)
def neutralize_user_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the test user their own OpenRouter key in ``user_settings``."""
    monkeypatch.setattr(
        backend_mod,
        "load_user_settings",
        lambda *_a, **_kw: {"openrouter_api_key": "sk-user-test"},
    )


@pytest.fixture(autouse=True)
def fake_cache(monkeypatch: pytest.MonkeyPatch) -> _FakeCache:
    """Neuter the Redis LLM cache; the probe owns its own cache layer."""
    fake = _FakeCache()
    monkeypatch.setattr(redis_helper, "cache", fake)
    return fake


@pytest.fixture
def settings_fx(monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Fresh :class:`Settings` bound to a throwaway OpenRouter key."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("OPENROUTER_MODEL_DEFAULT", "primary")
    monkeypatch.setenv("OPENROUTER_MODEL_FALLBACK", "fallback")
    return Settings()


@pytest.fixture
def boot_inputs() -> BootInputs:
    """Load the shipped TOML configs into a :class:`BootInputs`."""
    with _CANDIDATE_PROFILE_TOML.open("rb") as f:
        profile = tomllib.load(f)
    with _SEARCH_QUERIES_TOML.open("rb") as f:
        queries = tomllib.load(f)
    return BootInputs(profile=profile, search_queries=queries)


def _stub_session(cache_row: Any | None = None) -> MagicMock:
    """Build an ``AsyncSession`` stub that services the probe's two calls.

    Provides ``execute`` (cache lookup) and ``add`` + ``flush`` (probe
    insert). The real code never commits — the caller owns that — so no
    commit stub is needed.
    """
    result = MagicMock()
    result.scalar_one_or_none = MagicMock(return_value=cache_row)
    session = MagicMock()
    session.execute = AsyncMock(return_value=result)
    session.add = MagicMock()
    session.flush = AsyncMock()
    return session


def _llm_body(plan_dict: dict[str, Any]) -> dict[str, Any]:
    """Wrap ``plan_dict`` as the OpenAI-shape response OpenRouter returns."""
    return {"choices": [{"message": {"content": json.dumps(plan_dict)}}]}


def _minimal_llm_plan() -> dict[str, Any]:
    """A syntactically-valid but incomplete LLM output used across tests."""
    return {
        "seed_companies": [
            {"domain": "anthropic.com", "reason": "frontier lab"},
        ],
        "seed_queries": [
            {
                "text": "Forward Deployed Engineer",
                "channel": "web",
                "intent": "primary target",
            },
        ],
        "signal_channels": [
            {"kind": "retired_channel", "poll_freq": "weekly"},
            {"kind": "funding_rss", "poll_freq": "daily"},
        ],
        "expansion_rules": [],
        "negative_filters": [],
    }


# --------------------------------------------------------------------------- #
# Tests.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@respx.mock
async def test_cache_hit_skips_llm(
    settings_fx: Settings,
    boot_inputs: BootInputs,
) -> None:
    """Pre-seeded probe row short-circuits the LLM call entirely."""
    probe = BootDecompositionProbe()
    cached_plan = BootPlan(
        seed_companies=[SeedCompany(domain="cached.example.com")],
        seed_queries=[
            SeedQuery(text="cached-q", channel="web"),
        ],
        signal_channels=list(_DEFAULT_SIGNAL_CHANNELS),
        expansion_rules=list(_DEFAULT_EXPANSION_RULES),
        negative_filters=[
            NegativeFilter(kind="title_blacklist", patterns=["cached"]),
        ],
    )
    cache_row = MagicMock()
    cache_row.output = cached_plan.model_dump(mode="json")

    session = _stub_session(cache_row=cache_row)
    route = respx.post(_BOOT_URL).mock(return_value=httpx.Response(500))

    backend = OpenRouterBackend(
        settings_fx,
        user_id=_USER_ID,
        ordered_chain=("tier-one", "tier-two"),
    )
    try:
        plan = await probe(
            inputs=boot_inputs,
            backend=backend,
            session=session,
        )
    finally:
        await backend.aclose()

    assert plan.seed_companies[0].domain == "cached.example.com"
    assert route.call_count == 0
    # No write back when we short-circuit on cache.
    session.add.assert_not_called()


@pytest.mark.asyncio
@respx.mock
async def test_happy_path(
    settings_fx: Settings,
    boot_inputs: BootInputs,
) -> None:
    """Valid JSON body → parsed :class:`BootPlan`; new probe row written."""
    llm_plan = _minimal_llm_plan()
    route = respx.post(_BOOT_URL).mock(
        return_value=httpx.Response(200, json=_llm_body(llm_plan)),
    )

    probe = BootDecompositionProbe()
    session = _stub_session(cache_row=None)
    backend = OpenRouterBackend(
        settings_fx,
        user_id=_USER_ID,
        ordered_chain=("tier-one",),
    )
    try:
        plan = await probe(
            inputs=boot_inputs,
            backend=backend,
            session=session,
        )
    finally:
        await backend.aclose()

    assert route.call_count == 1
    assert len(plan.seed_companies) == 1
    # Deterministic merge guarantees the ladder entries appear.
    texts = {q.text for q in plan.seed_queries}
    assert "Forward Deployed Engineer" in texts
    ladder = _extract_ladder_keywords(boot_inputs.search_queries)
    assert ladder
    assert set(ladder) <= texts
    # Write-back to agent_probes happened.
    session.add.assert_called_once()
    session.flush.assert_awaited()


@pytest.mark.asyncio
@respx.mock
async def test_deterministic_expansion_rules_merge(
    settings_fx: Settings,
    boot_inputs: BootInputs,
) -> None:
    """LLM emits no expansion_rules → probe injects both §2 defaults."""
    llm_plan = _minimal_llm_plan()
    assert llm_plan["expansion_rules"] == []
    respx.post(_BOOT_URL).mock(
        return_value=httpx.Response(200, json=_llm_body(llm_plan)),
    )

    probe = BootDecompositionProbe()
    session = _stub_session(cache_row=None)
    backend = OpenRouterBackend(
        settings_fx,
        user_id=_USER_ID,
        ordered_chain=("tier-one",),
    )
    try:
        plan = await probe(
            inputs=boot_inputs,
            backend=backend,
            session=session,
        )
    finally:
        await backend.aclose()

    assert len(plan.expansion_rules) == 2
    joined = " ".join(r.trigger.lower() for r in plan.expansion_rules)
    assert "series a" in joined
    assert "two independent signals" in joined


@pytest.mark.asyncio
@respx.mock
async def test_deterministic_signal_channels_merge(
    settings_fx: Settings,
    boot_inputs: BootInputs,
) -> None:
    """Unsupported LLM channels are dropped; missing built-ins backfilled."""
    llm_plan = _minimal_llm_plan()
    assert len(llm_plan["signal_channels"]) == 2
    respx.post(_BOOT_URL).mock(
        return_value=httpx.Response(200, json=_llm_body(llm_plan)),
    )

    probe = BootDecompositionProbe()
    session = _stub_session(cache_row=None)
    backend = OpenRouterBackend(
        settings_fx,
        user_id=_USER_ID,
        ordered_chain=("tier-one",),
    )
    try:
        plan = await probe(
            inputs=boot_inputs,
            backend=backend,
            session=session,
        )
    finally:
        await backend.aclose()

    kinds = [c.kind for c in plan.signal_channels]
    assert sorted(kinds) == ["funding_rss", "hn_who_hiring"]


@pytest.mark.asyncio
@respx.mock
async def test_all_tiers_exhausted_fallback(
    settings_fx: Settings,
    boot_inputs: BootInputs,
) -> None:
    """Every tier returns 500 → deterministic fallback plan + audit row."""
    chain = ("tier-a", "tier-b")
    respx.post(_BOOT_URL).mock(return_value=httpx.Response(500))

    probe = BootDecompositionProbe()
    session = _stub_session(cache_row=None)
    audit = MagicMock()
    audit.write = AsyncMock()

    backend = OpenRouterBackend(settings_fx, ordered_chain=chain, user_id=_USER_ID)
    try:
        plan = await probe(
            inputs=boot_inputs,
            backend=backend,
            session=session,
            audit=audit,
        )
    finally:
        await backend.aclose()

    assert len(plan.seed_queries) > 0
    # Deterministic seeds run through the web-search channel.
    assert {q.channel for q in plan.seed_queries} == {"web"}
    assert len(plan.signal_channels) == len(_DEFAULT_SIGNAL_CHANNELS)
    assert len(plan.expansion_rules) == 2
    assert any(nf.kind == "title_blacklist" for nf in plan.negative_filters)
    # The fallback plan is not cached in agent_probes, so the next boot
    # retries the LLM; only the audit row records it.
    session.add.assert_not_called()
    audit.write.assert_awaited_once()
    call_kwargs = audit.write.await_args.kwargs
    assert call_kwargs["event"] == "boot_decomposition_fallback_deterministic"


@pytest.mark.asyncio
@respx.mock
async def test_fallback_survives_audit_write_runtimeerror(
    settings_fx: Settings,
    boot_inputs: BootInputs,
) -> None:
    """Boot fallback still returns a plan when ``audit.write`` raises.

    Regression for the A-16 FastAPI factory, which constructs
    ``AuditLog(session=None)`` without a ``session_factory`` — a direct
    ``audit.write`` call from the fallback path then raises
    ``RuntimeError``. The fallback must swallow it so the daemon boot
    succeeds with a deterministic plan.
    """
    chain = ("tier-a",)
    respx.post(_BOOT_URL).mock(return_value=httpx.Response(500))

    probe = BootDecompositionProbe()
    session = _stub_session(cache_row=None)
    audit = MagicMock()
    audit.write = AsyncMock(
        side_effect=RuntimeError("no bound session and no session_factory"),
    )

    backend = OpenRouterBackend(settings_fx, ordered_chain=chain, user_id=_USER_ID)
    try:
        plan = await probe(
            inputs=boot_inputs,
            backend=backend,
            session=session,
            audit=audit,
        )
    finally:
        await backend.aclose()

    assert len(plan.seed_queries) > 0
    assert len(plan.signal_channels) == len(_DEFAULT_SIGNAL_CHANNELS)
    session.add.assert_not_called()
    audit.write.assert_awaited_once()


@pytest.mark.asyncio
async def test_round_trip_json() -> None:
    """``model_dump_json`` → ``model_validate_json`` is an identity."""
    plan = BootPlan(
        seed_companies=[SeedCompany(domain="anthropic.com", reason="fl")],
        seed_queries=[SeedQuery(text="x", channel="web")],
        signal_channels=[
            SignalChannelSpec(kind="funding_rss", poll_freq="daily"),
        ],
        expansion_rules=[ExpansionRule(trigger="t", action="a")],
        negative_filters=[
            NegativeFilter(kind="title_blacklist", patterns=["intern"]),
        ],
    )
    raw = plan.model_dump_json()
    rebuilt = BootPlan.model_validate_json(raw)
    assert rebuilt.model_dump() == plan.model_dump()


@pytest.mark.asyncio
@respx.mock
async def test_seed_queries_contain_tier1_tier2(
    settings_fx: Settings,
    boot_inputs: BootInputs,
) -> None:
    """Every ladder keyword from search_queries.toml is present in the plan."""
    llm_plan = _minimal_llm_plan()
    llm_plan["seed_queries"] = []
    respx.post(_BOOT_URL).mock(
        return_value=httpx.Response(200, json=_llm_body(llm_plan)),
    )

    probe = BootDecompositionProbe()
    session = _stub_session(cache_row=None)
    backend = OpenRouterBackend(
        settings_fx,
        user_id=_USER_ID,
        ordered_chain=("tier-one",),
    )
    try:
        plan = await probe(
            inputs=boot_inputs,
            backend=backend,
            session=session,
        )
    finally:
        await backend.aclose()

    texts = {q.text for q in plan.seed_queries}
    ladders = boot_inputs.search_queries.get("ladders", {})
    for tier in (
        "tier1_direct_hit",
        "tier2_proximal",
        "tier3_domain_wedge",
        "tier4_adjacent",
    ):
        for kw in ladders.get(tier, {}).get("keywords", []):
            assert kw in texts, f"missing ladder keyword {kw!r} from {tier}"


@pytest.mark.asyncio
@respx.mock
async def test_invalid_json_all_tiers_fallback(
    settings_fx: Settings,
    boot_inputs: BootInputs,
) -> None:
    """Every tier returns malformed JSON → same fallback path triggers."""

    def _bad(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "{not-json"}}]},
        )

    respx.post(_BOOT_URL).mock(side_effect=_bad)

    probe = BootDecompositionProbe()
    session = _stub_session(cache_row=None)
    audit = MagicMock()
    audit.write = AsyncMock()

    backend = OpenRouterBackend(
        settings_fx,
        user_id=_USER_ID,
        ordered_chain=("tier-a", "tier-b"),
    )
    try:
        plan = await probe(
            inputs=boot_inputs,
            backend=backend,
            session=session,
            audit=audit,
        )
    finally:
        await backend.aclose()

    assert len(plan.signal_channels) == len(_DEFAULT_SIGNAL_CHANNELS)
    assert len(plan.expansion_rules) == 2
    audit.write.assert_awaited_once()


def test_prompt_file_under_budget() -> None:
    """Prompt file stays ≤ 4 KB per ticket + ADR-001 size budget."""
    assert _PROMPT_FILE.exists(), f"missing prompt file: {_PROMPT_FILE}"
    size = len(_PROMPT_FILE.read_bytes())
    assert size <= 4096, f"prompt size {size}B exceeds 4 KB budget"


def test_cache_key_is_stable(boot_inputs: BootInputs) -> None:
    """Same inputs → same SHA-256 regardless of dict-key ordering."""
    probe = BootDecompositionProbe()
    key_a = probe.cache_key(boot_inputs)

    reordered = BootInputs(
        search_queries=boot_inputs.search_queries,
        profile=boot_inputs.profile,
    )
    key_b = probe.cache_key(reordered)
    assert key_a == key_b
    assert (
        key_a
        == sha256(
            canonical_form(boot_inputs.model_dump(mode="json")),
        ).hexdigest()
    )


class _Marker(BaseModel):
    """Tiny type-export smoke check — confirms pydantic is on the path."""

    ok: bool = True


def test_probe_cache_key_type_narrow() -> None:
    """Concrete :class:`BootInputs` is the accepted cache-key input type."""
    probe = BootDecompositionProbe()
    inputs = BootInputs(profile={}, search_queries={})
    key = probe.cache_key(inputs)
    assert len(key) == 64
    assert isinstance(_Marker(), BaseModel)
