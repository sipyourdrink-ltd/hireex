"""A-15 integration tests for :func:`promote_agent_postings_to_ingest`.

Uses the compose Postgres in the same way as
:mod:`tests.unit.test_agent_audit` so we exercise the real UNIQUE
``(source, external_id)`` index and the real ``agent_job_postings``
table definition. Each test truncates the agent / job_listings /
filtered_jobs tables on setup + teardown so ordering is irrelevant.

Skipped when the compose DB is unreachable (same probe the A-04 /
A-06 suites use).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
import importlib
import os

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.agents.config import AgentConfig
from core.agents.models import (
    AgentCompany,
    AgentJobPosting,
    JobPostingStatus,
    JobWorkType,
)
from core.db.models import JobListing
from flows.agent_ingest import (
    AgentDisabledError,
    PromotionReport,
    promote_agent_postings_to_ingest,
)

# --------------------------------------------------------------------------- #
# DB probe — mirrors tests/unit/test_agent_audit.py.
# --------------------------------------------------------------------------- #


def _async_dsn() -> str:
    """Return an async SQLAlchemy DSN for the compose Postgres."""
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
        return url
    return "postgresql+asyncpg://postgres:postgres@db:5432/postgres"


async def _probe_db() -> bool:
    """Return True iff the compose Postgres accepts a trivial SELECT."""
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
    """Return True iff the compose Postgres is reachable."""
    try:
        return asyncio.get_event_loop().run_until_complete(_probe_db())
    except RuntimeError:
        return asyncio.run(_probe_db())


_DB_UP = _db_available()
pytestmark = pytest.mark.skipif(
    not _DB_UP,
    reason="docker Postgres not reachable",
)


# --------------------------------------------------------------------------- #
# Fixtures.
# --------------------------------------------------------------------------- #


_AGENT_TABLES = (
    "agent_job_postings",
    "agent_companies",
)
_HIREEX_TABLES = (
    "filtered_jobs",
    "job_listings",
)


async def _truncate(conn: AsyncEngine) -> None:
    """Truncate agent + hireex tables so each test starts clean."""
    joined = ", ".join(_AGENT_TABLES + _HIREEX_TABLES)
    await conn.execute(  # type: ignore[attr-defined]
        text(f"TRUNCATE TABLE {joined} RESTART IDENTITY CASCADE"),
    )


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """Per-test async engine against the compose Postgres."""
    eng = create_async_engine(_async_dsn(), pool_pre_ping=True)
    async with eng.begin() as conn:
        await _truncate(conn)
    try:
        yield eng
    finally:
        async with eng.begin() as conn:
            await _truncate(conn)
        await eng.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Yield a single :class:`AsyncSession`; caller commits on success."""
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s


def _enabled_config() -> AgentConfig:
    """Return an :class:`AgentConfig` with ``enabled=True`` for tests."""
    return AgentConfig(enabled=True)


def _disabled_config() -> AgentConfig:
    """Return an :class:`AgentConfig` with ``enabled=False`` for tests."""
    return AgentConfig(enabled=False)


# --------------------------------------------------------------------------- #
# Helpers.
# --------------------------------------------------------------------------- #


async def _insert_company(
    session: AsyncSession,
    *,
    domain: str,
    name: str = "Acme",
) -> AgentCompany:
    """Insert an :class:`AgentCompany` row and return the persisted model."""
    company = AgentCompany(name_canonical=name, domain=domain)
    session.add(company)
    await session.flush()
    return company


async def _insert_posting(
    session: AsyncSession,
    *,
    company_id: int,
    external_id: str,
    source_channel: str = "ats_greenhouse",
    status: JobPostingStatus = JobPostingStatus.LIVE,
    duplicate_of: int | None = None,
    role_title: str = "Staff AI Engineer",
    role_location: str = "Berlin, DE",
    description: str = "Build agent systems.",
    apply_url: str = "https://example.com/apply",
) -> AgentJobPosting:
    """Insert an :class:`AgentJobPosting` row and return it persisted."""
    posting = AgentJobPosting(
        company_id=company_id,
        external_id=external_id,
        source_channel=source_channel,
        status=status,
        duplicate_of=duplicate_of,
        role_title=role_title,
        role_location=role_location,
        description_text=description,
        apply_url=apply_url,
        work_type=JobWorkType.REMOTE,
        posted_date=datetime.now(tz=UTC) - timedelta(days=1),
        first_seen_ts=datetime.now(tz=UTC),
        last_verified_ts=datetime.now(tz=UTC),
        provenance={"channel": source_channel},
    )
    session.add(posting)
    await session.flush()
    return posting


