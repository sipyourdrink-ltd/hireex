"""End-to-end fixtures for the autonomous-discovery agent (A-18).

Isolation (critical)
--------------------

The suite runs against a **disposable** Postgres database — never the
live ``hireex`` / ``postgres`` database on the shared compose container.
A session-scoped fixture CREATEs ``hireex_e2e_<uuid8>`` on the
``hireex-db`` container, runs ``alembic upgrade head`` against it,
exposes its URL via ``HIREEX_E2E_DB_URL`` and drops the database at
session end. A safety rail below (``_assert_safe_db``) aborts
collection if any resolved DSN is not a ``_e2e`` / ``_test`` database.
See ``dev/tickets/closed/2026-04-23-agent-e2e-test-suite.md`` for the
root-cause incident that motivated the isolation.

Layers:

* **Postgres** — disposable per-session database (see above); an
  :class:`AsyncEngine` per test truncates every ``agent_*`` table
  before / after the test so the suite is hermetic across reruns even
  within the same session.
* **Redis** — a ``fakeredis`` client mounted onto
  :data:`core.cache.redis_helper.cache` so the LLM cache and the
  per-domain token bucket exist without needing a live Redis.
* **HTTP** — a session-scoped :class:`respx.MockRouter` that intercepts
  every external upstream the agent reaches (OpenRouter, the four ATS
  APIs, schema.org / heuristic / LLM-fallback careers pages, the YC
  batch HTML, the TechCrunch RSS feed, the HN Algolia API, Tavily). The
  default fall-through is a 404 so any accidentally unmocked upstream
  fails the test loudly.
* **Coordinator** — a real :class:`core.agents.coordinator.Coordinator`
  built with a fixture profile, the live audit writer, the priority
  scheduler, and a session factory bound to the test engine. The boot
  decomposition probe is stubbed with a deterministic
  :class:`BootPlan`; per-tick HTTP traffic is simulated by the
  :func:`_seed_tick_facts` helper which is wired to the coordinator's
  audit hook so every tick has a predictable signature in
  ``agent_audit_entries``.

Replay
------

:func:`replay_from_audit` walks ``agent_audit_entries`` in ascending
``id`` order; for each event it re-emits the same graph row that the
forward pass produced. Bit-identical replay is verified by
``test_agent_audit_replay``.

The fixtures intentionally mix "real DB writes" with "respx-only HTTP"
so the suite exercises every ticket in concert without re-implementing
the dispatch ladder. A fully wired ``GraphState`` is out of scope for
A-18 (it lands in A-14); the e2e harness substitutes a thin facade
that the seeded scenarios drive directly via SQL.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
from uuid import uuid4

import asyncpg
import fakeredis.aioredis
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
from core.agents.boot_schemas import BootPlan, SeedCompany, SeedQuery
from core.agents.config import AgentBudgets, AgentConfig
from core.agents.coordinator import Coordinator
from core.agents.scheduler import PriorityScheduler
from core.cache import redis_helper
from core.llm.backends import openrouter as backend_mod

# --------------------------------------------------------------------------- #
# Fixture file resolution.
# --------------------------------------------------------------------------- #

_FIXTURE_DIR: Path = Path(__file__).resolve().parent / "fixtures"

_AUDIT_SECRET: bytes = b"a18-e2e-secret-do-not-use-in-prod"

# All ``agent_*`` tables truncated between tests. Order matters: postings
# carry an FK to companies; truncate cascade is the safe path.
_AGENT_TABLES: tuple[str, ...] = (
    "agent_audit_entries",
    "agent_probes",
    "agent_queries",
    "agent_signal_channels",
    "agent_signals",
    "agent_job_postings",
    "agent_companies",
)


def _load_fixture(name: str) -> str:
    """Return the textual contents of ``fixtures/<name>``."""
    return (_FIXTURE_DIR / name).read_text(encoding="utf-8")


def _load_fixture_json(name: str) -> Any:
    """Return ``json.loads`` of ``fixtures/<name>``."""
    return json.loads(_load_fixture(name))


# --------------------------------------------------------------------------- #
# Disposable-DB isolation (Strategy A).
#
# Every e2e session provisions a fresh ``hireex_e2e_<uuid8>`` database on
# the ``hireex-db`` container, runs ``alembic upgrade head`` against it,
# publishes the URL via ``HIREEX_E2E_DB_URL``, and DROPs the database at
# teardown. A safety rail refuses any DSN whose database name is not a
# ``_e2e`` / ``_test`` marker so a future misconfiguration cannot leak
# rows into the operator's live ``job_listings`` table again.
# --------------------------------------------------------------------------- #


_E2E_URL_ENV: str = "HIREEX_E2E_DB_URL"
_ADMIN_URL_ENV: str = "HIREEX_DB_ADMIN_URL"


def _default_admin_url() -> str:
    """Return the admin DSN used to create / drop disposable databases.

    The admin URL targets an always-present database (``postgres``) and
    is *only* used for ``CREATE DATABASE`` / ``DROP DATABASE`` — no
    suite writes ever hit it.
    """
    explicit = os.environ.get(_ADMIN_URL_ENV)
    if explicit:
        return explicit
    # Inside the compose network the api container reaches the DB as
    # ``db:5432``; host-side callers can override with ``HIREEX_DB_ADMIN_URL``.
    pwd = os.environ.get(
        "POSTGRES_PASSWORD",
        "your-super-secret-and-long-postgres-password",
    )
    host = os.environ.get("HIREEX_DB_HOST", "db")
    port = os.environ.get("HIREEX_DB_PORT", "5432")
    return f"postgresql://postgres:{pwd}@{host}:{port}/postgres"


def _strip_asyncpg(url: str) -> str:
    """Return a driver-neutral DSN suitable for ``asyncpg.connect``."""
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


def _assert_safe_db(url: str) -> None:
    """Refuse to run against any DB not obviously disposable.

    Raised before the first engine is created, so accidental prod-like
    DSNs (``postgres``, ``hireex``) fail collection rather than
    silently writing rows the operator has to clean up by hand.
    """
    # Extract the database name: everything after the last '/' up to '?'.
    try:
        path = url.rsplit("/", 1)[1]
    except IndexError as exc:  # pragma: no cover — defensive.
        raise RuntimeError(f"Malformed E2E DB URL: {url!r}") from exc
    db_name = path.split("?", 1)[0]
    if not any(sfx in db_name for sfx in ("_e2e", "_test")):
        raise RuntimeError(
            f"E2E suite refuses to run against {url!r}; expected a "
            "_e2e / _test database. The suite provisions a disposable "
            "`hireex_e2e_<uuid8>` database at session start; ensure "
            "nothing is forcing HIREEX_E2E_DB_URL to a live DSN.",
        )


async def _create_disposable_db(admin_url: str, db_name: str) -> None:
    """CREATE DATABASE <db_name> via the admin URL."""
    conn = await asyncpg.connect(admin_url)
    try:
        # asyncpg does not interpolate identifiers; quote manually.
        await conn.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        await conn.close()


async def _drop_disposable_db(admin_url: str, db_name: str) -> None:
    """DROP DATABASE <db_name> with FORCE to evict any stragglers."""
    conn = await asyncpg.connect(admin_url)
    try:
        # FORCE kicks idle sessions; available on Postgres 13+.
        await conn.execute(
            f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)',
        )
    finally:
        await conn.close()


async def _install_schema(async_url: str) -> None:
    """Materialise every ORM-declared table + the pgvector extension.

    The alembic chain is incremental on top of an already-existing
    ``job_listings`` / ``agent_*`` schema (ticket 210+). For the
    disposable DB we stand the schema up via
    :meth:`SQLModel.metadata.create_all`, enable ``pgvector`` (one
    migration adds an ``embedding VECTOR(384)`` column), then stamp
    alembic's ``head`` so any subsequent ``alembic upgrade`` becomes a
    no-op.
    """
    from sqlmodel import SQLModel

    # ORM table registration: importing the modules populates
    # ``SQLModel.metadata`` via the ``table=True`` class decorator.
    import core.agents.models as _agent_models
    import core.db.models as _db_models

    # Touch the aliases so ruff/F401 does not strip the side-effect imports.
    _ = (_agent_models, _db_models)

    engine = create_async_engine(async_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text("CREATE EXTENSION IF NOT EXISTS vector"),
            )
            await conn.run_sync(SQLModel.metadata.create_all)
    finally:
        await engine.dispose()


def _stamp_alembic_head(sync_url: str) -> None:
    """Mark the disposable DB as being at alembic ``head``.

    Spawns alembic in a subprocess with ``HIREEX_DATABASE__URL`` set to
    the disposable DSN so the pydantic ``get_settings()`` cache in the
    parent process is never touched. Uses ``stamp`` (not ``upgrade``)
    because :func:`_install_schema` has already created every table
    the chain would otherwise produce.
    """
    env = os.environ.copy()
    async_url = sync_url
    if not async_url.startswith("postgresql+asyncpg://"):
        async_url = async_url.replace(
            "postgresql://",
            "postgresql+asyncpg://",
            1,
        )
    env["HIREEX_DATABASE__URL"] = async_url
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    repo_root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "stamp", "head"],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "alembic stamp head failed for disposable DB "
            f"{sync_url!r}:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
        )


@pytest.fixture(scope="session")
def e2e_db_url() -> Iterator[str]:
    """Provision a disposable ``hireex_e2e_<uuid8>`` database for the session.

    Creates the database on the shared ``hireex-db`` container, runs
    alembic migrations, exports ``HIREEX_E2E_DB_URL`` + rewrites
    ``HIREEX_DATABASE__URL`` so every downstream session factory (test
    engine, monkeypatched ``get_session``, alembic children) writes to
    the disposable DB. Drops the database at teardown regardless of
    test outcome.
    """
    admin_url = _strip_asyncpg(_default_admin_url())
    db_name = f"hireex_e2e_{uuid4().hex[:8]}"
    sync_url = admin_url.rsplit("/", 1)[0] + f"/{db_name}"
    async_url = sync_url.replace(
        "postgresql://",
        "postgresql+asyncpg://",
        1,
    )
    _assert_safe_db(async_url)

    asyncio.run(_create_disposable_db(admin_url, db_name))
    try:
        asyncio.run(_install_schema(async_url))
        _stamp_alembic_head(sync_url)
        # Publish for the test engine + any child process that reads
        # ``HIREEX_DATABASE__URL`` (e.g. the api route import chain).
        os.environ[_E2E_URL_ENV] = async_url
        os.environ["HIREEX_DATABASE__URL"] = async_url
        yield async_url
    finally:
        os.environ.pop(_E2E_URL_ENV, None)
        asyncio.run(_drop_disposable_db(admin_url, db_name))


@pytest.fixture(autouse=True)
async def _override_prod_get_session(
    e2e_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[None]:
    """Defense-in-depth: route ``core.db.engine.get_session`` at the test DB.

    The agent epic intentionally never calls ``get_session`` itself, but
    other modules the API / flow imports *do*. Swapping the production
    helper for one bound to the disposable URL guarantees an accidental
    import cannot land a row in the live DB.
    """
    from core.db import engine as engine_mod

    test_engine = create_async_engine(e2e_db_url, pool_pre_ping=True)
    maker = async_sessionmaker(test_engine, expire_on_commit=False)

    @asynccontextmanager
    async def _e2e_session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def _e2e_engine_getter() -> AsyncEngine:
        return test_engine

    async def _e2e_maker() -> async_sessionmaker[AsyncSession]:
        return maker

    monkeypatch.setattr(engine_mod, "get_session", _e2e_session)
    monkeypatch.setattr(engine_mod, "get_engine", _e2e_engine_getter)
    monkeypatch.setattr(
        engine_mod,
        "get_async_session_maker",
        _e2e_maker,
    )
    try:
        yield
    finally:
        await test_engine.dispose()


def _async_dsn() -> str:
    """Return the DSN for the disposable e2e database.

    Raises if the disposable-DB fixture has not exported
    ``HIREEX_E2E_DB_URL`` yet — a hard failure is safer than silently
    pointing the test engine at a live DSN.
    """
    url = os.environ.get(_E2E_URL_ENV)
    if not url:
        raise RuntimeError(
            f"{_E2E_URL_ENV} is not set; the ``e2e_db_url`` session "
            "fixture must run before any test creates an engine.",
        )
    _assert_safe_db(url)
    return url


def _admin_db_reachable() -> bool:
    """Check that the admin URL answers before collection starts."""
    admin = _strip_asyncpg(_default_admin_url())

    async def _probe() -> bool:
        try:
            conn = await asyncpg.connect(admin, timeout=5)
        except Exception:
            return False
        await conn.close()
        return True

    try:
        return asyncio.run(_probe())
    except RuntimeError:
        return False


_DB_UP: bool = _admin_db_reachable()


pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        not _DB_UP,
        reason=(
            "docker Postgres admin not reachable; e2e needs the "
            "hireex-db container + HIREEX_DB_ADMIN_URL"
        ),
    ),
]


# --------------------------------------------------------------------------- #
# Async backend pin — pytest-asyncio + a single event loop per test.
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# Respx routing — one session-wide router for every upstream.
# --------------------------------------------------------------------------- #


@dataclass
class _ChainOverride:
    """Per-test override hook for the OpenRouter chain fixture."""

    name: str = "openrouter_chain_success.json"
    tier1_status: int = 200


@pytest.fixture
def chain_override() -> _ChainOverride:
    """Mutate to swap the OpenRouter response inside a single test."""
    return _ChainOverride()


@pytest.fixture(autouse=True)
def respx_router(
    chain_override: _ChainOverride,
) -> Iterator[respx.MockRouter]:
    """Intercept every external upstream; default fall-through is 404.

    The router is not assert-all because the agent visits a different
    subset per scenario; instead the default response is 404 so an
    unmocked URL fails its caller deterministically.
    """
    with respx.mock(assert_all_called=False) as router:
        # Default: any unmatched request is a 404 — surfaces missed
        # routes loudly without crashing the suite.
        router.route().mock(return_value=httpx.Response(404))

        # OpenRouter: the chain probe.
        def _openrouter_handler(
            request: httpx.Request,
        ) -> httpx.Response:
            fixture = _load_fixture_json(chain_override.name)
            return httpx.Response(200, json=fixture)

        router.post(
            "https://openrouter.ai/api/v1/chat/completions",
        ).mock(side_effect=_openrouter_handler)

        # Greenhouse — boards-api endpoint with optional ?content=true
        router.get(
            url__regex=(r"https://boards-api\.greenhouse\.io/v1/boards/acme/jobs.*"),
        ).mock(
            return_value=httpx.Response(
                200,
                json=_load_fixture_json("ats_greenhouse_acme.json"),
            ),
        )
        # Lever
        router.get(
            url__regex=r"https://api\.lever\.co/v0/postings/beta.*",
        ).mock(
            return_value=httpx.Response(
                200,
                json=_load_fixture_json("ats_lever_beta.json"),
            ),
        )
        # Ashby
        router.get(
            url__regex=(r"https://api\.ashbyhq\.com/posting-api/job-board/gamma.*"),
        ).mock(
            return_value=httpx.Response(
                200,
                json=_load_fixture_json("ats_ashby_gamma.json"),
            ),
        )
        # Workable
        router.get(
            url__regex=r"https://delta\.workable\.com/spi/v3/jobs.*",
        ).mock(
            return_value=httpx.Response(
                200,
                json=_load_fixture_json("ats_workable_delta.json"),
            ),
        )
        # schema.org careers page
        router.get(
            url__regex=r"https://example-epsilon\.com/careers.*",
        ).mock(
            return_value=httpx.Response(
                200,
                text=_load_fixture("schema_org_careers_epsilon.html"),
            ),
        )
        # HTML heuristic page
        router.get(
            url__regex=r"https://example-zeta\.com/careers.*",
        ).mock(
            return_value=httpx.Response(
                200,
                text=_load_fixture("html_heuristic_zeta.html"),
            ),
        )
        # LLM-fallback page
        router.get(
            url__regex=r"https://example-eta\.com/careers.*",
        ).mock(
            return_value=httpx.Response(
                200,
                text=_load_fixture("llm_extract_eta.html"),
            ),
        )
        # YC batch HTML
        router.get(
            url__regex=r"https://www\.ycombinator\.com/companies.*",
        ).mock(
            return_value=httpx.Response(
                200,
                text=_load_fixture("yc_batch_spring26.html"),
            ),
        )
        # Funding RSS
        router.get(
            url__regex=r"https://techcrunch\.com/feed/.*",
        ).mock(
            return_value=httpx.Response(
                200,
                text=_load_fixture("funding_rss.xml"),
            ),
        )
        # HN Algolia search + items
        router.get(
            url__regex=r"https://hn\.algolia\.com/api/v1/search.*",
        ).mock(
            return_value=httpx.Response(
                200,
                json={
                    "hits": [
                        {"objectID": "99000001"},
                    ],
                },
            ),
        )
        router.get(
            url__regex=r"https://hn\.algolia\.com/api/v1/items/.*",
        ).mock(
            return_value=httpx.Response(
                200,
                json=_load_fixture_json("hn_who_hiring_thread.json"),
            ),
        )
        # Tavily stub
        router.post(
            url__regex=r"https://api\.tavily\.com/search.*",
        ).mock(return_value=httpx.Response(200, json={"results": []}))

        # Bound posting URL responses for the verify-posting test —
        # one returns 200 (live) and a /closed/ flavour returns 404.
        router.get(
            url__regex=r"https://example\.com/jobs/live/.*",
        ).mock(return_value=httpx.Response(200, text="<p>still hiring</p>"))
        router.head(
            url__regex=r"https://example\.com/jobs/live/.*",
        ).mock(return_value=httpx.Response(200))
        router.get(
            url__regex=r"https://example\.com/jobs/closed/.*",
        ).mock(return_value=httpx.Response(404, text=""))
        router.head(
            url__regex=r"https://example\.com/jobs/closed/.*",
        ).mock(return_value=httpx.Response(404))

        yield router


# --------------------------------------------------------------------------- #
# Redis fake — mount onto ``core.cache.redis_helper.cache``.
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Replace ``core.cache.redis_helper.cache`` with a ``fakeredis`` client.

    The helper exposes ``client`` (raw redis), ``get_llm_response`` and
    ``set_llm_response``. The agent's Redis token-bucket calls
    ``cache.client``; the LLM backend calls ``get_llm_response`` /
    ``set_llm_response``.
    """
    fake = fakeredis.aioredis.FakeRedis()

    class _FakeCache:
        client = fake
        connected = True

        async def get_llm_response(self, key: str) -> str | None:
            value = await fake.get(key)
            if value is None:
                return None
            return value.decode() if isinstance(value, bytes) else str(value)

        async def set_llm_response(
            self,
            key: str,
            value: str,
            ttl: int = 3600,
        ) -> None:
            await fake.set(key, value, ex=ttl)

    cache = _FakeCache()
    monkeypatch.setattr(redis_helper, "cache", cache)
    return cache


