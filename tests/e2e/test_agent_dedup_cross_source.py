"""End-to-end: cross-source dedup honours layer 1 vs. layers 2/3.

Two postings collide on ``external_id`` but live on different
``source_channel`` values (``ats_greenhouse`` + ``schema_org``):

* **Layer 1 must NOT match** — the unique key is
  ``(source_channel, external_id)``, so different channels are not L1
  duplicates.
* **Layer 2 / Layer 3 should still merge them** when the title +
  company + location signal lines up — that's the whole point of the
  fuzzy + cosine layers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.agents.dedup import dedup
from core.agents.models import JobPostingStatus
from core.agents.schemas import (
    CompanyDTO,
    JobPostingDTO,
    JobPostingProvenanceDTO,
)

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


async def _seed_company_and_greenhouse_posting(
    session: AsyncSession,
) -> CompanyDTO:
    """Insert one tracked company + the canonical greenhouse posting."""
    now = datetime.now(tz=UTC)
    cid_row = await session.execute(
        text(
            "INSERT INTO agent_companies "
            "(uuid, name_canonical, domain, hiring_probability, status, "
            " careers_url, first_seen_ts, created_at, updated_at, "
            " aliases, ats, metadata) "
            "VALUES (:uuid, :name, :domain, 0.5, 'tracked', :careers, "
            "        :now, :now, :now, '[]'::jsonb, '{}'::jsonb, "
            "        '{}'::jsonb) "
            "RETURNING id, uuid",
        ),
        {
            "uuid": uuid4(),
            "name": "CrossSource Inc",
            "domain": "crosssource.example.com",
            "careers": "https://crosssource.example.com/careers",
            "now": now,
        },
    )
    rec = cid_row.mappings().first()
    assert rec is not None
    cid = int(rec["id"])
    company_uuid = rec["uuid"]

    await session.execute(
        text(
            "INSERT INTO agent_job_postings "
            "(uuid, company_id, external_id, source_channel, role_title, "
            " role_location, work_type, apply_url, first_seen_ts, status, "
            " created_at, provenance, metadata) "
            "VALUES (:uuid, :cid, 'COL-1', 'ats_greenhouse', "
            "        'Staff Software Engineer', 'Remote', 'remote', "
            "        :url, :now, 'live', :now, '{}'::jsonb, '{}'::jsonb)",
        ),
        {
            "uuid": uuid4(),
            "cid": cid,
            "url": "https://example.com/jobs/live/cs-greenhouse-COL-1",
            "now": now,
        },
    )
    await session.commit()
    return CompanyDTO(
        uuid=company_uuid,
        name_canonical="CrossSource Inc",
        domain="crosssource.example.com",
        hiring_probability=0.5,
        status="tracked",
        first_seen_ts=now,
    )


async def test_cross_source_l1_misses_l2_or_l3_merges(
    e2e_session: async_sessionmaker[AsyncSession],
) -> None:
    """Same external_id on a different channel: L1 misses, L2 (or L3) merges."""
    async with e2e_session() as s:
        company = await _seed_company_and_greenhouse_posting(s)

        # Same external_id but different ``source_channel`` — should not
        # match Layer 1.
        candidate = JobPostingDTO(
            uuid=uuid4(),
            company=company,
            external_id="COL-1",
            source_channel="schema_org",
            role_title="Staff Software Engineer",
            apply_url="https://example.com/jobs/live/cs-schema-COL-1",
            role_location="Remote",
            first_seen_ts=datetime.now(tz=UTC),
            status=JobPostingStatus.LIVE,
            provenance=JobPostingProvenanceDTO(),
        )

        class _StubEmbedder:
            async def embed(self, _text: str) -> list[float]:
                # Cosine-irrelevant baseline — Layer 2 should win first.
                return [0.05] * 384

        result = await dedup(candidate, s, embedder=_StubEmbedder())

    assert result.layer_hit != 1, (
        "Layer 1 must NOT match across different source_channels"
    )
    assert result.layer_hit in {2, 3}, result
    assert result.is_new is False
    assert result.duplicate_of_id is not None
