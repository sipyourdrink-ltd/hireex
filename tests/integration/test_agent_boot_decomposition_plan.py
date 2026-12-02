"""Integration test for the A-07 boot-decomposition probe.

Runs the probe end-to-end against the compose Postgres with a respx-
mocked OpenRouter backend. Asserts:

* a ``BootPlan`` is returned with deterministic merges applied,
* a row is persisted in ``agent_probes`` with ``kind='boot_decomposition'``,
* an HMAC-chained audit entry is written through :class:`AuditLog`.

The DB-availability probe mirrors the existing A-04 / A-06 integration
tests so the suite skips cleanly outside the compose environment.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
import os
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.agents.audit_log import AuditLog
from core.agents.boot_schemas import BootInputs, BootPlan
from core.agents.probes.boot_decomposition import (
    _DEFAULT_SIGNAL_CHANNELS,
    BootDecompositionProbe,
)
from core.cache import redis_helper
from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import OpenRouterBackend

_SECRET = b"a07-integration-secret"
_BOOT_URL = "https://openrouter.ai/api/v1/chat/completions"


# --------------------------------------------------------------------------- #
# DB reachability probe — copied from the A-04 / A-06 tests.
# --------------------------------------------------------------------------- #


def _async_dsn() -> str:
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if explicit:
        if explicit.startswith("postgresql://"):
            return explicit.replace("postgresql://", "postgresql+asyncpg://", 1)
        return explicit
    # 2026-04-23 incident: vanilla ``pytest`` inside the api container
    # fell through to the live DSN and TRUNCATE'd production data.
    # Refuse the fall-back unless ``HIREEX_ALLOW_DESTRUCTIVE_TESTS=1``
    # is set (CI sets it against a disposable cluster). Without the
    # opt-in we return an unreachable sentinel so ``_probe_db`` fails
    # and the fixture skips — no more silent data loss.
    if os.environ.get("HIREEX_ALLOW_DESTRUCTIVE_TESTS") != "1":
        return "postgresql+asyncpg://127.0.0.1:1/__refused__"
    url = os.environ.get("HIREEX_DATABASE__URL")
    if url:
        if "+asyncpg" in url:
            return url
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return "postgresql+asyncpg://postgres:postgres@db:5432/postgres"


async def _probe_db() -> bool:
    engine = create_async_engine(_async_dsn())
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        return False
    finally:
        await engine.dispose()
    return True


def _db_available() -> bool:
    try:
        return asyncio.get_event_loop().run_until_complete(_probe_db())
    except RuntimeError:
        return asyncio.run(_probe_db())


_DB_UP = _db_available()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not _DB_UP,
        reason="docker Postgres not reachable",
    ),
]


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


@pytest.fixture(autouse=True)
def _neutralize_user_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_mod, "load_user_settings", lambda: {})


@pytest.fixture(autouse=True)
def _fake_redis_cache(monkeypatch: pytest.MonkeyPatch) -> _FakeCache:
    fake = _FakeCache()
    monkeypatch.setattr(redis_helper, "cache", fake)
    return fake


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """Per-test async engine; cleans up probe + audit tables on teardown."""
    eng = create_async_engine(_async_dsn(), pool_pre_ping=True)
    await _truncate(eng)
    try:
        yield eng
    finally:
        await _truncate(eng)
        await eng.dispose()


async def _truncate(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE TABLE agent_probes RESTART IDENTITY"))
        await conn.execute(
            text("TRUNCATE TABLE agent_audit_entries RESTART IDENTITY"),
        )


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Per-test :class:`AsyncSession`; caller commits on success."""
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s


