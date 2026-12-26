from __future__ import annotations

import asyncio
import copy
import hashlib
import importlib.util
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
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

import app.main as app_main
from app.config import Settings
from app.db import (
    Database,
    close_database,
    configure_database,
    configured_database,
    session_scope,
    set_current_user,
    upgrade_head,
)
from app.main import create_app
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
    # Migration 0005 owns the role and every grant; no out-of-band fixture grants.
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
        for value in (0, 0.0, -1, "0.001", "0.004", "0.005"):
            payload = _payload(synthetic_jobs, 0)
            payload[field] = value
            with pytest.raises((ValueError, ValidationError)):
                normalize_posting(payload)

    rounded_up = _payload(synthetic_jobs, 0)
    rounded_up["salary_min"] = "0.006"
    assert normalize_posting(rounded_up).salary_min == Decimal("0.01")


def test_salary_numeric_upper_bound(synthetic_jobs: dict[str, object]) -> None:
    boundary = _payload(synthetic_jobs, 0)
    boundary["salary_min"] = "9999999999.99"
    boundary["salary_max"] = "9999999999.99"
    parsed = normalize_posting(boundary)
    assert parsed.salary_min == Decimal("9999999999.99")
    assert parsed.salary_max == Decimal("9999999999.99")

    overflow = _payload(synthetic_jobs, 0)
    overflow["salary_max"] = "10000000000.00"
    with pytest.raises((ValueError, ValidationError)):
        normalize_posting(overflow)

    rounded_overflow = _payload(synthetic_jobs, 0)
    rounded_overflow["salary_max"] = "9999999999.995"
    with pytest.raises((ValueError, ValidationError)):
        normalize_posting(rounded_overflow)


def test_same_source_id_keeps_identity_after_title_and_company_correction(
    synthetic_jobs: dict[str, object],
) -> None:
    base = _posting(synthetic_jobs, 0)
    corrected_payload = _payload(synthetic_jobs, 0)
    corrected_payload["title"] = "Staff Backend Engineer"
    corrected_payload["company"] = "Acme Synthetic Systems Renamed"
    corrected_payload["collected_at"] = "2026-12-07T09:00:00Z"
    corrected_payload["last_seen_at"] = "2026-12-07T09:00:00Z"
    corrected = normalize_posting(corrected_payload)
    assert base.source_job_id is not None
    assert (corrected.title, corrected.company) != (base.title, base.company)

    assert dedup_key(base) == dedup_key(corrected)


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


