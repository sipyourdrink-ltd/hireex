"""Regression tests for the demo catalog shipped with the deployment."""

from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select

from app.demo import import_seed_postings, read_seed_postings
from app.tables.jobs import JobPostingRow, upsert_posting
from domain.jobs import dedup_key
from test_identity_db import _app_role_session
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

SEED = Path(__file__).resolve().parents[1] / "deploy" / "demo-seed"
PREVIOUS_COLLECTION = datetime(2026, 12, 9, 9, tzinfo=UTC)
PREVIOUS_LOCATIONS = {
    "synthetic-ai-systems": "Remote - Synthetic",
    "synthetic-backend-platform": "Haifa - Synthetic",
    "synthetic-frontend-product": "Europe - Synthetic",
}


def test_demo_catalog_is_varied_and_synthetic() -> None:
    jobs = read_seed_postings(SEED)
    assert len(jobs) == len({dedup_key(job) for job in jobs}) == 100
    assert len({job.title.casefold() for job in jobs}) == 100
    assert len({job.description for job in jobs}) == 100
    assert len({job.company for job in jobs}) >= 20
    assert len({job.location for job in jobs}) >= 20
    assert {job.work_type for job in jobs} == {"onsite", "hybrid", "remote"}
    for job in jobs:
        assert job.source == "demo-seed"
        assert job.source_job_id and job.source_job_id.startswith("synthetic-")
        assert job.url == f"https://boards.example.test/demo/{job.source_job_id}"
        assert "://" not in job.model_dump_json(exclude={"url"})
        text = job.model_dump_json().casefold()
        assert not any(name in text for name in ("haifa", "хайф", "חיפה", "حيفا"))


def test_demo_catalog_refreshes_previous_postings() -> None:
    jobs = {job.source_job_id: job for job in read_seed_postings(SEED)}
    for key, location in PREVIOUS_LOCATIONS.items():
        assert jobs[key].collected_at > PREVIOUS_COLLECTION
        assert jobs[key].location and jobs[key].location != location


async def test_demo_catalog_upgrade_preserves_ids_on_repeat_import(identity_database: str) -> None:
    jobs = {job.source_job_id: job for job in read_seed_postings(SEED)}
    ids = {}
    async with _app_role_session(identity_database) as session:
        # Recreate the fields that determine identity and freshness on an existing demo.
        for key, location in PREVIOUS_LOCATIONS.items():
            previous = jobs[key].model_copy(
                update={
                    "location": location,
                    "posted_at": None,
                    "collected_at": PREVIOUS_COLLECTION,
                    "first_seen_at": PREVIOUS_COLLECTION,
                    "last_seen_at": PREVIOUS_COLLECTION,
                }
            )
            ids[key] = (await upsert_posting(session, previous)).id

        query = select(JobPostingRow.source_job_id, JobPostingRow.id, JobPostingRow.location)
        for _ in range(2):
            assert await import_seed_postings(session, SEED) == 100
            rows = (await session.execute(query)).all()
            assert len(rows) == 100
            assert {r.source_job_id: r.location for r in rows} == {
                key: job.location for key, job in jobs.items()
            }
            current_ids = {r.source_job_id: r.id for r in rows}
            assert ids.items() <= current_ids.items()
            ids = current_ids
        # Some demo tests reuse this database without resetting the schema.
        await session.rollback()
