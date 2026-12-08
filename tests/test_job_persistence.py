from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.db import session_scope, upgrade_head
from app.tables.jobs import JobPostingRow, UserJobStateRow, upsert_posting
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
UPSERT_FUNCTION = (
    "public.upsert_job_posting(text, text, text, text, text, text, text, text, "
    "numeric, numeric, text, text, jsonb, text, text, timestamptz, timestamptz, "
    "timestamptz, timestamptz)"
)
JOB_ACTIONS = (
    "open",
    "saved",
    "applied",
    "interview",
    "offer",
    "rejected",
    "skipped",
)
JOB_FIELDS = (
    "id",
    "dedup_key",
    "source",
    "source_job_id",
    "url",
    "title",
    "company",
    "location",
    "work_type",
    "salary_min",
    "salary_max",
    "salary_currency",
    "salary_period",
    "keywords",
    "description",
    "attribution",
    "posted_at",
    "collected_at",
    "first_seen_at",
    "last_seen_at",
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
                text(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON job_postings TO {APP_ROLE}"
                )
            )
            await connection.execute(
                text(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON user_job_states TO {APP_ROLE}"
                )
            )
            await connection.execute(
                text(f"GRANT EXECUTE ON FUNCTION {UPSERT_FUNCTION} TO {APP_ROLE}")
            )
    finally:
        await engine.dispose()
    yield identity_database


def _load_entry(fixtures: dict[str, object], key: str) -> dict[str, object]:
    entry = fixtures[key]
    assert isinstance(entry, dict)
    return copy.deepcopy(entry)


def _payload(fixtures: dict[str, object], index: int) -> dict[str, object]:
    postings = fixtures["postings"]
    assert isinstance(postings, list)
    payload = postings[index]
    assert isinstance(payload, dict)
    return copy.deepcopy(payload)


def _posting(fixtures: dict[str, object], index: int) -> JobPosting:
    return normalize_posting(_payload(fixtures, index))


def _named(fixtures: dict[str, object], key: str) -> JobPosting:
    return normalize_posting(_load_entry(fixtures, key))


def _snapshot(row: JobPostingRow) -> dict[str, object]:
    return {field: getattr(row, field) for field in JOB_FIELDS}


async def _upsert_snapshot(
    jobs_database: str, user_id: object, posting: JobPosting
) -> dict[str, object]:
    async with _app_role_session(jobs_database, user_id) as session:
        return _snapshot(await upsert_posting(session, posting))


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
    assert dedup_key(posting) == dedup_key(_named(synthetic_jobs, "sparse"))
    assert dedup_key(posting) == dedup_key(_named(synthetic_jobs, "stale"))
    assert dedup_key(posting) == dedup_key(_named(synthetic_jobs, "refreshed"))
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


def _variant(fixtures: dict[str, object]) -> dict[str, object]:
    return _load_entry(fixtures, "variant")


def test_stable_source_id_ignores_sparse_location_and_work_type(
    synthetic_jobs: dict[str, object],
) -> None:
    base = _posting(synthetic_jobs, 0)
    assert base.source_job_id is not None
    sparse = _named(synthetic_jobs, "sparse")
    stale = _named(synthetic_jobs, "stale")
    assert sparse.location is None
    assert stale.location != base.location
    assert stale.work_type != base.work_type

    assert dedup_key(base) == dedup_key(sparse) == dedup_key(stale)


def test_no_source_id_uses_location_and_work_type_in_identity(
    synthetic_jobs: dict[str, object],
) -> None:
    base_payload = _payload(synthetic_jobs, 2)
    assert base_payload["source_job_id"] is None
    base = normalize_posting(base_payload)

    different_location_payload = copy.deepcopy(base_payload)
    different_location_payload["location"] = "Synthetic City A"
    different_location = normalize_posting(different_location_payload)

    different_work_payload = copy.deepcopy(base_payload)
    different_work_payload["work_type"] = "hybrid"
    different_work = normalize_posting(different_work_payload)

    base_key = dedup_key(base)
    location_key = dedup_key(different_location)
    work_key = dedup_key(different_work)
    assert len({base_key, location_key, work_key}) == 3

    presentation_payload = copy.deepcopy(base_payload)
    presentation_payload["location"] = "  ＳＹＮＴＨＥＴＩＣ   city	A "
    presentation = normalize_posting(presentation_payload)
    assert dedup_key(presentation) == location_key


def test_salary_must_be_strictly_positive(synthetic_jobs: dict[str, object]) -> None:
    for field in ("salary_min", "salary_max"):
        for value in (0, 0.0, -1):
            payload = _payload(synthetic_jobs, 0)
            payload[field] = value
            with pytest.raises((ValueError, ValidationError)):
                normalize_posting(payload)