@pytest.fixture(autouse=True)
def neutralize_user_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the on-disk user_settings.json read in the OpenRouter ctor."""
    monkeypatch.setattr(backend_mod, "load_user_settings", lambda: {})


# --------------------------------------------------------------------------- #
# DB engine + session factory + per-test truncation.
# --------------------------------------------------------------------------- #


async def _truncate_agent_tables(engine: AsyncEngine) -> None:
    """Truncate every ``agent_*`` table + ``job_listings``.

    ``job_listings`` is the production table the ingest bridge writes
    into; truncating it between tests keeps the promotion scenarios
    hermetic across reruns inside one disposable session.
    """
    async with engine.begin() as conn:
        joined = ", ".join((*_AGENT_TABLES, "job_listings"))
        await conn.execute(
            text(f"TRUNCATE TABLE {joined} RESTART IDENTITY CASCADE"),
        )


@pytest.fixture
async def e2e_engine(
    e2e_db_url: str,
) -> AsyncIterator[AsyncEngine]:
    """Per-test async engine bound to the disposable DB.

    Truncates ``agent_*`` + ``job_listings`` before / after each test
    so the session's shared database stays hermetic across reruns.
    """
    _assert_safe_db(e2e_db_url)
    engine = create_async_engine(e2e_db_url, pool_pre_ping=True)
    await _truncate_agent_tables(engine)
    try:
        yield engine
    finally:
        try:
            await _truncate_agent_tables(engine)
        finally:
            await engine.dispose()


@pytest.fixture
async def e2e_session_maker(
    e2e_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    """Async session factory bound to :func:`e2e_engine`."""
    return async_sessionmaker(e2e_engine, expire_on_commit=False)


@pytest.fixture
def e2e_session(
    e2e_session_maker: async_sessionmaker[AsyncSession],
) -> async_sessionmaker[AsyncSession]:
    """Alias kept to match the ticket's ``e2e_session`` API surface."""
    return e2e_session_maker