@pytest.fixture
def settings_fx(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("OPENROUTER_MODEL_DEFAULT", "tier-a")
    monkeypatch.setenv("OPENROUTER_MODEL_FALLBACK", "tier-b")
    return Settings()


# --------------------------------------------------------------------------- #
# Sample inputs.
# --------------------------------------------------------------------------- #


def _sample_inputs() -> BootInputs:
    """Minimal but realistic profile + search_queries shaped like prod."""
    profile: dict[str, Any] = {
        "candidateProfile": {
            "target_roles": [
                "Forward Deployed Engineer",
                "Applied AI Engineer",
            ],
            "identity": "Applied AI Systems Engineer",
        },
        "hard_no": {
            "on_call_24x7": True,
            "ic2_software_engineer_ii": True,
        },
        "filters": {
            "exclude_roles": [
                "Software Engineer II",
                "Helpdesk",
            ],
        },
        "avoid_stack": {
            "go": "primary_language",
            "cpp": "primary_language",
        },
    }
    search_queries: dict[str, Any] = {
        "ladders": {
            "tier1_direct_hit": {
                "sampling": "all",
                "location": "Remote",
                "keywords": [
                    "Forward Deployed Engineer",
                    "Applied AI Engineer",
                ],
            },
            "tier2_proximal": {
                "sampling": "all",
                "location": "Remote",
                "keywords": ["LLM Engineer", "Generative AI Engineer"],
            },
            "tier3_domain_wedge": {
                "sampling": "round_robin",
                "location": "Remote",
                "keywords": ["AI Architect"],
            },
            "tier4_adjacent": {
                "sampling": "round_robin",
                "location": "Remote",
                "keywords": ["Software Engineer"],
            },
        },
    }
    return BootInputs(profile=profile, search_queries=search_queries)


def _llm_plan_body() -> dict[str, Any]:
    """Well-formed §2-shape JSON returned by the mocked OpenRouter tier."""
    plan = {
        "seed_companies": [
            {"domain": "anthropic.com", "reason": "frontier lab"},
            {"domain": "harvey.ai", "reason": "legal-AI wedge"},
        ],
        "seed_queries": [
            {
                "text": "Forward Deployed Engineer",
                "channel": "web",
                "intent": "primary target",
            },
        ],
        "signal_channels": [
            {"kind": "funding_rss", "poll_freq": "daily"},
        ],
        "expansion_rules": [],
        "negative_filters": [],
    }
    return {"choices": [{"message": {"content": json.dumps(plan)}}]}


# --------------------------------------------------------------------------- #
# Tests.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@respx.mock
async def test_end_to_end_writes_probe_and_audit(
    session: AsyncSession,
    settings_fx: Settings,
) -> None:
    """Boot probe writes the plan to ``agent_probes`` + one audit row."""
    inputs = _sample_inputs()
    respx.post(_BOOT_URL).mock(
        return_value=httpx.Response(200, json=_llm_plan_body()),
    )

    probe = BootDecompositionProbe()
    audit = AuditLog(session, secret=_SECRET)
    backend = OpenRouterBackend(settings_fx, ordered_chain=("tier-a",))
    try:
        plan = await probe(
            inputs=inputs,
            backend=backend,
            session=session,
            audit=audit,
        )
    finally:
        await backend.aclose()
    await session.commit()

    # Plan sanity — merges are deterministic.
    assert isinstance(plan, BootPlan)
    assert len(plan.signal_channels) == len(_DEFAULT_SIGNAL_CHANNELS)
    assert len(plan.expansion_rules) == 2
    texts_ = {q.text for q in plan.seed_queries}
    assert "LLM Engineer" in texts_
    assert "Generative AI Engineer" in texts_
    # title_blacklist survived the merge.
    black = next(nf for nf in plan.negative_filters if nf.kind == "title_blacklist")
    assert "Software Engineer II" in black.patterns

    # Probe row lives in the DB.
    row = await session.execute(
        text(
            "SELECT kind, input_hash, output FROM agent_probes "
            "WHERE kind = 'boot_decomposition' "
            "ORDER BY id DESC LIMIT 1",
        ),
    )
    fetched = row.one()
    assert fetched.kind == "boot_decomposition"
    assert fetched.input_hash == probe.cache_key(inputs)
    assert "seed_queries" in fetched.output

    # Happy path must not produce a fallback audit entry; we just assert
    # the chain can still verify — exercises the HMAC plumbing.
    result = await audit.verify_chain()
    assert result.ok is True


@pytest.mark.asyncio
@respx.mock
async def test_fallback_writes_audit_entry(
    session: AsyncSession,
    settings_fx: Settings,
) -> None:
    """Every tier dies → deterministic fallback + single audit row."""
    inputs = _sample_inputs()
    respx.post(_BOOT_URL).mock(return_value=httpx.Response(500))

    probe = BootDecompositionProbe()
    audit = AuditLog(session, secret=_SECRET)
    backend = OpenRouterBackend(
        settings_fx,
        ordered_chain=("tier-a", "tier-b"),
    )
    try:
        plan = await probe(
            inputs=inputs,
            backend=backend,
            session=session,
            audit=audit,
        )
    finally:
        await backend.aclose()
    await session.commit()

    assert isinstance(plan, BootPlan)
    assert len(plan.signal_channels) == len(_DEFAULT_SIGNAL_CHANNELS)
    assert len(plan.expansion_rules) == 2

    # Audit chain has one entry with the fallback event.
    events = await session.execute(
        text(
            "SELECT event FROM agent_audit_entries ORDER BY id ASC",
        ),
    )
    kinds = [r.event for r in events.all()]
    assert "boot_decomposition_fallback_deterministic" in kinds
    # And the chain still verifies.
    result = await audit.verify_chain()
    assert result.ok is True


@pytest.mark.asyncio
@respx.mock
async def test_second_call_hits_cache(
    session: AsyncSession,
    settings_fx: Settings,
) -> None:
    """After the first call persists, the second returns the cached row."""
    inputs = _sample_inputs()
    route = respx.post(_BOOT_URL).mock(
        return_value=httpx.Response(200, json=_llm_plan_body()),
    )

    probe = BootDecompositionProbe()
    backend = OpenRouterBackend(settings_fx, ordered_chain=("tier-a",))
    try:
        await probe(inputs=inputs, backend=backend, session=session)
        await session.commit()

        # Second call with the same inputs must not hit the wire.
        before = route.call_count
        plan2 = await probe(inputs=inputs, backend=backend, session=session)
    finally:
        await backend.aclose()

    assert route.call_count == before
    assert isinstance(plan2, BootPlan)
    assert len(plan2.signal_channels) == len(_DEFAULT_SIGNAL_CHANNELS)