async def _count_job_listings(session: AsyncSession) -> int:
    """Return the number of rows in ``job_listings``."""
    result = await session.execute(text("SELECT COUNT(*) FROM job_listings"))
    return int(result.scalar_one())


async def _select_listing(
    session: AsyncSession,
    *,
    source: str,
    external_id: str,
) -> dict[str, object] | None:
    """Fetch a single ``job_listings`` row as a dict, or ``None``."""
    result = await session.execute(
        text(
            "SELECT source, external_id, role_title, company_title, "
            "role_location, job_posting_url FROM job_listings "
            "WHERE source = :s AND external_id = :e",
        ),
        {"s": source, "e": external_id},
    )
    row = result.first()
    return dict(row._mapping) if row is not None else None


# --------------------------------------------------------------------------- #
# Tests.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_three_rows_promoted(session: AsyncSession) -> None:
    """Three live, non-dup agent rows produce three new ``job_listings``."""
    company = await _insert_company(session, domain="acme.example.com")
    assert company.id is not None
    for idx, channel in enumerate(
        ("ats_greenhouse", "ats_lever", "schema_org"),
    ):
        await _insert_posting(
            session,
            company_id=company.id,
            external_id=f"job-{idx}",
            source_channel=channel,
        )
    await session.commit()

    report = await promote_agent_postings_to_ingest(
        session,
        config=_enabled_config(),
    )
    await session.commit()

    assert report == PromotionReport(
        inserted=3,
        duplicates_skipped=0,
        failed=0,
    )
    assert await _count_job_listings(session) == 3
    row = await _select_listing(
        session,
        source="agent_ats_greenhouse",
        external_id="job-0",
    )
    assert row is not None
    assert str(row["source"]).startswith("agent_")
    assert row["company_title"] == "Acme"


@pytest.mark.asyncio
async def test_second_promote_zero_inserts(session: AsyncSession) -> None:
    """Second promote call is a no-op: promoted_ts is set, UNIQUE catches."""
    company = await _insert_company(session, domain="acme2.example.com")
    assert company.id is not None
    for idx in range(3):
        await _insert_posting(
            session,
            company_id=company.id,
            external_id=f"jobx-{idx}",
            source_channel="ats_ashby",
        )
    await session.commit()

    first = await promote_agent_postings_to_ingest(
        session,
        config=_enabled_config(),
    )
    await session.commit()
    assert first.inserted == 3

    second = await promote_agent_postings_to_ingest(
        session,
        config=_enabled_config(),
    )
    await session.commit()
    assert second == PromotionReport(
        inserted=0,
        duplicates_skipped=0,
        failed=0,
    )
    assert await _count_job_listings(session) == 3


@pytest.mark.asyncio
async def test_duplicate_of_skipped(session: AsyncSession) -> None:
    """Agent rows with ``duplicate_of`` set are never considered."""
    company = await _insert_company(session, domain="dup.example.com")
    assert company.id is not None
    canonical = await _insert_posting(
        session,
        company_id=company.id,
        external_id="canon",
        source_channel="ats_greenhouse",
    )
    assert canonical.id is not None
    await _insert_posting(
        session,
        company_id=company.id,
        external_id="dup",
        source_channel="ats_greenhouse",
        duplicate_of=canonical.id,
    )
    await session.commit()

    report = await promote_agent_postings_to_ingest(
        session,
        config=_enabled_config(),
    )
    await session.commit()

    assert report.inserted == 1
    assert report.duplicates_skipped == 0
    result = await session.execute(
        text(
            "SELECT promoted_ts FROM agent_job_postings WHERE external_id = 'dup'",
        ),
    )
    promoted_ts = result.scalar_one()
    assert promoted_ts is None


@pytest.mark.asyncio
async def test_non_live_status_skipped(session: AsyncSession) -> None:
    """Only ``status='live'`` rows are eligible for promotion."""
    company = await _insert_company(session, domain="closed.example.com")
    assert company.id is not None
    await _insert_posting(
        session,
        company_id=company.id,
        external_id="live-one",
        source_channel="ats_greenhouse",
        status=JobPostingStatus.LIVE,
    )
    await _insert_posting(
        session,
        company_id=company.id,
        external_id="closed-one",
        source_channel="ats_greenhouse",
        status=JobPostingStatus.CLOSED,
    )
    await _insert_posting(
        session,
        company_id=company.id,
        external_id="stale-one",
        source_channel="ats_greenhouse",
        status=JobPostingStatus.STALE,
    )
    await session.commit()

    report = await promote_agent_postings_to_ingest(
        session,
        config=_enabled_config(),
    )
    await session.commit()

    assert report.inserted == 1
    assert await _count_job_listings(session) == 1