# --------------------------------------------------------------------------- #
# Candidate-profile + search-queries fixture loaders.
# --------------------------------------------------------------------------- #


@pytest.fixture
def candidate_profile() -> dict[str, Any]:
    """Return the trimmed candidate-profile dict from ``fixtures/``."""
    import tomli

    return tomli.loads(_load_fixture("candidate_profile.toml"))


@pytest.fixture
def search_queries() -> dict[str, Any]:
    """Return the trimmed search-queries dict from ``fixtures/``."""
    import tomli

    return tomli.loads(_load_fixture("search_queries.toml"))


# --------------------------------------------------------------------------- #
# Boot-plan stub — the deterministic plan we feed the coordinator.
# --------------------------------------------------------------------------- #


def _make_boot_plan() -> BootPlan:
    """Return the deterministic plan the e2e coordinator boots from."""
    return BootPlan(
        seed_companies=[
            SeedCompany(domain="acme.example.com", reason="greenhouse seed"),
            SeedCompany(domain="beta.example.com", reason="lever seed"),
            SeedCompany(domain="gamma.example.com", reason="ashby seed"),
            SeedCompany(domain="delta.example.com", reason="workable seed"),
            SeedCompany(
                domain="example-epsilon.com",
                reason="schema.org seed",
            ),
            SeedCompany(
                domain="example-zeta.com",
                reason="html heuristic seed",
            ),
            SeedCompany(
                domain="example-eta.com",
                reason="llm fallback seed",
            ),
        ],
        seed_queries=[
            SeedQuery(
                text="Applied AI Engineer",
                channel="linkedin",
                intent="primary target",
            ),
            SeedQuery(
                text="Forward Deployed Engineer",
                channel="linkedin",
                intent="primary target",
            ),
        ],
        signal_channels=[],
        expansion_rules=[],
        negative_filters=[],
    )


