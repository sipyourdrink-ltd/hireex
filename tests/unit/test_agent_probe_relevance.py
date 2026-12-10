"""Unit tests for the ``relevance_gate`` probe (A-08, §7.3).

Critical regression: default-on-error MUST be ``"unknown"`` and MUST
NOT be ``"high"``. Blueprint §14.2 lists that as an anti-pattern
("silently pass prefilter errors as relevant") and the test here is
the guard against reintroducing it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
import os
from pathlib import Path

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
from core.agents.probes.relevance_gate import RelevanceGateProbe
from core.agents.probes.schemas import RelevanceGateInput
from core.cache import redis_helper
from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import OpenRouterBackend

_SECRET = b"a08-relevance-unit-test-secret"
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _async_dsn() -> str:
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if explicit:
        if explicit.startswith("postgresql://"):
            return explicit.replace(
                "postgresql://",
                "postgresql+asyncpg://",
                1,
            )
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
        return url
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


class _FakeRedisCache:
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
def fake_cache(monkeypatch: pytest.MonkeyPatch) -> _FakeRedisCache:
    """Replace the Redis LLM-response cache with an inert dict-backed fake."""
    fake = _FakeRedisCache()
    monkeypatch.setattr(redis_helper, "cache", fake)
    return fake


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    return Settings()


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    if not _DB_UP:
        pytest.skip("docker Postgres not reachable")
    eng = create_async_engine(_async_dsn(), pool_pre_ping=True)
    async with eng.begin() as conn:
        await conn.execute(
            text("TRUNCATE TABLE agent_probes RESTART IDENTITY CASCADE"),
        )
        await conn.execute(
            text("TRUNCATE TABLE agent_audit_entries RESTART IDENTITY"),
        )
    try:
        yield eng
    finally:
        async with eng.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE agent_probes RESTART IDENTITY CASCADE",
                ),
            )
            await conn.execute(
                text(
                    "TRUNCATE TABLE agent_audit_entries RESTART IDENTITY",
                ),
            )
        await eng.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s


def _ok_body(payload: dict) -> dict:
    return {"choices": [{"message": {"content": json.dumps(payload)}}]}


def _input(domain: str = "acme.com") -> RelevanceGateInput:
    return RelevanceGateInput(
        company_name="Acme Corp",
        company_domain=domain,
        blurb="AI-native observability platform for LLM agents.",
        target_sectors=["observability", "llmops"],
        core_stack=["Python", "FastAPI", "Postgres"],
    )


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize(
    "verdict",
    ["high", "medium", "low", "unknown"],
)
async def test_happy_path_parses_each_verdict(
    settings: Settings,
    session: AsyncSession,
    verdict: str,
) -> None:
    """Each of the four verdicts parses cleanly from the LLM response."""
    payload = {"verdict": verdict, "reason": "fit"}
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(return_value=httpx.Response(200, json=_ok_body(payload)))

    probe = RelevanceGateProbe()
    # Vary the domain so each parametrised run hits a distinct cache key.
    sample = _input(domain=f"{verdict}.com")
    backend = OpenRouterBackend(settings, ordered_chain=("m1",))
    try:
        out = await probe(
            inputs=sample,
            backend=backend,
            session=session,
        )
    finally:
        await backend.aclose()

    assert out.verdict == verdict
    assert route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_error_defaults_to_unknown_never_high(
    settings: Settings,
    session: AsyncSession,
) -> None:
    """All tiers fail → verdict is ``unknown``; asserts NEVER ``high``."""
    respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(return_value=httpx.Response(500))

    probe = RelevanceGateProbe()
    audit = AuditLog(session, secret=_SECRET)
    backend = OpenRouterBackend(settings, ordered_chain=("m1", "m2"))
    try:
        out = await probe(
            inputs=_input(),
            backend=backend,
            session=session,
            audit=audit,
        )
    finally:
        await backend.aclose()

    assert out.verdict == "unknown"
    # Blueprint §14.2: the default-on-error MUST NOT be "high".
    assert out.verdict != "high"

    await session.commit()
    row = (
        (
            await session.execute(
                text(
                    "SELECT event FROM agent_audit_entries ORDER BY id DESC LIMIT 1",
                ),
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert row["event"] == "probe_all_tiers_exhausted"


def test_prompt_under_budget() -> None:
    """Prompt file is <= 1.5 KB."""
    path = _REPO_ROOT / "prompts" / "agent_relevance_gate.md"
    assert path.exists()
    assert path.stat().st_size <= 1536  # 1.5 KB
