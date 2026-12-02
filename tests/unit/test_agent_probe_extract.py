"""Unit tests for the ``extract_custom_html`` probe (A-08, §7.1).

All HTTP traffic is mocked via ``respx``. The Redis cache is neutralised
with a dict-backed fake via ``monkeypatch`` so the probe's own
``agent_probes`` cache — not the LLM response cache — is what the tests
exercise. Postgres comes from the compose stack; tests skip if it is
unreachable, matching the :mod:`test_agent_audit` pattern.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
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
from core.agents.models import AgentProbe, ProbeKind
from core.agents.probes.extract_custom_html import ExtractCustomHtmlProbe
from core.agents.probes.schemas import ExtractHtmlInput, ExtractHtmlOutput
from core.cache import redis_helper
from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import OpenRouterBackend

_SECRET = b"a08-extract-unit-test-secret"
_REPO_ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------- #
# DB reachability probe (same pattern as test_agent_audit.py).
# --------------------------------------------------------------------------- #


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


# --------------------------------------------------------------------------- #
# Shared fixtures / helpers.
# --------------------------------------------------------------------------- #


class _FakeRedisCache:
    """Dict-backed stand-in for ``core.cache.redis_helper.cache``.

    Matches the two methods ``OpenRouterBackend._call`` touches, so the
    LLM-level response cache is inert during these tests and the only
    cache path we actually exercise is the ``agent_probes`` one.
    """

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
    """Per-test async engine; truncates agent_probes + audit before/after."""
    if not _DB_UP:
        pytest.skip("docker Postgres not reachable")
    eng = create_async_engine(_async_dsn(), pool_pre_ping=True)
    async with eng.begin() as conn:
        await conn.execute(
            text("TRUNCATE TABLE agent_probes RESTART IDENTITY CASCADE"),
        )
        await conn.execute(
            text(
                "TRUNCATE TABLE agent_audit_entries RESTART IDENTITY",
            ),
        )
    try:
        yield eng
    finally:
        async with eng.begin() as conn:
            await conn.execute(
                text("TRUNCATE TABLE agent_probes RESTART IDENTITY CASCADE"),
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


_SAMPLE_INPUT = ExtractHtmlInput(
    html=(
        "<html><body><h1>Careers</h1>"
        "<a href='/apply/senior-engineer'>Senior Engineer</a>"
        "</body></html>"
    ),
    company_name="Acme Corp",
    company_domain="acme.com",
    careers_url="https://acme.com/careers",
)


# --------------------------------------------------------------------------- #
# Tests.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@respx.mock
async def test_happy_path(
    settings: Settings,
    session: AsyncSession,
) -> None:
    """Respx returns a valid JSON list; probe parses and writes a row."""
    payload = {
        "postings": [
            {
                "role_title": "Senior Engineer",
                "location": "Remote",
                "work_type": "remote",
                "description": "Build core services.",
                "apply_url": "https://acme.com/apply/senior-engineer",
            },
        ],
    }
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(return_value=httpx.Response(200, json=_ok_body(payload)))

    probe = ExtractCustomHtmlProbe()
    backend = OpenRouterBackend(settings, ordered_chain=("m1",))
    try:
        out = await probe(
            inputs=_SAMPLE_INPUT,
            backend=backend,
            session=session,
        )
    finally:
        await backend.aclose()

    assert len(out.postings) == 1
    assert out.postings[0].role_title == "Senior Engineer"
    assert route.call_count == 1

    await session.commit()

    row = (
        (
            await session.execute(
                text(
                    "SELECT kind, input_hash, output FROM agent_probes "
                    "WHERE kind = :k ORDER BY id DESC LIMIT 1",
                ),
                {"k": ProbeKind.EXTRACT_CUSTOM_HTML.value},
            )
        )
        .mappings()
        .first()
    )
    assert row is not None
    assert row["kind"] == ProbeKind.EXTRACT_CUSTOM_HTML.value
    assert row["input_hash"] == probe.cache_key(_SAMPLE_INPUT)
    assert row["output"]["postings"][0]["role_title"] == "Senior Engineer"


@pytest.mark.asyncio
@respx.mock
async def test_cache_hit_zero_llm(
    settings: Settings,
    session: AsyncSession,
) -> None:
    """Pre-seed a cache row; zero HTTP calls and returned value matches."""
    probe = ExtractCustomHtmlProbe()
    key = probe.cache_key(_SAMPLE_INPUT)
    cached_output = ExtractHtmlOutput(
        postings=[
            {  # type: ignore[list-item]
                "role_title": "Cached Role",
                "location": None,
                "work_type": "unknown",
                "description": None,
                "apply_url": "https://acme.com/careers",
            },
        ],
    )
    session.add(
        AgentProbe(
            kind=ProbeKind.EXTRACT_CUSTOM_HTML,
            input_hash=key,
            output=cached_output.model_dump(mode="json"),
            token_cost=0,
            duration_ms=0,
            ts=datetime.now(UTC),
        ),
    )
    await session.commit()

    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(return_value=httpx.Response(500))

    backend = OpenRouterBackend(settings, ordered_chain=("m1",))
    try:
        out = await probe(
            inputs=_SAMPLE_INPUT,
            backend=backend,
            session=session,
        )
    finally:
        await backend.aclose()

    assert len(out.postings) == 1
    assert out.postings[0].role_title == "Cached Role"
    assert route.call_count == 0


@pytest.mark.asyncio
@respx.mock
async def test_all_tiers_exhausted_returns_empty(
    settings: Settings,
    session: AsyncSession,
) -> None:
    """All tiers 500 → empty ExtractHtmlOutput + audit row appended."""
    respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(return_value=httpx.Response(500))

    probe = ExtractCustomHtmlProbe()
    audit = AuditLog(session, secret=_SECRET)
    backend = OpenRouterBackend(settings, ordered_chain=("m1", "m2"))
    try:
        out = await probe(
            inputs=_SAMPLE_INPUT,
            backend=backend,
            session=session,
            audit=audit,
        )
    finally:
        await backend.aclose()

    assert out.postings == []
    await session.commit()

    audit_row = (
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
    assert audit_row is not None
    assert audit_row["event"] == "probe_all_tiers_exhausted"

    probe_rows = (
        (
            await session.execute(
                text("SELECT COUNT(*) AS c FROM agent_probes"),
            )
        )
        .mappings()
        .first()
    )
    assert probe_rows is not None
    # Default-on-error must NOT poison the cache with an empty list.
    assert probe_rows["c"] == 0


def test_prompt_under_budget() -> None:
    """Prompt file is <= 3 KB."""
    path = _REPO_ROOT / "prompts" / "agent_extract_custom_html.md"
    assert path.exists()
    assert path.stat().st_size <= 3 * 1024


def test_input_hash_stable() -> None:
    """Same logical input produces identical cache keys across calls."""
    probe = ExtractCustomHtmlProbe()
    k1 = probe.cache_key(_SAMPLE_INPUT)
    k2 = probe.cache_key(_SAMPLE_INPUT.model_copy())
    assert k1 == k2
    assert len(k1) == 64
    # Changing the company_domain flips the hash.
    other = _SAMPLE_INPUT.model_copy(update={"company_domain": "other.com"})
    assert probe.cache_key(other) != k1