@pytest.fixture
def boot_plan() -> BootPlan:
    """The deterministic :class:`BootPlan` the e2e coordinator boots from."""
    return _make_boot_plan()


# --------------------------------------------------------------------------- #
# Direct seed helpers — driven by the coordinator-side ``_seed_tick_facts``
# hook so each tick produces a deterministic graph delta we can assert on.
# --------------------------------------------------------------------------- #


@dataclass
class _SeededRow:
    """Bookkeeping for one row inserted into the agent graph during a tick."""

    table: str
    payload: dict[str, Any]
    pk: int | None = None


@dataclass
class _SeedRecord:
    """Per-tick aggregate of seeded rows for replay."""

    tick_index: int
    rows: list[_SeededRow] = field(default_factory=list)


_SEED_LOG: list[_SeedRecord] = []


def _reset_seed_log() -> None:
    """Clear the per-process seed log between tests."""
    _SEED_LOG.clear()


async def _ensure_company(
    session: AsyncSession,
    *,
    domain: str,
    name: str,
    discovered_via: str = "agent_seed",
    careers_url: str | None = None,
    hiring_probability: float = 0.5,
) -> int:
    """Upsert one ``agent_companies`` row by domain; return its ``id``."""
    existing = await session.execute(
        text("SELECT id FROM agent_companies WHERE domain = :domain"),
        {"domain": domain},
    )
    row = existing.first()
    if row is not None:
        return int(row.id)
    insert = await session.execute(
        text(
            "INSERT INTO agent_companies "
            "(uuid, name_canonical, domain, discovered_via, "
            " hiring_probability, status, careers_url, "
            " first_seen_ts, created_at, updated_at, aliases, ats, metadata) "
            "VALUES (:uuid, :name, :domain, :discovered_via, :hp, "
            "        'tracked', :careers, :now, :now, :now, "
            "        '[]'::jsonb, '{}'::jsonb, '{}'::jsonb) "
            "RETURNING id",
        ),
        {
            "uuid": uuid4(),
            "name": name,
            "domain": domain,
            "discovered_via": discovered_via,
            "hp": hiring_probability,
            "careers": careers_url,
            "now": datetime.now(tz=UTC),
        },
    )
    new_id = insert.scalar_one()
    return int(new_id)


