from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.db import session_scope, upgrade_head
from app.tables.jobs import (
    JobPostingRow,
    UserJobStateRow,
    enable_job_ingest,
    upsert_posting,
)
from domain.jobs import JobPosting, UserJobState, dedup_key, normalize_posting
from test_identity_db import (
    APP_ROLE,
    _app_role_session,
    _create_user,
    _sqlstate,
)
from test_identity_db import (
    identity_database as identity_database,
)
from test_identity_db import (
    postgres_database as postgres_database,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "jobs.json"
JOB_ACTIONS = (
    "open",
    "saved",
    "applied",
    "interview",
    "offer",
    "rejected",
    "skipped",
)


@pytest.fixture(scope="module")
def synthetic_jobs() -> dict[str, object]:
    return json.loads(FIXTURES.read_text(encoding="utf-8"))


@pytest.fixture
async def jobs_database(identity_database: str) -> AsyncIterator[str]:
    engine = create_async_engine(identity_database, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(f"GRANT SELECT, INSERT, UPDATE ON job_postings TO {APP_ROLE}")
            )
            await connection.execute(
                text(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON user_job_states TO {APP_ROLE}"
                )
            )
    finally:
        await engine.dispose()
    yield identity_database


def _payload(fixtures: dict[str, object], index: int) -> dict[str, object]:
    postings = fixtures["postings"]
    assert isinstance(postings, list)
    payload = postings[index]
    assert isinstance(payload, dict)
    return copy.deepcopy(payload)


def _variant(fixtures: dict[str, object]) -> dict[str, object]:
    variant = fixtures["variant"]
    assert isinstance(variant, dict)
    return copy.deepcopy(variant)


def _posting(fixtures: dict[str, object], index: int) -> JobPosting:
    return normalize_posting(_payload(fixtures, index))


def test_posting_validation_and_dedup(synthetic_jobs: dict[str, object]) -> None:
    posting = _posting(synthetic_jobs, 0)
    assert posting.url == "https://boards.example.test/acme-synthetic/jobs/1001"
    assert posting.company == "Acme Synthetic Systems"
    assert posting.first_seen_at == datetime(2026, 12, 1, 10, tzinfo=UTC)
    assert posting.salary_min is not None and posting.salary_max is not None
    assert posting.salary_min < posting.salary_max

    variant = normalize_posting(_variant(synthetic_jobs))
    assert dedup_key(posting) == dedup_key(variant)
    assert dedup_key(posting) == dedup_key(normalize_posting(_payload(synthetic_jobs, 0)))
    assert len(dedup_key(posting)) == 64
    assert len({dedup_key(_posting(synthetic_jobs, index)) for index in range(3)}) == 3

    http_payload = _payload(synthetic_jobs, 0)
    http_payload["url"] = "http://boards.example.test/acme-synthetic/jobs/1001"
    assert normalize_posting(http_payload).url.startswith("http://")

    boundary = _payload(synthetic_jobs, 0)
    boundary["description"] = "abcdefghij"
    assert normalize_posting(boundary).description == "abcdefghij"

    invalid_urls = (
        "ftp://boards.example.test/job",
        "javascript:alert(1)",
        "https://",
        "not a url",
    )
    for url in invalid_urls:
        payload = _payload(synthetic_jobs, 0)
        payload["url"] = url
        with pytest.raises((ValueError, ValidationError)):
            normalize_posting(payload)

    for description in ("  short   ", "123456789"):
        payload = _payload(synthetic_jobs, 0)
        payload["description"] = description
        with pytest.raises((ValueError, ValidationError)):
            normalize_posting(payload)

    payload = _payload(synthetic_jobs, 0)
    payload["salary_min"] = 200000
    payload["salary_max"] = 100000
    with pytest.raises((ValueError, ValidationError)):
        normalize_posting(payload)

    payload = _payload(synthetic_jobs, 0)
    payload["work_type"] = "sometimes"
    with pytest.raises((ValueError, ValidationError)):
        normalize_posting(payload)

    payload = _payload(synthetic_jobs, 0)
    payload["salary_currency"] = "US"
    with pytest.raises((ValueError, ValidationError)):
        normalize_posting(payload)

    payload = _payload(synthetic_jobs, 0)
    payload["collected_at"] = "2026-12-01T10:00:00"
    with pytest.raises((ValueError, ValidationError)):
        normalize_posting(payload)

    payload = _payload(synthetic_jobs, 0)
    payload["unexpected"] = "silently accepting this would hide malformed rows"
    with pytest.raises((ValueError, ValidationError)):
        normalize_posting(payload)

    for action in JOB_ACTIONS:
        state = UserJobState(action=action)
        assert state.action == action
        assert state.archived is False
    with pytest.raises((ValueError, ValidationError)):
        UserJobState(action="ghosted")
    assert UserJobState(action="applied", archived=True).archived is True


async def test_duplicate_upsert_preserves_first_seen_and_source(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    first = _posting(synthetic_jobs, 0)
    repeat = normalize_posting(_variant(synthetic_jobs))
    earlier = datetime(2026, 12, 1, 10, tzinfo=UTC)
    later = datetime(2026, 12, 3, 9, tzinfo=UTC)
    user_id = await _create_user()

    async with _app_role_session(jobs_database, user_id) as session:
        await enable_job_ingest(session)
        created = await upsert_posting(session, first)
        created_id = created.id
        assert created.first_seen_at == earlier
        assert created.last_seen_at == earlier

    async with _app_role_session(jobs_database, user_id) as session:
        await enable_job_ingest(session)
        updated = await upsert_posting(session, repeat)
        assert updated.id == created_id
        assert updated.first_seen_at == earlier
        assert updated.last_seen_at == later
        assert updated.url == first.url
        assert updated.attribution == first.attribution
        assert updated.description == repeat.description

    async with session_scope() as session:
        rows = (await session.scalars(select(JobPostingRow))).all()
        assert len(rows) == 1
        assert rows[0].id == created_id

    async with _app_role_session(jobs_database, user_id) as session:
        await enable_job_ingest(session)
        regressed = await upsert_posting(session, first)
        assert regressed.last_seen_at == later

    with pytest.raises(DBAPIError) as duplicate:
        async with session_scope() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO job_postings (
                        dedup_key, source, source_job_id, url, title, company,
                        location, work_type, salary_min, salary_max,
                        salary_currency, salary_period, keywords, description,
                        attribution, posted_at, collected_at, first_seen_at,
                        last_seen_at
                    )
                    SELECT
                        dedup_key, source, source_job_id, url, title, company,
                        location, work_type, salary_min, salary_max,
                        salary_currency, salary_period, keywords, description,
                        attribution, posted_at, collected_at, first_seen_at,
                        last_seen_at
                    FROM job_postings
                    WHERE dedup_key = :dedup_key
                    """
                ),
                {"dedup_key": dedup_key(first)},
            )
    assert _sqlstate(duplicate.value) == "23505"


async def test_user_job_state_is_isolated_per_user(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    url = jobs_database
    user_a = await _create_user()
    user_b = await _create_user()
    posting = _posting(synthetic_jobs, 1)

    async with session_scope() as session:
        row = await upsert_posting(session, posting)
        posting_id = row.id
        canonical_title = row.title
        canonical_description = row.description

    async with _app_role_session(url, user_a) as session:
        session.add(
            UserJobStateRow(
                user_id=user_a,
                posting_id=posting_id,
                action="applied",
                archived=True,
            )
        )

    async with _app_role_session(url, user_b) as session:
        session.add(
            UserJobStateRow(
                user_id=user_b,
                posting_id=posting_id,
                action="saved",
                archived=False,
            )
        )

    async with _app_role_session(url, user_a) as session:
        visible = (await session.scalars(select(UserJobStateRow))).all()
        assert [(state.user_id, state.action, state.archived) for state in visible] == [
            (user_a, "applied", True)
        ]
        readable = await session.get(JobPostingRow, posting_id)
        assert readable is not None
        assert readable.title == canonical_title

    async with _app_role_session(url, user_b) as session:
        visible = (await session.scalars(select(UserJobStateRow))).all()
        assert [(state.user_id, state.action, state.archived) for state in visible] == [
            (user_b, "saved", False)
        ]

    with pytest.raises(DBAPIError) as cross_user_insert:
        async with _app_role_session(url, user_a) as session:
            session.add(
                UserJobStateRow(
                    user_id=user_b,
                    posting_id=posting_id,
                    action="offer",
                    archived=False,
                )
            )
    assert _sqlstate(cross_user_insert.value) == "42501"

    async with _app_role_session(url, user_a) as session:
        blocked = await session.execute(
            update(UserJobStateRow)
            .where(UserJobStateRow.user_id == user_b)
            .values(action="rejected")
        )
        assert blocked.rowcount == 0

    async with _app_role_session(url, user_a) as session:
        await session.execute(
            update(UserJobStateRow)
            .where(UserJobStateRow.user_id == user_a)
            .values(action="interview", archived=False)
        )

    async with _app_role_session(url, user_b) as session:
        state = (await session.scalars(select(UserJobStateRow))).one()
        assert state.action == "saved"
        assert state.archived is False

    async with session_scope() as session:
        canonical = await session.get(JobPostingRow, posting_id)
        assert canonical is not None
        assert canonical.title == canonical_title
        assert canonical.description == canonical_description


async def test_shared_job_corpus_requires_trusted_ingest(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    url = jobs_database
    user_id = await _create_user()
    posting = _posting(synthetic_jobs, 2)

    async with session_scope() as session:
        row = await upsert_posting(session, posting)
        posting_id = row.id

    async with _app_role_session(url, user_id) as session:
        readable = await session.get(JobPostingRow, posting_id)
        assert readable is not None
        assert readable.company == posting.company

        blocked = await session.execute(
            update(JobPostingRow)
            .where(JobPostingRow.id == posting_id)
            .values(title="Tampered by an unprivileged writer")
        )
        assert blocked.rowcount == 0

    with pytest.raises(DBAPIError) as denied_delete:
        async with _app_role_session(url, user_id) as session:
            await session.execute(
                delete(JobPostingRow).where(JobPostingRow.id == posting_id)
            )
    assert _sqlstate(denied_delete.value) == "42501"

    async with session_scope() as session:
        unchanged = await session.get(JobPostingRow, posting_id)
        assert unchanged is not None
        assert unchanged.title == posting.title

    async with _app_role_session(url, user_id) as session:
        await enable_job_ingest(session)
        trusted = await session.execute(
            update(JobPostingRow)
            .where(JobPostingRow.id == posting_id)
            .values(description="Updated by the trusted synthetic ingest path.")
        )
        assert trusted.rowcount == 1

    async with session_scope() as session:
        changed = await session.get(JobPostingRow, posting_id)
        assert changed is not None
        assert changed.description == "Updated by the trusted synthetic ingest path."


def _alembic_config(url: str) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def _downgrade_to(url: str, revision: str) -> None:
    command.downgrade(_alembic_config(url), revision)


async def _schema_state(
    url: str,
) -> tuple[str | None, set[str], dict[str, tuple[bool, bool]], set[tuple[str, str]]]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
            tables = set(
                (
                    await connection.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                ).scalars()
            )
            rls_rows = (
                await connection.execute(
                    text(
                        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                        "FROM pg_class AS c "
                        "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' "
                        "AND c.relname IN ('job_postings', 'user_job_states')"
                    )
                )
            ).all()
            policies = {
                (row[0], row[1])
                for row in (
                    await connection.execute(
                        text(
                            "SELECT policyname, cmd FROM pg_policies "
                            "WHERE schemaname = 'public' "
                            "AND tablename IN ('job_postings', 'user_job_states')"
                        )
                    )
                ).all()
            }
    finally:
        await engine.dispose()
    return revision, tables, {row[0]: (row[1], row[2]) for row in rls_rows}, policies


async def test_jobs_migration_is_reversible_and_isolated(
    jobs_database: str,
) -> None:
    url = jobs_database
    revision, tables, rls, policies = await _schema_state(url)
    assert revision == "0005_jobs"
    assert {"users", "user_settings", "user_profiles"} <= tables
    assert {"job_postings", "user_job_states"} <= tables
    assert rls == {
        "job_postings": (True, True),
        "user_job_states": (True, True),
    }
    assert policies == {
        ("job_postings_public_read", "SELECT"),
        ("job_postings_ingest_insert", "INSERT"),
        ("job_postings_ingest_update", "UPDATE"),
        ("user_job_states_self", "ALL"),
    }

    await asyncio.to_thread(_downgrade_to, url, "0004_profile_backup")
    revision, tables, rls, policies = await _schema_state(url)
    assert revision == "0004_profile_backup"
    assert {"users", "user_settings", "user_profiles"} <= tables
    assert "job_postings" not in tables
    assert "user_job_states" not in tables
    assert rls == {}
    assert policies == set()

    await upgrade_head(url)
    revision, tables, rls, policies = await _schema_state(url)
    assert revision == "0005_jobs"
    assert {"job_postings", "user_job_states"} <= tables
    assert rls == {
        "job_postings": (True, True),
        "user_job_states": (True, True),
    }