@pytest.mark.asyncio
async def test_agent_disabled_no_op(session: AsyncSession) -> None:
    """``enabled=False`` returns ``PromotionReport(0, 0, 0)``; no DB writes."""
    company = await _insert_company(session, domain="off.example.com")
    assert company.id is not None
    await _insert_posting(
        session,
        company_id=company.id,
        external_id="ignored",
        source_channel="ats_greenhouse",
    )
    await session.commit()

    before = await _count_job_listings(session)
    report = await promote_agent_postings_to_ingest(
        session,
        config=_disabled_config(),
    )
    after = await _count_job_listings(session)

    assert report == PromotionReport(
        inserted=0,
        duplicates_skipped=0,
        failed=0,
    )
    assert before == after == 0
    # The agent row must remain promotable next time.
    row = await session.execute(
        text(
            "SELECT promoted_ts FROM agent_job_postings WHERE external_id = 'ignored'",
        ),
    )
    assert row.scalar_one() is None


@pytest.mark.asyncio
async def test_unique_conflict_skipped(session: AsyncSession) -> None:
    """Pre-existing ``(source, external_id)`` causes ON CONFLICT skip."""
    company = await _insert_company(session, domain="clash.example.com")
    assert company.id is not None
    await _insert_posting(
        session,
        company_id=company.id,
        external_id="conflict-id",
        source_channel="ats_lever",
    )
    preexisting = JobListing(
        source="agent_ats_lever",
        external_id="conflict-id",
        role_title="Different Title",
        company_title="Different Co",
        role_location="Remote",
        role_description="Placeholder row so ON CONFLICT fires.",
        job_posting_url="https://prior.example.com/apply",
        collection_date=datetime.now(tz=UTC),
    )
    session.add(preexisting)
    await session.commit()

    report = await promote_agent_postings_to_ingest(
        session,
        config=_enabled_config(),
    )
    await session.commit()

    assert report == PromotionReport(
        inserted=0,
        duplicates_skipped=1,
        failed=0,
    )
    assert await _count_job_listings(session) == 1
    # promoted_ts MUST be set so the agent row doesn't retry forever.
    row = await session.execute(
        text(
            "SELECT promoted_ts FROM agent_job_postings "
            "WHERE external_id = 'conflict-id'",
        ),
    )
    promoted_ts = row.scalar_one()
    assert promoted_ts is not None


@pytest.mark.asyncio
async def test_invariant_linkedin_unchanged(session: AsyncSession) -> None:
    """With zero agent rows + ``enabled=True``, a linkedin row remains intact.

    Regression sentinel for the §14.2 pre-agent invariant: running the
    bridge over an empty agent table must not touch a pre-existing
    linkedin ``job_listings`` row or create spurious entries. We also
    assert the imported linkedin adapter module still loads, guarding
    against stray imports in ``flows.agent_ingest``.
    """
    # 1. Pre-seed a linkedin row as the baseline the dashboard would show.
    baseline = JobListing(
        source="linkedin",
        external_id="4127890765",
        role_title="Senior Platform Engineer",
        company_title="Example GmbH",
        role_location="Berlin, Germany",
        role_description="We build scalable platforms on GCP.",
        job_posting_url="https://linkedin.com/jobs/view/4127890765",
        collection_date=datetime.now(tz=UTC),
    )
    session.add(baseline)
    await session.commit()

    # 2. Run the promote bridge against an empty agent table.
    report = await promote_agent_postings_to_ingest(
        session,
        config=_enabled_config(),
    )
    await session.commit()

    assert report == PromotionReport(
        inserted=0,
        duplicates_skipped=0,
        failed=0,
    )
    assert await _count_job_listings(session) == 1
    row = await _select_listing(
        session,
        source="linkedin",
        external_id="4127890765",
    )
    assert row is not None
    assert row["role_title"] == "Senior Platform Engineer"
    assert row["company_title"] == "Example GmbH"

    # 3. Sanity import: the linkedin adapter module still imports cleanly,
    #    confirming no cycle was introduced by the A-15 wiring.
    linkedin_mod = importlib.import_module("core.sources.linkedin")
    assert hasattr(linkedin_mod, "__name__")


def test_agent_disabled_error_is_runtime_error() -> None:
    """Public contract: :class:`AgentDisabledError` remains a ``RuntimeError``."""
    assert issubclass(AgentDisabledError, RuntimeError)