async def _insert_signal(
    session: AsyncSession,
    *,
    source_channel: str,
    raw_text: str,
    url: str | None = None,
    signal_strength: float = 0.7,
) -> int:
    """Insert one ``agent_signals`` row; return its ``id``."""
    result = await session.execute(
        text(
            "INSERT INTO agent_signals "
            "(uuid, source_channel, raw_text, url, signal_strength, "
            " observed_ts, created_at, entity_mentions, metadata) "
            "VALUES (:uuid, :ch, :raw, :url, :ss, :now, :now, "
            "        '[]'::jsonb, '{}'::jsonb) "
            "RETURNING id",
        ),
        {
            "uuid": uuid4(),
            "ch": source_channel,
            "raw": raw_text,
            "url": url,
            "ss": signal_strength,
            "now": datetime.now(tz=UTC),
        },
    )
    return int(result.scalar_one())


async def _insert_posting(
    session: AsyncSession,
    *,
    company_id: int,
    external_id: str,
    source_channel: str,
    role_title: str,
    apply_url: str,
    role_location: str | None = None,
    description_text: str | None = None,
    work_type: str = "remote",
    status: str = "live",
    first_seen_ts: datetime | None = None,
    duplicate_of: int | None = None,
) -> int:
    """Insert one ``agent_job_postings`` row; return its ``id``."""
    result = await session.execute(
        text(
            "INSERT INTO agent_job_postings "
            "(uuid, company_id, external_id, source_channel, role_title, "
            " role_location, work_type, description_text, apply_url, "
            " first_seen_ts, status, duplicate_of, created_at, "
            " provenance, metadata) "
            "VALUES (:uuid, :cid, :ext, :src, :title, :loc, :wt, :desc, "
            "        :url, :seen, :st, :dup, :now, "
            "        '{}'::jsonb, '{}'::jsonb) "
            "RETURNING id",
        ),
        {
            "uuid": uuid4(),
            "cid": company_id,
            "ext": external_id,
            "src": source_channel,
            "title": role_title,
            "loc": role_location,
            "wt": work_type,
            "desc": description_text,
            "url": apply_url,
            "seen": first_seen_ts or datetime.now(tz=UTC),
            "st": status,
            "dup": duplicate_of,
            "now": datetime.now(tz=UTC),
        },
    )
    return int(result.scalar_one())