async def test_duplicate_upsert_preserves_first_seen_and_source(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    first = _posting(synthetic_jobs, 0)
    repeat = normalize_posting(_variant(synthetic_jobs))
    earlier = datetime(2026, 12, 1, 10, tzinfo=UTC)
    later = datetime(2026, 12, 3, 9, tzinfo=UTC)
    user_id = await _create_user()

    created = await _upsert_snapshot(jobs_database, user_id, first)
    assert created["first_seen_at"] == earlier
    assert created["last_seen_at"] == earlier

    updated = await _upsert_snapshot(jobs_database, user_id, repeat)
    assert updated["id"] == created["id"]
    assert updated["first_seen_at"] == earlier
    assert updated["last_seen_at"] == later
    assert updated["url"] == first.url
    assert updated["attribution"] == first.attribution
    assert updated["description"] == repeat.description

    async with session_scope() as session:
        rows = (await session.scalars(select(JobPostingRow))).all()
        assert len(rows) == 1
        assert rows[0].id == created["id"]

    regressed = await _upsert_snapshot(jobs_database, user_id, first)
    assert regressed["last_seen_at"] == later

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


async def test_stale_duplicate_cannot_rewind_or_rewrite(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    user_id = await _create_user()
    base = _posting(synthetic_jobs, 0)
    refreshed = _named(synthetic_jobs, "refreshed")
    stale = _named(synthetic_jobs, "stale")
    assert dedup_key(base) == dedup_key(refreshed) == dedup_key(stale)

    base_snapshot = await _upsert_snapshot(jobs_database, user_id, base)
    refreshed_snapshot = await _upsert_snapshot(jobs_database, user_id, refreshed)
    stale_snapshot = await _upsert_snapshot(jobs_database, user_id, stale)

    assert refreshed_snapshot["first_seen_at"] == base_snapshot["first_seen_at"]
    assert refreshed_snapshot["url"] == base_snapshot["url"]
    assert refreshed_snapshot["attribution"] == base_snapshot["attribution"]
    assert refreshed_snapshot["collected_at"] == datetime(2026, 12, 6, 9, tzinfo=UTC)
    assert refreshed_snapshot["last_seen_at"] == datetime(2026, 12, 6, 9, tzinfo=UTC)
    assert refreshed_snapshot["location"] == "Updated Synthetic City"

    assert stale_snapshot == refreshed_snapshot


async def test_sparse_newer_duplicate_preserves_grounded_fields(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    user_id = await _create_user()
    base = _posting(synthetic_jobs, 0)
    sparse = _named(synthetic_jobs, "sparse")
    assert dedup_key(base) == dedup_key(sparse)

    base_snapshot = await _upsert_snapshot(jobs_database, user_id, base)
    sparse_snapshot = await _upsert_snapshot(jobs_database, user_id, sparse)

    for field in (
        "id",
        "location",
        "salary_min",
        "salary_max",
        "salary_currency",
        "salary_period",
        "keywords",
        "posted_at",
        "first_seen_at",
        "url",
        "attribution",
    ):
        assert sparse_snapshot[field] == base_snapshot[field], field
    assert sparse_snapshot["description"] == sparse.description
    assert sparse_snapshot["collected_at"] == sparse.collected_at
    assert sparse_snapshot["last_seen_at"] == sparse.last_seen_at


async def test_newer_complete_salary_group_refreshes_atomically(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    user_id = await _create_user()
    base = _posting(synthetic_jobs, 0)
    refreshed = _named(synthetic_jobs, "refreshed")

    base_snapshot = await _upsert_snapshot(jobs_database, user_id, base)
    refreshed_snapshot = await _upsert_snapshot(jobs_database, user_id, refreshed)

    assert refreshed_snapshot["salary_min"] == refreshed.salary_min
    assert refreshed_snapshot["salary_max"] == refreshed.salary_max
    assert refreshed_snapshot["salary_currency"] == "GBP"
    assert refreshed_snapshot["salary_period"] == "year"
    assert refreshed_snapshot["salary_currency"] != base_snapshot["salary_currency"]
    assert refreshed_snapshot["keywords"] == list(refreshed.keywords)
    assert refreshed_snapshot["posted_at"] == refreshed.posted_at
    assert refreshed_snapshot["work_type"] == "hybrid"


async def test_database_rejects_non_positive_salary(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    posting = _posting(synthetic_jobs, 0)
    async with session_scope() as session:
        row = await upsert_posting(session, posting)
        posting_id = row.id

    for column in ("salary_min", "salary_max"):
        for value in (0, -1):
            with pytest.raises(DBAPIError) as rejected:
                async with session_scope() as session:
                    await session.execute(
                        text(f"UPDATE job_postings SET {column} = :value WHERE id = :id"),
                        {"value": value, "id": posting_id},
                    )
            assert _sqlstate(rejected.value) == "23514"

    async with session_scope() as session:
        unchanged = await session.get(JobPostingRow, posting_id)
        assert unchanged is not None
        assert unchanged.salary_min == posting.salary_min
        assert unchanged.salary_max == posting.salary_max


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


async def test_shared_job_corpus_requires_security_definer_upsert(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    url = jobs_database
    user_id = await _create_user()
    posting = _posting(synthetic_jobs, 2)

    created = await _upsert_snapshot(url, user_id, posting)
    posting_id = created["id"]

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

        removed = await session.execute(
            delete(JobPostingRow).where(JobPostingRow.id == posting_id)
        )
        assert removed.rowcount == 0

    blocked_key = hashlib.sha256(b"blocked-direct-insert").hexdigest()
    copy_values = {
        "new_key": blocked_key,
        "posting_id": posting_id,
    }
    copy_statement = text(
        """
        INSERT INTO job_postings (
            dedup_key, source, source_job_id, url, title, company, location,
            work_type, salary_min, salary_max, salary_currency, salary_period,
            keywords, description, attribution, posted_at, collected_at,
            first_seen_at, last_seen_at
        )
        SELECT
            :new_key, source, source_job_id, url || '?direct=1', title, company,
            location, work_type, salary_min, salary_max, salary_currency,
            salary_period, keywords, description, attribution, posted_at,
            collected_at, first_seen_at, last_seen_at
        FROM job_postings
        WHERE id = :posting_id
        """
    )

    with pytest.raises(DBAPIError) as denied_insert:
        async with _app_role_session(url, user_id) as session:
            await session.execute(copy_statement, copy_values)
    assert _sqlstate(denied_insert.value) == "42501"

    async with _app_role_session(url, user_id) as session:
        await session.execute(text("SELECT set_config('app.job_ingest', 'on', true)"))
        still_blocked = await session.execute(
            update(JobPostingRow)
            .where(JobPostingRow.id == posting_id)
            .values(title="Tampered after forging the old marker")
        )
        assert still_blocked.rowcount == 0
        still_removed = await session.execute(
            delete(JobPostingRow).where(JobPostingRow.id == posting_id)
        )
        assert still_removed.rowcount == 0

    with pytest.raises(DBAPIError) as forged_insert:
        async with _app_role_session(url, user_id) as session:
            await session.execute(text("SELECT set_config('app.job_ingest', 'on', true)"))
            await session.execute(copy_statement, copy_values)
    assert _sqlstate(forged_insert.value) == "42501"

    async with session_scope() as session:
        unchanged = await session.get(JobPostingRow, posting_id)
        assert unchanged is not None
        assert unchanged.title == posting.title

    second = await _upsert_snapshot(url, user_id, _posting(synthetic_jobs, 1))
    assert second["title"] == _posting(synthetic_jobs, 1).title

    async with session_scope() as session:
        granted = await session.scalar(
            text("SELECT has_function_privilege(:role, :function, 'EXECUTE')"),
            {"role": APP_ROLE, "function": UPSERT_FUNCTION},
        )
        insert_privilege = await session.scalar(
            text("SELECT has_table_privilege(:role, 'job_postings', 'INSERT')"),
            {"role": APP_ROLE},
        )
    assert granted is True
    assert insert_privilege is True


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


async def _function_state(url: str) -> dict[str, Any] | None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            row = (
                await connection.execute(
                    text(
                        """
                        SELECT
                            p.prosecdef,
                            pg_get_userbyid(p.proowner) AS owner,
                            p.proconfig,
                            current_user AS migration_owner,
                            (
                                SELECT count(*)
                                FROM aclexplode(p.proacl) AS acl
                                WHERE acl.grantee = 0
                                  AND acl.privilege_type = 'EXECUTE'
                            ) AS public_execute
                        FROM pg_proc AS p
                        JOIN pg_namespace AS n ON n.oid = p.pronamespace
                        WHERE n.nspname = 'public'
                          AND p.proname = 'upsert_job_posting'
                        """
                    )
                )
            ).one_or_none()
    finally:
        await engine.dispose()
    if row is None:
        return None
    return {
        "security_definer": row[0],
        "owner": row[1],
        "config": row[2] or [],
        "migration_owner": row[3],
        "public_execute": row[4],
    }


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
        ("job_postings_owner_ingest", "ALL"),
        ("user_job_states_self", "ALL"),
    }

    function = await _function_state(url)
    assert function is not None
    assert function["security_definer"] is True
    assert function["owner"] == function["migration_owner"]
    assert function["public_execute"] == 0
    assert any(
        "search_path=pg_catalog" in config and "public" in config
        for config in function["config"]
    )

    await asyncio.to_thread(_downgrade_to, url, "0004_profile_backup")
    revision, tables, rls, policies = await _schema_state(url)
    assert revision == "0004_profile_backup"
    assert {"users", "user_settings", "user_profiles"} <= tables
    assert "job_postings" not in tables
    assert "user_job_states" not in tables
    assert rls == {}
    assert policies == set()
    assert await _function_state(url) is None

    await upgrade_head(url)
    revision, tables, rls, policies = await _schema_state(url)
    assert revision == "0005_jobs"
    assert {"job_postings", "user_job_states"} <= tables
    assert rls == {
        "job_postings": (True, True),
        "user_job_states": (True, True),
    }
    assert policies == {
        ("job_postings_public_read", "SELECT"),
        ("job_postings_owner_ingest", "ALL"),
        ("user_job_states_self", "ALL"),
    }
    assert await _function_state(url) is not None