async def test_same_source_id_correction_refreshes_without_forking(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    user_id = await _create_user()
    base = _posting(synthetic_jobs, 0)
    corrected_payload = _payload(synthetic_jobs, 0)
    corrected_payload["title"] = "Staff Backend Engineer"
    corrected_payload["company"] = "Acme Synthetic Systems Renamed"
    corrected_payload["url"] = "https://boards.example.test/acme-synthetic/jobs/1001?corrected=1"
    corrected_payload["attribution"] = "Corrected Synthetic Feed"
    corrected_payload["description"] = (
        "Corrected synthetic title and company for the same stable id."
    )
    corrected_payload["collected_at"] = "2026-12-07T09:00:00Z"
    corrected_payload["last_seen_at"] = "2026-12-07T09:00:00Z"
    corrected = normalize_posting(corrected_payload)
    assert dedup_key(base) == dedup_key(corrected)

    base_snapshot = await _upsert_snapshot(jobs_database, user_id, base)
    corrected_snapshot = await _upsert_snapshot(jobs_database, user_id, corrected)

    assert corrected_snapshot["id"] == base_snapshot["id"]
    assert corrected_snapshot["title"] == "Staff Backend Engineer"
    assert corrected_snapshot["company"] == "Acme Synthetic Systems Renamed"
    assert corrected_snapshot["description"] == corrected.description
    assert corrected_snapshot["first_seen_at"] == base_snapshot["first_seen_at"]
    assert corrected_snapshot["url"] == base_snapshot["url"]
    assert corrected_snapshot["attribution"] == base_snapshot["attribution"]
    assert corrected_snapshot["collected_at"] == datetime(2026, 12, 7, 9, tzinfo=UTC)
    assert corrected_snapshot["last_seen_at"] == datetime(2026, 12, 7, 9, tzinfo=UTC)

    async with session_scope() as session:
        rows = (await session.scalars(select(JobPostingRow))).all()
        assert len(rows) == 1


async def test_partial_newer_salary_preserves_known_bound(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    user_id = await _create_user()
    base_payload = _payload(synthetic_jobs, 0)
    base_payload["salary_min"] = 100
    base_payload["salary_max"] = 200
    base = normalize_posting(base_payload)

    partial_payload = _payload(synthetic_jobs, 0)
    partial_payload["salary_min"] = 150
    partial_payload["salary_max"] = None
    partial_payload["collected_at"] = "2026-12-07T09:00:00Z"
    partial_payload["last_seen_at"] = "2026-12-07T09:00:00Z"
    partial = normalize_posting(partial_payload)
    assert partial.salary_min == Decimal("150.00")
    assert partial.salary_max is None

    await _upsert_snapshot(jobs_database, user_id, base)
    snapshot = await _upsert_snapshot(jobs_database, user_id, partial)

    assert snapshot["salary_min"] == Decimal("150.00")
    assert snapshot["salary_max"] == Decimal("200.00")
    assert snapshot["salary_currency"] == "USD"
    assert snapshot["salary_period"] == "year"


async def test_partial_salary_unit_change_is_rejected(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    user_id = await _create_user()
    base_payload = _payload(synthetic_jobs, 0)
    base_payload["salary_min"] = 100
    base_payload["salary_max"] = 200
    base = normalize_posting(base_payload)
    base_snapshot = await _upsert_snapshot(jobs_database, user_id, base)

    cases = (
        {"salary_min": 150, "salary_max": None, "salary_currency": "GBP"},
        {
            "salary_min": 150,
            "salary_max": None,
            "salary_currency": "USD",
            "salary_period": "month",
        },
        {"salary_min": None, "salary_max": 250, "salary_currency": "GBP"},
    )
    for case in cases:
        payload = _payload(synthetic_jobs, 0)
        payload.update(case)
        payload["collected_at"] = "2026-12-07T09:00:00Z"
        payload["last_seen_at"] = "2026-12-07T09:00:00Z"
        partial = normalize_posting(payload)
        with pytest.raises(DBAPIError) as rejected:
            async with _app_role_session(jobs_database, user_id) as session:
                await upsert_posting(session, partial)
        assert _sqlstate(rejected.value) == "22023"

        async with session_scope() as session:
            row = await session.get(JobPostingRow, base_snapshot["id"])
            assert row is not None
            assert row.salary_min == base.salary_min
            assert row.salary_max == base.salary_max
            assert row.salary_currency == base.salary_currency
            assert row.salary_period == base.salary_period


async def test_partial_salary_matching_units_and_unspecified_period_merge(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    user_id = await _create_user()
    base_payload = _payload(synthetic_jobs, 0)
    base_payload["salary_min"] = 100
    base_payload["salary_max"] = 200
    base = normalize_posting(base_payload)

    partial_payload = _payload(synthetic_jobs, 0)
    partial_payload["salary_min"] = 150
    partial_payload["salary_max"] = None
    partial_payload["salary_currency"] = "USD"
    partial_payload["salary_period"] = None
    partial_payload["collected_at"] = "2026-12-07T09:00:00Z"
    partial_payload["last_seen_at"] = "2026-12-07T09:00:00Z"
    partial = normalize_posting(partial_payload)

    await _upsert_snapshot(jobs_database, user_id, base)
    snapshot = await _upsert_snapshot(jobs_database, user_id, partial)
    assert snapshot["salary_min"] == Decimal("150.00")
    assert snapshot["salary_max"] == Decimal("200.00")
    assert snapshot["salary_currency"] == "USD"
    assert snapshot["salary_period"] == "year"


async def test_complete_salary_with_unspecified_period_preserves_incumbent(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    user_id = await _create_user()
    base_payload = _payload(synthetic_jobs, 0)
    base_payload["salary_min"] = 100
    base_payload["salary_max"] = 200
    base = normalize_posting(base_payload)

    complete_payload = _payload(synthetic_jobs, 0)
    complete_payload["salary_min"] = 130
    complete_payload["salary_max"] = 170
    complete_payload["salary_currency"] = "GBP"
    complete_payload["salary_period"] = None
    complete_payload["collected_at"] = "2026-12-07T09:00:00Z"
    complete_payload["last_seen_at"] = "2026-12-07T09:00:00Z"
    complete = normalize_posting(complete_payload)

    await _upsert_snapshot(jobs_database, user_id, base)
    snapshot = await _upsert_snapshot(jobs_database, user_id, complete)
    assert snapshot["salary_min"] == Decimal("130.00")
    assert snapshot["salary_max"] == Decimal("170.00")
    assert snapshot["salary_currency"] == "GBP"
    assert snapshot["salary_period"] == "year"


async def test_impossible_merged_salary_range_is_rejected(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    user_id = await _create_user()
    base_payload = _payload(synthetic_jobs, 0)
    base_payload["salary_min"] = 100
    base_payload["salary_max"] = 200
    base = normalize_posting(base_payload)
    base_snapshot = await _upsert_snapshot(jobs_database, user_id, base)

    impossible_payload = _payload(synthetic_jobs, 0)
    impossible_payload["salary_min"] = 250
    impossible_payload["salary_max"] = None
    impossible_payload["collected_at"] = "2026-12-07T09:00:00Z"
    impossible_payload["last_seen_at"] = "2026-12-07T09:00:00Z"
    impossible = normalize_posting(impossible_payload)

    with pytest.raises(DBAPIError) as rejected:
        async with _app_role_session(jobs_database, user_id) as session:
            await upsert_posting(session, impossible)
    assert _sqlstate(rejected.value) == "23514"

    async with session_scope() as session:
        row = await session.get(JobPostingRow, base_snapshot["id"])
        assert row is not None
        assert row.salary_min == base.salary_min
        assert row.salary_max == base.salary_max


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

    for statement in (
        update(JobPostingRow)
        .where(JobPostingRow.id == posting_id)
        .values(title="Tampered by an unprivileged writer"),
        delete(JobPostingRow).where(JobPostingRow.id == posting_id),
    ):
        with pytest.raises(DBAPIError) as denied:
            async with _app_role_session(url, user_id) as session:
                await session.execute(statement)
        assert _sqlstate(denied.value) == "42501"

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

    with pytest.raises(DBAPIError) as forged_update:
        async with _app_role_session(url, user_id) as session:
            await session.execute(text("SELECT set_config('app.job_ingest', 'on', true)"))
            await session.execute(
                update(JobPostingRow)
                .where(JobPostingRow.id == posting_id)
                .values(title="Tampered after forging the old marker")
            )
    assert _sqlstate(forged_update.value) == "42501"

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
        grants = (
            await session.execute(
                text(
                    "SELECT "
                    "has_function_privilege(:role, :function, 'EXECUTE'), "
                    "has_table_privilege(:role, 'job_postings', 'SELECT'), "
                    "has_table_privilege(:role, 'job_postings', 'INSERT'), "
                    "has_table_privilege(:role, 'job_postings', 'UPDATE'), "
                    "has_table_privilege(:role, 'job_postings', 'DELETE'), "
                    "has_table_privilege(:role, 'user_job_states', 'INSERT'), "
                    "has_table_privilege(:role, 'user_job_states', 'UPDATE'), "
                    "has_table_privilege(:role, 'user_job_states', 'DELETE'), "
                    "has_table_privilege(:role, 'users', 'SELECT'), "
                    "has_table_privilege(:role, 'user_sessions', 'UPDATE'), "
                    "has_table_privilege(:role, 'user_settings', 'UPDATE'), "
                    "has_table_privilege(:role, 'user_profiles', 'UPDATE')"
                ),
                {"role": APP_ROLE, "function": UPSERT_FUNCTION},
            )
        ).one()
    assert tuple(grants) == (
        True,
        True,
        False,
        False,
        False,
        True,
        True,
        True,
        True,
        True,
        True,
        True,
    )


def test_runtime_role_is_validated() -> None:
    with pytest.raises(ValueError, match="runtime role"):
        Database(
            "postgresql+asyncpg://synthetic@127.0.0.1:1/hireex_test",
            runtime_role="hireex_app; DROP ROLE postgres",
        )


async def test_create_app_boots_with_runtime_role_and_security_definer(
    jobs_database: str,
    synthetic_jobs: dict[str, object],
    tmp_path: Path,
) -> None:
    url = jobs_database
    await close_database()
    app = create_app(
        Settings(database_url=url),
        require_web=False,
        data_dir=tmp_path / "users",
    )
    async with app.router.lifespan_context(app):
        assert app.state.readiness.ready is True
        async with configured_database().session_scope() as session:
            assert await session.scalar(text("SELECT current_user")) == APP_ROLE
            created = await upsert_posting(session, _posting(synthetic_jobs, 0))
            posting_id = created.id
            assert created.title == _posting(synthetic_jobs, 0).title

        for statement in (
            update(JobPostingRow)
            .where(JobPostingRow.id == posting_id)
            .values(title="Tampered through the runtime role"),
            delete(JobPostingRow).where(JobPostingRow.id == posting_id),
        ):
            with pytest.raises(DBAPIError) as denied:
                async with configured_database().session_scope() as session:
                    await session.execute(statement)
            assert _sqlstate(denied.value) == "42501"


async def test_caller_commit_and_rollback_are_rejected_before_sql(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    url = jobs_database
    user_a = await _create_user()
    user_b = await _create_user()
    posting = _posting(synthetic_jobs, 1)

    async with session_scope() as session:
        row = await upsert_posting(session, posting)
        posting_id = row.id
        session.add(
            UserJobStateRow(
                user_id=user_b,
                posting_id=posting_id,
                action="saved",
                archived=False,
            )
        )

    await close_database()
    configure_database(url, runtime_role=APP_ROLE)
    pending = UserJobStateRow(
        user_id=user_a,
        posting_id=posting_id,
        action="open",
        archived=False,
    )

    async with session_scope(user_id=user_a) as session:
        assert await session.scalar(text("SELECT current_user")) == APP_ROLE
        assert await session.scalar(
            text("SELECT current_setting('app.current_user_id', true)")
        ) == str(user_a)

        session.add(pending)
        with pytest.raises(RuntimeError, match="new session_scope"):
            await session.commit()
        assert pending in session.new

        with pytest.raises(RuntimeError, match="new session_scope"):
            await session.rollback()
        assert pending in session.new

        assert await session.scalar(text("SELECT current_user")) == APP_ROLE
        assert await session.scalar(
            text("SELECT current_setting('app.current_user_id', true)")
        ) == str(user_a)

        own = await session.execute(
            update(UserJobStateRow)
            .where(UserJobStateRow.user_id == user_a)
            .values(action="applied")
        )
        assert own.rowcount == 1
        cross = await session.execute(
            update(UserJobStateRow)
            .where(UserJobStateRow.user_id == user_b)
            .values(action="rejected")
        )
        assert cross.rowcount == 0

        visible = (await session.scalars(select(UserJobStateRow))).all()
        assert [(state.user_id, state.action) for state in visible] == [
            (user_a, "applied")
        ]
        assert await session.get(UserJobStateRow, (user_b, posting_id)) is None

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            states = (
                await connection.execute(
                    text(
                        "SELECT user_id, action FROM user_job_states "
                        "ORDER BY user_id"
                    )
                )
            ).all()
    finally:
        await engine.dispose()
    assert sorted((str(row[0]), row[1]) for row in states) == sorted(
        [(str(user_a), "applied"), (str(user_b), "saved")]
    )

    async with session_scope(user_id=user_b) as session:
        assert await session.scalar(text("SELECT current_user")) == APP_ROLE
        assert await session.scalar(
            text("SELECT current_setting('app.current_user_id', true)")
        ) == str(user_b)
        visible = (await session.scalars(select(UserJobStateRow))).all()
        assert [state.user_id for state in visible] == [user_b]
        own = await session.execute(
            update(UserJobStateRow)
            .where(UserJobStateRow.user_id == user_b)
            .values(action="interview")
        )
        assert own.rowcount == 1


async def test_nested_begin_fails_without_flushing_pending_owner_write(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    url = jobs_database
    user_a = await _create_user()
    user_b = await _create_user()
    posting = _posting(synthetic_jobs, 2)

    async with session_scope() as session:
        row = await upsert_posting(session, posting)
        posting_id = row.id

    await close_database()
    configure_database(url, runtime_role=APP_ROLE)
    pending = UserJobStateRow(
        user_id=user_b,
        posting_id=posting_id,
        action="saved",
        archived=False,
    )

    with pytest.raises(DBAPIError) as denied:
        async with session_scope(user_id=user_a) as session:
            session.add(pending)
            with pytest.raises(RuntimeError, match="new session_scope"):
                session.begin_nested()
            with pytest.raises(RuntimeError, match="new session_scope"):
                async with session.begin():
                    pass
            assert pending in session.new
            await session.flush()
    assert _sqlstate(denied.value) == "42501"

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            remaining = await connection.scalar(
                text(
                    "SELECT count(*) FROM user_job_states "
                    "WHERE user_id = :user_id AND posting_id = :posting_id"
                ),
                {"user_id": user_b, "posting_id": posting_id},
            )
    finally:
        await engine.dispose()
    assert remaining == 0


async def test_late_user_context_without_caller_boundaries(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    url = jobs_database
    user_a = await _create_user()
    user_b = await _create_user()
    posting = _posting(synthetic_jobs, 0)

    async with session_scope() as session:
        row = await upsert_posting(session, posting)
        posting_id = row.id
        session.add_all(
            [
                UserJobStateRow(
                    user_id=user_a,
                    posting_id=posting_id,
                    action="saved",
                    archived=False,
                ),
                UserJobStateRow(
                    user_id=user_b,
                    posting_id=posting_id,
                    action="applied",
                    archived=False,
                ),
            ]
        )

    await close_database()
    configure_database(url, runtime_role=APP_ROLE)

    async with session_scope() as session:
        await set_current_user(session, user_a)
        assert await session.scalar(text("SELECT current_user")) == APP_ROLE
        assert await session.scalar(
            text("SELECT current_setting('app.current_user_id', true)")
        ) == str(user_a)

        with pytest.raises(RuntimeError, match="new session_scope"):
            await session.commit()
        with pytest.raises(RuntimeError, match="new session_scope"):
            await session.rollback()

        assert await session.scalar(
            text("SELECT current_setting('app.current_user_id', true)")
        ) == str(user_a)
        visible_a = (await session.scalars(select(UserJobStateRow))).all()
        assert [state.user_id for state in visible_a] == [user_a]

        await set_current_user(session, user_b)
        assert await session.scalar(
            text("SELECT current_setting('app.current_user_id', true)")
        ) == str(user_b)
        visible_b = (await session.scalars(select(UserJobStateRow))).all()
        assert [state.user_id for state in visible_b] == [user_b]
        cross_update = await session.execute(
            update(UserJobStateRow)
            .where(UserJobStateRow.user_id == user_a)
            .values(action="rejected")
        )
        assert cross_update.rowcount == 0


async def test_forced_private_scope_boundary_closes_session_safely(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    url = jobs_database
    user_a = await _create_user()
    user_b = await _create_user()
    posting = _posting(synthetic_jobs, 1)

    async with session_scope() as session:
        row = await upsert_posting(session, posting)
        posting_id = row.id

    await close_database()
    configure_database(url, runtime_role=APP_ROLE)

    async with session_scope(user_id=user_a) as session:
        await session._commit_scope()
        pending = UserJobStateRow(
            user_id=user_b,
            posting_id=posting_id,
            action="saved",
            archived=False,
        )
        session.add(pending)

        with pytest.raises(RuntimeError, match="scope is closed"):
            await session.execute(text("SELECT 1"))
        with pytest.raises(RuntimeError, match="scope is closed"):
            await session.get(JobPostingRow, posting_id)
        with pytest.raises(RuntimeError, match="scope is closed"):
            await session.flush()
        with pytest.raises(RuntimeError, match="scope is closed"):
            await session.commit()
        with pytest.raises(RuntimeError, match="scope is closed"):
            await session.rollback()
        with pytest.raises(RuntimeError, match="scope is closed"):
            session.begin()
        with pytest.raises(RuntimeError, match="scope is closed"):
            session.begin_nested()
        with pytest.raises(RuntimeError, match="scope is closed"):
            await session.connection()

        assert pending in session.new

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            remaining = await connection.scalar(
                text(
                    "SELECT count(*) FROM user_job_states "
                    "WHERE user_id = :user_id AND posting_id = :posting_id"
                ),
                {"user_id": user_b, "posting_id": posting_id},
            )
    finally:
        await engine.dispose()
    assert remaining == 0


async def test_concurrent_same_dedup_key_upsert_yields_one_row(
    jobs_database: str, synthetic_jobs: dict[str, object]
) -> None:
    url = jobs_database
    posting = _posting(synthetic_jobs, 0)
    await close_database()
    configure_database(url, runtime_role=APP_ROLE)

    async def upsert_once() -> object:
        async with session_scope() as session:
            row = await upsert_posting(session, posting)
            return row.id

    first_id, second_id = await asyncio.gather(upsert_once(), upsert_once())
    assert first_id == second_id

    async with session_scope() as session:
        rows = (await session.scalars(select(JobPostingRow))).all()
        assert len(rows) == 1
        assert rows[0].id == first_id


def _migration_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "task13_migration_0005",
        PROJECT_ROOT / "migrations" / "versions" / "0005_jobs.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _prepare_role_test_roles(url: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    """
                    DO $$
                    BEGIN
                        IF NOT EXISTS (
                            SELECT 1 FROM pg_roles
                            WHERE rolname = 'hireex_task13_member_owner'
                        ) THEN
                            CREATE ROLE hireex_task13_member_owner NOLOGIN;
                        END IF;
                        IF NOT EXISTS (
                            SELECT 1 FROM pg_roles
                            WHERE rolname = 'hireex_task13_plain_owner'
                        ) THEN
                            CREATE ROLE hireex_task13_plain_owner NOLOGIN;
                        END IF;
                    END
                    $$;
                    """
                )
            )
            await connection.execute(
                text(f"GRANT {APP_ROLE} TO hireex_task13_member_owner")
            )
            await connection.execute(
                text(f"REVOKE {APP_ROLE} FROM hireex_task13_plain_owner")
            )
    finally:
        await engine.dispose()


async def test_preprovisioned_role_membership_succeeds_without_admin(
    jobs_database: str,
) -> None:
    module = _migration_module()
    await _prepare_role_test_roles(jobs_database)
    engine = create_async_engine(jobs_database, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SET LOCAL ROLE hireex_task13_member_owner"))
            owner = await connection.run_sync(
                lambda sync_connection: module._provision_app_role(sync_connection)
            )
            assert owner == "hireex_task13_member_owner"
            assert (
                await connection.scalar(
                    text("SELECT pg_has_role(current_user, :role, 'MEMBER')"),
                    {"role": APP_ROLE},
                )
                is True
            )
    finally:
        await engine.dispose()


async def test_missing_role_membership_fails_honestly_without_admin(
    jobs_database: str,
) -> None:
    module = _migration_module()
    await _prepare_role_test_roles(jobs_database)
    engine = create_async_engine(jobs_database, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SET LOCAL ROLE hireex_task13_plain_owner"))
            with pytest.raises(DBAPIError) as denied:
                await connection.run_sync(
                    lambda sync_connection: module._provision_app_role(sync_connection)
                )
            assert _sqlstate(denied.value) == "42501"
            await connection.rollback()
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT pg_has_role(:owner, :role, 'MEMBER')"),
                    {"owner": "hireex_task13_plain_owner", "role": APP_ROLE},
                )
                is False
            )
    finally:
        await engine.dispose()


async def test_pre_existing_superuser_or_bypassrls_app_role_is_rejected(
    jobs_database: str,
) -> None:
    module = _migration_module()
    engine = create_async_engine(jobs_database, poolclass=NullPool)
    try:
        for enable, disable in (
            (f"ALTER ROLE {APP_ROLE} SUPERUSER", f"ALTER ROLE {APP_ROLE} NOSUPERUSER"),
            (f"ALTER ROLE {APP_ROLE} BYPASSRLS", f"ALTER ROLE {APP_ROLE} NOBYPASSRLS"),
        ):
            async with engine.begin() as connection:
                await connection.execute(text(enable))
            try:
                async with engine.connect() as connection:
                    with pytest.raises(RuntimeError, match="SUPERUSER or BYPASSRLS"):
                        await connection.run_sync(
                            lambda sync_connection: module._provision_app_role(
                                sync_connection
                            )
                        )
            finally:
                async with engine.begin() as connection:
                    await connection.execute(text(disable))
    finally:
        await engine.dispose()


async def test_login_app_role_is_rejected_honestly_and_readiness_false(
    jobs_database: str,
    tmp_path: Path,
) -> None:
    url = jobs_database
    await asyncio.to_thread(_downgrade_to, url, "0004_profile_backup")
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f"ALTER ROLE {APP_ROLE} LOGIN"))

        with pytest.raises(RuntimeError, match="NOLOGIN"):
            await upgrade_head(url)

        await close_database()
        app = create_app(
            Settings(database_url=url),
            require_web=False,
            data_dir=tmp_path / "users",
        )
        async with app.router.lifespan_context(app):
            readiness = app.state.readiness
            assert readiness.ready is False
            assert readiness.migrations is False
            assert readiness.errors
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f"ALTER ROLE {APP_ROLE} NOLOGIN"))
        await engine.dispose()
        await upgrade_head(url)


async def test_readiness_false_when_role_provisioning_fails(
    jobs_database: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await close_database()

    async def failing_upgrade(database_url: str) -> None:
        raise RuntimeError("role provisioning unavailable")

    monkeypatch.setattr(app_main, "upgrade_head", failing_upgrade)
    app = create_app(
        Settings(database_url=jobs_database),
        require_web=False,
        data_dir=tmp_path / "users",
    )
    async with app.router.lifespan_context(app):
        readiness = app.state.readiness
        assert readiness.ready is False
        assert readiness.migrations is False
        assert readiness.errors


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
                        "AND c.relname IN "
                        "('job_postings', 'user_job_states', 'job_duplicate_links')"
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
                            "AND tablename IN "
                            "('job_postings', 'user_job_states', 'job_duplicate_links')"
                        )
                    )
                ).all()
            }
    finally:
        await engine.dispose()
    return revision, tables, {row[0]: (row[1], row[2]) for row in rls_rows}, policies


async def _function_state(url: str, name: str = "upsert_job_posting") -> dict[str, Any] | None:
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
                                FROM aclexplode(
                                    COALESCE(p.proacl, acldefault('f', p.proowner))
                                ) AS acl
                                WHERE acl.grantee = 0
                                  AND acl.privilege_type = 'EXECUTE'
                            ) AS public_execute
                        FROM pg_proc AS p
                        JOIN pg_namespace AS n ON n.oid = p.pronamespace
                        WHERE n.nspname = 'public'
                          AND p.proname = :name
                        """
                    ),
                    {"name": name},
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


async def _role_grants(url: str) -> tuple[bool, ...]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            row = (
                await connection.execute(
                    text(
                        "SELECT "
                        "has_function_privilege(:role, :function, 'EXECUTE'), "
                        "has_table_privilege(:role, 'job_postings', 'SELECT'), "
                        "has_table_privilege(:role, 'job_postings', 'INSERT'), "
                        "has_table_privilege(:role, 'job_postings', 'UPDATE'), "
                        "has_table_privilege(:role, 'job_postings', 'DELETE'), "
                        "has_table_privilege(:role, 'user_job_states', 'SELECT'), "
                        "has_table_privilege(:role, 'user_job_states', 'INSERT'), "
                        "has_table_privilege(:role, 'user_job_states', 'UPDATE'), "
                        "has_table_privilege(:role, 'user_job_states', 'DELETE'), "
                        "has_table_privilege(:role, 'users', 'SELECT'), "
                        "has_table_privilege(:role, 'users', 'INSERT'), "
                        "has_table_privilege(:role, 'user_sessions', 'SELECT'), "
                        "has_table_privilege(:role, 'user_sessions', 'UPDATE'), "
                        "has_table_privilege(:role, 'user_settings', 'UPDATE'), "
                        "has_table_privilege(:role, 'user_profiles', 'UPDATE')"
                    ),
                    {"role": APP_ROLE, "function": UPSERT_FUNCTION},
                )
            ).one()
    finally:
        await engine.dispose()
    return tuple(bool(value) for value in row)


LINK_FUNCTION = "public.link_job_duplicate(uuid, uuid, numeric)"


async def _link_privileges(url: str) -> tuple[bool, bool, bool]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            row = (
                await connection.execute(
                    text(
                        "SELECT "
                        "has_function_privilege(:role, :function, 'EXECUTE'), "
                        "has_table_privilege(:role, 'job_duplicate_links', 'SELECT'), "
                        "has_table_privilege(:role, 'job_duplicate_links', 'INSERT')"
                    ),
                    {"role": APP_ROLE, "function": LINK_FUNCTION},
                )
            ).one()
    finally:
        await engine.dispose()
    return tuple(bool(value) for value in row)


async def _role_exists(url: str) -> tuple[bool, bool]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            row = (
                await connection.execute(
                    text(
                        "SELECT count(*) = 1, bool_and(NOT rolcanlogin) "
                        "FROM pg_roles WHERE rolname = :role"
                    ),
                    {"role": APP_ROLE},
                )
            ).one()
    finally:
        await engine.dispose()
    return bool(row[0]), bool(row[1])


EXPECTED_ROLE_GRANTS = (
    True,
    True,
    False,
    False,
    False,
    True,
    True,
    True,
    True,
    True,
    True,
    True,
    True,
    True,
    True,
)


async def test_jobs_migration_is_reversible_and_isolated(
    jobs_database: str,
) -> None:
    url = jobs_database
    revision, tables, rls, policies = await _schema_state(url)
    assert revision == "0025_sources_closures"
    assert {"users", "user_settings", "user_profiles"} <= tables
    assert {"job_postings", "user_job_states", "job_duplicate_links"} <= tables
    assert rls == {
        "job_postings": (True, True),
        "job_duplicate_links": (True, True),
        "user_job_states": (True, True),
    }
    assert policies == {
        ("job_postings_public_read", "SELECT"),
        ("job_postings_owner_ingest", "ALL"),
        ("job_duplicate_links_public_read", "SELECT"),
        ("job_duplicate_links_owner_link", "ALL"),
        ("user_job_states_self", "ALL"),
        ("user_job_states_admin_delete", "DELETE"),
        ("user_job_states_erasure_owner", "ALL"),
    }

    function = await _function_state(url)
    assert function is not None
    assert function["security_definer"] is True
    assert function["owner"] == function["migration_owner"]
    assert function["public_execute"] == 0
    search_path = next(
        config for config in function["config"] if config.startswith("search_path=")
    )
    assert [part.strip() for part in search_path.split("=", 1)[1].split(",")] == [
        "pg_catalog",
        "public",
        "pg_temp",
    ]
    assert await _role_exists(url) == (True, True)
    assert await _role_grants(url) == EXPECTED_ROLE_GRANTS

    link_function = await _function_state(url, "link_job_duplicate")
    assert link_function is not None
    assert link_function["security_definer"] is True
    assert link_function["owner"] == link_function["migration_owner"]
    assert link_function["public_execute"] == 0
    link_search_path = next(
        config for config in link_function["config"] if config.startswith("search_path=")
    )
    assert [part.strip() for part in link_search_path.split("=", 1)[1].split(",")] == [
        "pg_catalog",
        "public",
        "pg_temp",
    ]
    assert await _link_privileges(url) == (True, True, False)

    await asyncio.to_thread(_downgrade_to, url, "0004_profile_backup")
    revision, tables, rls, policies = await _schema_state(url)
    assert revision == "0004_profile_backup"
    assert {"users", "user_settings", "user_profiles"} <= tables
    assert "job_postings" not in tables
    assert "user_job_states" not in tables
    assert rls == {}
    assert policies == set()
    assert await _function_state(url) is None
    assert await _role_exists(url) == (True, True)

    await upgrade_head(url)
    revision, tables, rls, policies = await _schema_state(url)
    assert revision == "0025_sources_closures"
    assert {"job_postings", "user_job_states", "job_duplicate_links"} <= tables
    assert rls == {
        "job_postings": (True, True),
        "job_duplicate_links": (True, True),
        "user_job_states": (True, True),
    }
    assert policies == {
        ("job_postings_public_read", "SELECT"),
        ("job_postings_owner_ingest", "ALL"),
        ("job_duplicate_links_public_read", "SELECT"),
        ("job_duplicate_links_owner_link", "ALL"),
        ("user_job_states_self", "ALL"),
        ("user_job_states_admin_delete", "DELETE"),
        ("user_job_states_erasure_owner", "ALL"),
    }
    restored = await _function_state(url)
    assert restored is not None
    assert restored["public_execute"] == 0
    assert await _role_grants(url) == EXPECTED_ROLE_GRANTS
    assert "job_duplicate_links" in tables
    restored_link = await _function_state(url, "link_job_duplicate")
    assert restored_link is not None
    assert restored_link["security_definer"] is True
    assert restored_link["owner"] == restored_link["migration_owner"]
    assert restored_link["public_execute"] == 0
    restored_search_path = next(
        config for config in restored_link["config"] if config.startswith("search_path=")
    )
    assert [part.strip() for part in restored_search_path.split("=", 1)[1].split(",")] == [
        "pg_catalog",
        "public",
        "pg_temp",
    ]
    assert await _link_privileges(url) == (True, True, False)