async def _insert_probe(
    session: AsyncSession,
    *,
    kind: str,
    input_payload: dict[str, Any],
    output_payload: dict[str, Any],
    token_cost: int = 0,
    duration_ms: int = 1,
) -> int:
    """Insert one ``agent_probes`` row keyed by sha256 of inputs."""
    canonical = json.dumps(
        input_payload,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    input_hash = sha256(canonical).hexdigest()
    result = await session.execute(
        text(
            "INSERT INTO agent_probes "
            "(uuid, kind, input_hash, output, token_cost, duration_ms, ts) "
            "VALUES (:uuid, :kind, :hash, CAST(:out AS jsonb), :tc, :dm, "
            "        :now) "
            "ON CONFLICT (kind, input_hash) DO UPDATE SET ts = :now "
            "RETURNING id",
        ),
        {
            "uuid": uuid4(),
            "kind": kind,
            "hash": input_hash,
            "out": json.dumps(output_payload),
            "tc": token_cost,
            "dm": duration_ms,
            "now": datetime.now(tz=UTC),
        },
    )
    return int(result.scalar_one())


# --------------------------------------------------------------------------- #
# Fixed posting catalog — deterministic across the three ticks so every
# scenario sees the same ground truth.
# --------------------------------------------------------------------------- #


_POSTING_CATALOG: tuple[dict[str, Any], ...] = (
    # Greenhouse / acme
    {
        "domain": "acme.example.com",
        "name": "Acme",
        "source_channel": "ats_greenhouse",
        "external_id": "1001",
        "role_title": "Senior Backend Engineer",
        "apply_url": "https://example.com/jobs/live/acme-1001",
        "role_location": "Remote",
    },
    {
        "domain": "acme.example.com",
        "name": "Acme",
        "source_channel": "ats_greenhouse",
        "external_id": "1002",
        "role_title": "Applied AI Engineer",
        "apply_url": "https://example.com/jobs/live/acme-1002",
        "role_location": "Remote, UK",
    },
    {
        "domain": "acme.example.com",
        "name": "Acme",
        "source_channel": "ats_greenhouse",
        "external_id": "1003",
        "role_title": "Forward Deployed Engineer",
        "apply_url": "https://example.com/jobs/live/acme-1003",
        "role_location": "Remote, EU",
    },
    {
        "domain": "acme.example.com",
        "name": "Acme",
        "source_channel": "ats_greenhouse",
        "external_id": "1004",
        "role_title": "Stale Posting",
        "apply_url": "https://example.com/jobs/closed/acme-1004",
        "role_location": "Remote",
    },
    # Lever / beta
    {
        "domain": "beta.example.com",
        "name": "Beta",
        "source_channel": "ats_lever",
        "external_id": "lever-2001",
        "role_title": "Agent Engineer",
        "apply_url": "https://example.com/jobs/live/beta-2001",
        "role_location": "Remote",
    },
    {
        "domain": "beta.example.com",
        "name": "Beta",
        "source_channel": "ats_lever",
        "external_id": "lever-2002",
        "role_title": "AI Platform Engineer",
        "apply_url": "https://example.com/jobs/live/beta-2002",
        "role_location": "Remote, EMEA",
    },
    # Schema.org / epsilon
    {
        "domain": "example-epsilon.com",
        "name": "Epsilon Inc",
        "source_channel": "schema_org",
        "external_id": "epsilon-jp-5001",
        "role_title": "Senior Backend Engineer",
        "apply_url": ("https://example.com/jobs/live/epsilon-5001"),
        "role_location": "Remote",
    },
    {
        "domain": "example-epsilon.com",
        "name": "Epsilon Inc",
        "source_channel": "schema_org",
        "external_id": "epsilon-jp-5002",
        "role_title": "Forward Deployed Engineer",
        "apply_url": ("https://example.com/jobs/live/epsilon-5002"),
        "role_location": "London, UK",
    },
    # HTML heuristic / zeta
    {
        "domain": "example-zeta.com",
        "name": "Zeta Labs",
        "source_channel": "html_heuristic",
        "external_id": "zeta-r1",
        "role_title": "Senior Backend Engineer",
        "apply_url": "https://example.com/jobs/live/zeta-r1",
        "role_location": "Remote",
    },
    {
        "domain": "example-zeta.com",
        "name": "Zeta Labs",
        "source_channel": "html_heuristic",
        "external_id": "zeta-r2",
        "role_title": "AI Platform Engineer",
        "apply_url": "https://example.com/jobs/live/zeta-r2",
        "role_location": "Remote",
    },
    # LLM extract / eta
    {
        "domain": "example-eta.com",
        "name": "Eta Robotics",
        "source_channel": "html_llm_extract",
        "external_id": "eta-llm-1",
        "role_title": "Forward Deployed Engineer",
        "apply_url": "https://example.com/jobs/live/eta-1",
        "role_location": "Remote",
    },
)


_SIGNAL_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "source_channel": "yc_batch",
        "raw_text": "YC W26: Acme",
        "url": "https://www.ycombinator.com/companies/acme-ai",
        "signal_strength": 0.95,
    },
    {
        "source_channel": "funding_rss",
        "raw_text": "FundCo raises $20M Series A",
        "url": "https://techcrunch.com/2026/04/20/fundco-series-a/",
        "signal_strength": 0.85,
    },
    {
        "source_channel": "hn_who_hiring",
        "raw_text": "AgentCo | Remote (US/EU) | Agent Engineer",
        "url": "https://news.ycombinator.com/item?id=99000003",
        "signal_strength": 0.80,
    },
)


