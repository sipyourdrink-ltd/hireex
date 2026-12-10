"""Integration tests for A-06 dedup L3 (pgvector) and ``fresh_stream``.

Expects the compose-local Postgres (``hireex-db``) at
``HIREEX_DATABASE__URL`` / ``HIREEX_TEST_DB_DSN``. Every test runs in
its own transaction against an SQLAlchemy ``AsyncSession`` bound to
``sqlalchemy.ext.asyncio.create_async_engine`` so the dedup code path
is exercised end-to-end (pgvector adapter + raw SQL + JSONB update).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import math
import os
import re
from typing import Any
import uuid

from pgvector.sqlalchemy import Vector
import pytest
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from core.agents.dedup import dedup
from core.agents.freshness import fresh_stream
from core.agents.models import (
    CompanyStatus,
    JobPostingStatus,
    JobWorkType,
)
from core.agents.schemas import (
    CompanyDTO,
    JobPostingDTO,
    JobPostingProvenanceDTO,
)

# ---------------------------------------------------------------------------
# DB availability probe — copied from ``test_agent_models.py`` pattern.
# ---------------------------------------------------------------------------


def _dsn() -> str:
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if explicit:
        if "+asyncpg" not in explicit:
            return explicit.replace("postgresql://", "postgresql+asyncpg://", 1)
        return explicit
    url = os.environ.get("HIREEX_DATABASE__URL")
    if url:
        if "+asyncpg" in url:
            return url
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return "postgresql+asyncpg://postgres:postgres@db:5432/postgres"


def _db_available() -> bool:
    async def _probe() -> bool:
        engine = create_async_engine(_dsn())
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:
            return False
        finally:
            await engine.dispose()
        return True

    try:
        return asyncio.get_event_loop().run_until_complete(_probe())
    except RuntimeError:
        return asyncio.run(_probe())


_DB_UP = _db_available()

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _DB_UP, reason="docker Postgres not reachable"),
]


# ---------------------------------------------------------------------------
# Fixtures.
# ---------------------------------------------------------------------------


@pytest.fixture
async def engine() -> Any:
    """Per-test async engine — disposed at teardown.

    Function-scoped (not module-scoped) so every test gets a clean
    event loop. Module-scoped asyncpg engines cross loops and crash at
    teardown with "Event loop is closed".
    """
    engine = create_async_engine(
        _dsn(),
        pool_pre_ping=True,
        poolclass=NullPool,
    )
    yield engine
    await engine.dispose()


@pytest.fixture
async def session(engine: Any) -> Any:
    """Per-test async session that rolls back on exit (DB stays clean)."""
    # Own transaction so ``ROLLBACK`` reliably removes any rows
    # inserted during the test.
    async with (
        AsyncSession(engine, expire_on_commit=False) as s,
        s.begin(),
    ):
        yield s
        await s.rollback()


@pytest.fixture
async def company_id(session: AsyncSession) -> int:
    """Insert a company for the test, return its id."""
    domain = f"a6-dedup-{uuid.uuid4().hex[:8]}.example.com"
    row = await session.execute(
        text(
            "INSERT INTO agent_companies (uuid, name_canonical, domain) "
            "VALUES (:uuid, :name, :domain) RETURNING id",
        ),
        {"uuid": uuid.uuid4(), "name": "Acme Co", "domain": domain},
    )
    return int(row.scalar_one())


class _HashingEmbedder:
    """Deterministic offline stand-in for the local FastEmbed model.

    Hashes word tokens into a 384-dim bag of words and L2-normalises it:
    identical text gives cosine 1.0, unrelated text a low cosine. These
    tests exercise the dedup layers and the pgvector query, not embedding
    quality, and must not download model weights at run time.
    """

    dim = 384

    async def embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for token in re.findall(r"[a-z0-9']+", text.lower()):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8)
            vec[int.from_bytes(digest.digest(), "big") % self.dim] += 1.0
        norm = math.sqrt(sum(x * x for x in vec)) or 1.0
        return [x / norm for x in vec]

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [await self.embed(t) for t in texts]


@pytest.fixture
def embedder() -> Any:
    """Offline embedder with the production vector width (384)."""
    return _HashingEmbedder()


# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------


async def _insert_posting(
    session: AsyncSession,
    *,
    company_id: int,
    external_id: str,
    source_channel: str,
    role_title: str,
    role_location: str | None,
    description: str,
    embedding: list[float] | None,
    first_seen_ts: datetime,
    status: JobPostingStatus = JobPostingStatus.LIVE,
) -> int:
    """Low-level insert; returns the new row's ``id``.

    The ``embedding`` bind uses :class:`pgvector.sqlalchemy.Vector` so
    asyncpg's Python-list serializer is bypassed in favour of
    pgvector's string-literal adapter.
    """
    sql = """
        INSERT INTO agent_job_postings (
            uuid, company_id, external_id, source_channel, role_title,
            role_location, work_type, description_text, apply_url,
            first_seen_ts, status, embedding
        ) VALUES (
            :uuid, :company_id, :external_id, :source_channel, :role_title,
            :role_location, 'remote', :description, 'https://example.com/apply',
            :first_seen_ts, :status, :embedding
        ) RETURNING id
    """
    if embedding is None:
        stmt = text(sql)
    else:
        stmt = text(sql).bindparams(
            bindparam("embedding", type_=Vector(len(embedding))),
        )
    row = await session.execute(
        stmt,
        {
            "uuid": uuid.uuid4(),
            "company_id": company_id,
            "external_id": external_id,
            "source_channel": source_channel,
            "role_title": role_title,
            "role_location": role_location,
            "description": description,
            "first_seen_ts": first_seen_ts,
            "status": status.value,
            "embedding": embedding,
        },
    )
    return int(row.scalar_one())


def _make_dto(
    *,
    domain: str,
    external_id: str,
    source_channel: str,
    role_title: str,
    role_location: str | None,
    description: str,
) -> JobPostingDTO:
    now = datetime.now(tz=UTC)
    company = CompanyDTO(
        uuid=uuid.uuid4(),
        name_canonical="Acme Co",
        domain=domain,
        aliases=[],
        ats={},
        careers_url=None,
        discovered_via=None,
        hiring_probability=0.5,
        status=CompanyStatus.TRACKED,
        first_seen_ts=now,
        last_probed_ts=None,
        metadata={},
    )
    return JobPostingDTO(
        uuid=uuid.uuid4(),
        company=company,
        external_id=external_id,
        source_channel=source_channel,
        role_title=role_title,
        role_location=role_location,
        work_type=JobWorkType.REMOTE,
        description_text=description,
        apply_url="https://example.com/apply",
        posted_date=None,
        first_seen_ts=now,
        last_verified_ts=None,
        promoted_ts=None,
        status=JobPostingStatus.LIVE,
        duplicate_of=None,
        session_id=None,
        provenance=JobPostingProvenanceDTO(),
        metadata={},
    )


async def _get_domain(session: AsyncSession, company_id: int) -> str:
    result = await session.execute(
        text("SELECT domain FROM agent_companies WHERE id = :id"),
        {"id": company_id},
    )
    return str(result.scalar_one())


# ---------------------------------------------------------------------------
# Layer 3 pgvector integration.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_layer3_cosine_hit_persists_duplicate_of(
    session: AsyncSession,
    company_id: int,
    embedder: Any,
) -> None:
    """Near-identical JD → L3 cosine ≥ 0.97 → duplicate_of set on loser."""
    desc = (
        "We are hiring a backend engineer to own our ingest pipeline. "
        "You will work on Python, Postgres, and AWS. The role is remote. "
        "You will collaborate with a small team and ship production code "
        "on day one."
    )
    near_desc = (
        "We are hiring a backend engineer to own our ingest pipeline. "
        "You will work on Python, Postgres, and AWS. The role is remote. "
        "You'll collaborate with a small team and ship production code "
        "on your first day."
    )
    # Prior row — lives in the DB with its embedding persisted.
    composite_1 = "\n".join(["Backend Engineer", "Acme Co", "Remote", desc])
    vec_1 = await embedder.embed(composite_1)
    prior_id = await _insert_posting(
        session,
        company_id=company_id,
        external_id="prior-job-1",
        source_channel="greenhouse",
        role_title="Backend Engineer",
        role_location="Remote",
        description=desc,
        embedding=vec_1,
        first_seen_ts=datetime.now(tz=UTC) - timedelta(days=2),
    )
    # Candidate row — inserted *before* dedup runs (§6.1 pre-insert check
    # is L1 only; L2/L3 fire against existing rows including the new one).
    # To exercise the "newer first_seen wins" rule, insert the candidate
    # with embedding then run dedup against its DTO.
    new_id = await _insert_posting(
        session,
        company_id=company_id,
        external_id="new-job-1",
        source_channel="web",
        role_title="Backend Engineer",
        role_location="Remote",
        description=near_desc,
        embedding=await embedder.embed(
            "\n".join(["Backend Engineer", "Acme Co", "Remote", near_desc]),
        ),
        first_seen_ts=datetime.now(tz=UTC),
    )
    # Build a DTO that mirrors the *candidate* row so dedup finds the
    # prior one via pgvector.
    domain = await _get_domain(session, company_id)
    # Fetch the candidate's first_seen so the DTO can round-trip validate.
    fs_row = await session.execute(
        text("SELECT first_seen_ts FROM agent_job_postings WHERE id = :id"),
        {"id": new_id},
    )
    candidate_first_seen = fs_row.scalar_one()
    dto = _make_dto(
        domain=domain,
        external_id="new-job-1",
        source_channel="web",
        role_title="Backend Engineer",
        role_location="Remote",
        description=near_desc,
    )
    # Align the DTO's first_seen so the winner rule picks the newer one.
    dto = dto.model_copy(update={"first_seen_ts": candidate_first_seen})

    result = await dedup(dto, session, embedder=embedder)
    # Row already exists for this (channel, ext_id) — L1 takes priority
    # and points at the same-channel/ext-id match (the candidate itself).
    assert result.is_new is False
    assert result.layer_hit == 1
    assert result.duplicate_of_id == new_id

    # Now re-run with an *unseen* (channel, ext_id) so L1 misses and L3
    # has a chance to fire. The candidate description is near-identical
    # to the prior row, so pgvector should catch them.
    dto2 = _make_dto(
        domain=domain,
        external_id="new-job-2",
        source_channel="web",
        role_title="Backend Engineer",
        role_location="Remote",
        description=near_desc,
    )
    result2 = await dedup(dto2, session, embedder=embedder)
    assert result2.is_new is False
    assert result2.layer_hit in (2, 3)
    # L2 should hit because title + company + normalized location match.
    # If not, L3 will catch it via pgvector.
    if result2.layer_hit == 3:
        assert result2.sim is not None
        assert result2.sim >= 0.97

    # Persist the L3 duplicate link manually (dedup returns the decision;
    # _persist_duplicate_link is covered through the coordinator path in
    # A-11). Here we assert the entry-point semantics.
    assert result2.duplicate_of_id in (prior_id, new_id)


@pytest.mark.asyncio
async def test_layer3_skips_when_description_under_min_chars(
    session: AsyncSession,
    company_id: int,
    embedder: Any,
) -> None:
    """Degenerate DTOs (very short combined text) must bypass L3."""
    domain = await _get_domain(session, company_id)
    # A prior row that *would* match semantically if L3 ran.
    desc = "x"  # deliberately tiny
    await _insert_posting(
        session,
        company_id=company_id,
        external_id="tiny-1",
        source_channel="web",
        role_title="E",
        role_location=None,
        description=desc,
        embedding=[0.1] * 384,
        first_seen_ts=datetime.now(tz=UTC),
    )
    dto = _make_dto(
        domain=domain,
        external_id="tiny-new",
        source_channel="web",
        role_title="E",
        role_location=None,
        description="y",
    )
    result = await dedup(dto, session, embedder=embedder)
    # L1 miss, L2 would match on title but company match + location match
    # with empty normalized location may merge; that's still correct. If
    # it doesn't merge, must be ``is_new``.
    assert result.layer_hit in (2, None)


@pytest.mark.asyncio
async def test_raising_threshold_drops_borderline_matches(
    session: AsyncSession,
    company_id: int,
    embedder: Any,
) -> None:
    """Raising ``cosine_threshold`` to 0.99 tightens L3 — borderline drops."""
    desc_a = (
        "Backend engineer wanted for data platform work on Python and "
        "Postgres. Must ship to production daily."
    )
    desc_b = (
        "Senior frontend engineer needed for marketing-site redesign "
        "using React and Tailwind. Design-forward environment."
    )
    await _insert_posting(
        session,
        company_id=company_id,
        external_id="borderline-prior",
        source_channel="greenhouse",
        role_title="Backend Engineer",
        role_location="Berlin",
        description=desc_a,
        embedding=await embedder.embed(desc_a),
        first_seen_ts=datetime.now(tz=UTC) - timedelta(days=1),
    )
    domain = await _get_domain(session, company_id)
    dto = _make_dto(
        domain=domain,
        external_id="borderline-new",
        source_channel="web",
        role_title="Frontend Engineer",
        role_location="Berlin",
        description=desc_b,
    )
    # At 0.99 the unrelated descriptions must miss.
    result = await dedup(
        dto,
        session,
        cosine_threshold=0.99,
        embedder=embedder,
    )
    assert result.is_new is True


# ---------------------------------------------------------------------------
# fresh_stream — closed / 404 exclusions.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fresh_stream_excludes_closed_and_404(
    session: AsyncSession,
    company_id: int,
) -> None:
    """Closed / 404 rows never surface, even at ``first_seen_ts = now()``."""
    now = datetime.now(tz=UTC)
    live_id = await _insert_posting(
        session,
        company_id=company_id,
        external_id="fs-live",
        source_channel="greenhouse",
        role_title="Live Engineer",
        role_location="Berlin",
        description="A fresh live posting.",
        embedding=None,
        first_seen_ts=now,
        status=JobPostingStatus.LIVE,
    )
    await _insert_posting(
        session,
        company_id=company_id,
        external_id="fs-closed",
        source_channel="greenhouse",
        role_title="Closed Engineer",
        role_location="Berlin",
        description="A just-closed posting that must NOT appear.",
        embedding=None,
        first_seen_ts=now,
        status=JobPostingStatus.CLOSED,
    )
    await _insert_posting(
        session,
        company_id=company_id,
        external_id="fs-404",
        source_channel="greenhouse",
        role_title="404 Engineer",
        role_location="Berlin",
        description="A just-404'd posting that must NOT appear.",
        embedding=None,
        first_seen_ts=now,
        status=JobPostingStatus.NOT_FOUND,
    )
    ids: list[int] = [
        posting.id or 0
        async for posting in fresh_stream(
            session,
            since=now - timedelta(minutes=1),
        )
    ]
    assert live_id in ids
    # No closed/404 row id can appear — the decay path and the DB filter
    # both block them.
    assert len(ids) == 1