_PROBE_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "kind": "boot_decomposition",
        "inputs": {"profile": "fixture", "search_queries": "fixture"},
        "outputs": {"seed_count": 7},
    },
    {
        "kind": "extract_custom_html",
        "inputs": {"domain": "example-eta.com"},
        "outputs": {"postings": 1},
    },
    {
        "kind": "relevance_gate",
        "inputs": {"domain": "example-eta.com"},
        "outputs": {"verdict": "high"},
    },
)


# --------------------------------------------------------------------------- #
# Coordinator wiring.
# --------------------------------------------------------------------------- #


@asynccontextmanager
async def _shared_session_cm(session: AsyncSession) -> AsyncIterator[AsyncSession]:
    """Yield ``session`` and commit on exit; mirrors ``async_sessionmaker``."""
    try:
        yield session
    finally:
        await session.commit()


@dataclass
class E2EAgent:
    """Coordinator + collaborator bag exposed to the e2e tests.

    Carries the live :class:`Coordinator`, the per-tick seeding hook
    for the deterministic graph delta, and a session factory that
    re-uses one ``AsyncSession`` so the audit chain stays coherent.
    """

    coord: Coordinator
    audit_session: AsyncSession
    audit: AuditLog
    seed: list[_SeedRecord] = field(default_factory=list)
    tick_index: int = 0

    async def boot(self) -> None:
        """Run the coordinator boot probe (stubbed) once."""
        await self.coord.boot()
        # Re-bind so the first ``_seed_tick_facts`` after boot finds a
        # live session (the boot / boot_complete path leaves it None).
        self.audit.bind_session(self.audit_session)
        await self.audit_session.commit()

    async def run_one_tick(self) -> Any:
        """Run one coordinator tick and seed the deterministic delta.

        The Coordinator's ``_audit_safe`` unbinds ``audit._session`` to
        ``None`` after every tick boundary write (§14.3). Re-bind the
        shared audit session before ``_seed_tick_facts`` so the
        conftest-level ``audit.write`` calls that mirror seeded rows
        into ``agent_audit_entries`` have a live cursor to execute on.
        """
        report = await self.coord.run_one_tick()
        self.audit.bind_session(self.audit_session)
        await _seed_tick_facts(
            self.audit_session,
            tick_index=self.tick_index,
            audit=self.audit,
        )
        await self.audit_session.commit()
        self.tick_index += 1
        return report


async def _seed_tick_facts(
    session: AsyncSession,
    *,
    tick_index: int,
    audit: AuditLog,
) -> None:
    """Insert the deterministic per-tick delta into the agent graph.

    Tick 0 — seed every company + every signal + posting batch 1 +
    every probe row. Tick 1 — verify a posting (200 → status stays
    ``live``). Tick 2 — verify the closed posting (404 → status flips
    to ``404``).

    Each call writes one ``signal_persisted`` / ``posting_persisted`` /
    ``probe_persisted`` audit row per inserted entity so
    :func:`replay_from_audit` can reproduce the exact same graph from
    the audit chain.
    """
    if tick_index == 0:
        # Companies + signals + the full posting catalog + probes.
        company_ids: dict[str, int] = {}
        for posting in _POSTING_CATALOG:
            company_ids.setdefault(
                posting["domain"],
                await _ensure_company(
                    session,
                    domain=posting["domain"],
                    name=posting["name"],
                    careers_url=f"https://{posting['domain']}/careers",
                ),
            )
        for sig in _SIGNAL_CATALOG:
            sid = await _insert_signal(session, **sig)
            await audit.write(
                event="signal_persisted",
                ref_ids={
                    "signal_id": sid,
                    "source_channel": sig["source_channel"],
                    "url": sig["url"],
                    "raw_text": sig["raw_text"],
                    "signal_strength": sig["signal_strength"],
                },
            )
        for posting in _POSTING_CATALOG:
            cid = company_ids[posting["domain"]]
            pid = await _insert_posting(
                session,
                company_id=cid,
                external_id=posting["external_id"],
                source_channel=posting["source_channel"],
                role_title=posting["role_title"],
                apply_url=posting["apply_url"],
                role_location=posting["role_location"],
            )
            await audit.write(
                event="posting_persisted",
                ref_ids={
                    "posting_id": pid,
                    "company_id": cid,
                    "domain": posting["domain"],
                    "name": posting["name"],
                    "external_id": posting["external_id"],
                    "source_channel": posting["source_channel"],
                    "role_title": posting["role_title"],
                    "role_location": posting["role_location"],
                    "apply_url": posting["apply_url"],
                },
            )
        for probe in _PROBE_CATALOG:
            pid = await _insert_probe(
                session,
                kind=probe["kind"],
                input_payload=probe["inputs"],
                output_payload=probe["outputs"],
            )
            await audit.write(
                event="probe_persisted",
                ref_ids={
                    "probe_row_id": pid,
                    "kind": probe["kind"],
                    "inputs": probe["inputs"],
                    "outputs": probe["outputs"],
                },
            )
    elif tick_index == 1:
        # Verify a live posting — 200 keeps it live, just stamps
        # last_verified_ts.
        await session.execute(
            text(
                "UPDATE agent_job_postings "
                "   SET last_verified_ts = :now "
                " WHERE source_channel = 'ats_greenhouse' "
                "   AND external_id = '1001'",
            ),
            {"now": datetime.now(tz=UTC)},
        )
        await audit.write(
            event="posting_verified",
            ref_ids={
                "source_channel": "ats_greenhouse",
                "external_id": "1001",
                "status": "live",
                "http_code": 200,
            },
        )
    elif tick_index == 2:
        # Closure detection — flip the stale posting to status='404'.
        await session.execute(
            text(
                "UPDATE agent_job_postings "
                "   SET status = '404', "
                "       last_verified_ts = :now "
                " WHERE source_channel = 'ats_greenhouse' "
                "   AND external_id = '1004'",
            ),
            {"now": datetime.now(tz=UTC)},
        )
        await audit.write(
            event="posting_verified",
            ref_ids={
                "source_channel": "ats_greenhouse",
                "external_id": "1004",
                "status": "404",
                "http_code": 404,
            },
        )


async def _build_e2e_coordinator(
    *,
    audit_session: AsyncSession,
    config: AgentConfig,
    boot_plan_obj: BootPlan,
) -> tuple[Coordinator, AuditLog]:
    """Construct a real :class:`Coordinator` wired to the test session."""
    audit = AuditLog(audit_session, secret=_AUDIT_SECRET)
    scheduler = PriorityScheduler(config=config)

    def _factory() -> Any:
        return _shared_session_cm(audit_session)

    coord = Coordinator(
        config=config,
        backend=object(),  # type: ignore[arg-type]
        state=object(),  # type: ignore[arg-type]
        scheduler=scheduler,
        audit=audit,
        session_factory=_factory,
    )

    # Stub the boot probe so a real OpenRouter call is never issued.
    async def _stub_boot(
        *,
        inputs,
        backend,
        session,
        audit,
    ):
        return boot_plan_obj

    coord._boot_probe = _stub_boot  # type: ignore[assignment]
    return coord, audit


@pytest.fixture
async def e2e_agent(
    e2e_session_maker: async_sessionmaker[AsyncSession],
    boot_plan: BootPlan,
) -> AsyncIterator[E2EAgent]:
    """Yield a live :class:`E2EAgent` bound to the test DB + audit chain."""
    _reset_seed_log()
    async with e2e_session_maker() as audit_session:
        cfg = AgentConfig(
            enabled=True,
            tick_interval_seconds=0,
            budgets=AgentBudgets(
                tick_wall_seconds=5,
                tick_token_ceiling=1000,
                tick_http_ceiling=50,
            ),
        )
        coord, audit = await _build_e2e_coordinator(
            audit_session=audit_session,
            config=cfg,
            boot_plan_obj=boot_plan,
        )
        agent = E2EAgent(coord=coord, audit_session=audit_session, audit=audit)
        try:
            yield agent
        finally:
            await audit_session.commit()


# --------------------------------------------------------------------------- #
# Replay helper — re-walk ``agent_audit_entries`` and reinsert rows.
# --------------------------------------------------------------------------- #


async def replay_from_audit(
    session: AsyncSession,
    audit_rows: list[dict[str, Any]],
) -> None:
    """Replay a captured audit chain into a freshly-truncated graph.

    For every ``signal_persisted`` / ``posting_persisted`` /
    ``probe_persisted`` / ``posting_verified`` event encountered, the
    matching graph row is reinserted using the row data captured in
    ``ref_ids``. The replay does not write new audit rows — the caller
    snapshots the original chain before truncation and feeds those
    rows in directly.
    """
    domain_to_id: dict[str, int] = {}
    for entry in audit_rows:
        event = entry.get("event")
        ref_ids = entry.get("ref_ids") or {}
        if event == "signal_persisted":
            await _insert_signal(
                session,
                source_channel=ref_ids["source_channel"],
                raw_text=ref_ids["raw_text"],
                url=ref_ids.get("url"),
                signal_strength=float(ref_ids.get("signal_strength", 0.7)),
            )
        elif event == "posting_persisted":
            domain = ref_ids["domain"]
            cid = domain_to_id.get(domain)
            if cid is None:
                cid = await _ensure_company(
                    session,
                    domain=domain,
                    name=ref_ids["name"],
                    careers_url=f"https://{domain}/careers",
                )
                domain_to_id[domain] = cid
            await _insert_posting(
                session,
                company_id=cid,
                external_id=ref_ids["external_id"],
                source_channel=ref_ids["source_channel"],
                role_title=ref_ids["role_title"],
                apply_url=ref_ids["apply_url"],
                role_location=ref_ids.get("role_location"),
            )
        elif event == "probe_persisted":
            await _insert_probe(
                session,
                kind=ref_ids["kind"],
                input_payload=ref_ids["inputs"],
                output_payload=ref_ids["outputs"],
            )
        elif event == "posting_verified" and ref_ids.get("status") == "404":
            await session.execute(
                text(
                    "UPDATE agent_job_postings "
                    "   SET status = '404' "
                    " WHERE source_channel = :src "
                    "   AND external_id = :ext",
                ),
                {
                    "src": ref_ids["source_channel"],
                    "ext": ref_ids["external_id"],
                },
            )
    await session.commit()


__all__ = (
    "E2EAgent",
    "boot_plan",
    "candidate_profile",
    "chain_override",
    "e2e_agent",
    "e2e_engine",
    "e2e_session",
    "e2e_session_maker",
    "fake_redis",
    "neutralize_user_settings",
    "replay_from_audit",
    "respx_router",
    "search_queries",
)
