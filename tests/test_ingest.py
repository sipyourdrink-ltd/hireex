from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from core.checkpoint import IngestCheckpoint
from sqlalchemy import select, text

from app.db import session_scope
from app.services.ingest import IngestFailure, IngestResult, IngestRun, IngestService, _normalize
from app.settings_store import SettingsPatch, SettingsStore, WorkspacePreferences
from app.tables.jobs import JobPostingRow
from domain.dedup import SemanticMatcher, SemanticOutcome, cosine_similarity, validate_embedding
from domain.jobs import JobPosting, dedup_key, normalize_posting
from domain.posting_fields import extract_fields, posting_fields_text
from domain.sources.base import RawPosting, SourceFailureInfo
from test_identity_db import _app_role_session, _create_user, _sqlstate
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_job_persistence import jobs_database as jobs_database

NOW = datetime(2026, 12, 8, 9, tzinfo=UTC)
COLLECTED = datetime(2026, 12, 8, 8, tzinfo=UTC)


@pytest.mark.parametrize(
    "payload",
    [b"\xff", b"null", b"[]", b'{"done":null}', b'{"done":42}', b'{"done":"bad"}'],
)
def test_checkpoint_recovers_from_invalid_bytes_or_shape(tmp_path: Path, payload: bytes) -> None:
    path = tmp_path / "checkpoint.json"
    path.write_bytes(payload)
    checkpoint = IngestCheckpoint(path).load()
    assert checkpoint.done == set()
    assert path.read_bytes() == payload
    checkpoint.mark_done("saved", "Remote", {})
    assert IngestCheckpoint(path).load().is_done("saved", "Remote", {})


def test_checkpoint_only_accepts_string_entries_in_a_list(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.json"
    checkpoint = IngestCheckpoint(path)
    checkpoint.mark_done("saved", "Remote", {})
    key = next(iter(checkpoint.done))

    path.write_text(json.dumps({"done": {key: False}}), encoding="utf-8")
    assert not IngestCheckpoint(path).load().is_done("saved", "Remote", {})

    path.write_text(json.dumps({"done": [key, None, 42, {}]}), encoding="utf-8")
    assert IngestCheckpoint(path).load().done == {key}


def test_checkpoint_failed_publish_does_not_mark_or_leak_into_next_save(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.json"
    checkpoint = IngestCheckpoint(path)
    path.mkdir()  # A directory prevents replacement after the temporary write.
    with pytest.raises(OSError):
        checkpoint.mark_done("failed", "Remote", {})
    assert not checkpoint.is_done("failed", "Remote", {})
    assert list(tmp_path.iterdir()) == [path]

    path.rmdir()
    checkpoint.mark_done("other", "Remote", {})
    reloaded = IngestCheckpoint(path).load()
    assert reloaded.is_done("other", "Remote", {})
    assert not reloaded.is_done("failed", "Remote", {})


def test_checkpoint_does_not_reuse_another_writers_temp_file(tmp_path: Path) -> None:
    path = tmp_path / "checkpoint.json"
    sibling = tmp_path / "checkpoint.json.tmp"
    sibling.write_bytes(b"another writer")
    IngestCheckpoint(path).mark_done("saved", "Remote", {})
    assert IngestCheckpoint(path).load().is_done("saved", "Remote", {})
    assert sibling.read_bytes() == b"another writer"


def _raw(
    *,
    source: str = "greenhouse",
    source_job_id: str | None = "syn-1",
    company: str = "Acme Synthetic Systems",
    title: str = "Senior Backend Engineer",
    url: str = "https://boards.example.test/acme-synthetic/jobs/1",
    description: str = "Design and operate synthetic backend services for a fictional product.",
    work_type: str | None = "remote",
    **overrides: Any,
) -> RawPosting:
    values: dict[str, Any] = {
        "source": source,
        "source_job_id": source_job_id,
        "url": url,
        "title": title,
        "company": company,
        "location": "Remote - Synthetic",
        "work_type": work_type,
        "salary_min": Decimal("120000"),
        "salary_max": Decimal("160000"),
        "salary_currency": "USD",
        "salary_period": "year",
        "keywords": ("Python", "PostgreSQL"),
        "description": description,
        "attribution": f"Synthetic {source} feed",
        "posted_at": datetime(2026, 11, 20, 9, tzinfo=UTC),
        "collected_at": COLLECTED,
    }
    values.update(overrides)
    return RawPosting(**values)


def test_greenhouse_escaped_markup_preserves_individual_requirement_quotes() -> None:
    body = (
        "&lt;p&gt;About our team &amp;amp; the role&lt;/p&gt;"
        "&lt;ul&gt;&lt;li&gt;You have strong\n &lt;b&gt;backend&lt;/b&gt; experience.&lt;/li&gt;"
        "&lt;li&gt;Experience with Go and distributed systems.&lt;/li&gt;&lt;/ul&gt;"
        "&lt;p&gt;If you have a preferred name, enter it on the form.&lt;/p&gt;"
        "&lt;style&gt;hidden&lt;/style&gt;&lt;script&gt;ignored&lt;/script&gt;"
    )
    posting = _normalize(_raw(description=body), IngestRun(NOW))
    lines = [
        "About our team & the role",
        "You have strong backend experience.",
        "Experience with Go and distributed systems.",
        "If you have a preferred name, enter it on the form.",
    ]
    assert posting.description.splitlines() == lines
    fields = extract_fields(posting)["requirements"]
    assert fields.value == lines[1:3]
    assert [item.quote for item in fields.evidence] == lines[1:3]
    text = posting_fields_text(posting)
    assert all(text[item.start : item.end] == item.quote for item in fields.evidence)


@pytest.mark.parametrize(
    "value",
    [
        "Keep A &amp; B and x &lt; 10 literal in this plain job description.",
        "&lt;p&gt; is the opening paragraph tag in basic HTML.",
        "Use &lt;T&gt; when writing generic code in this job.",
        "Teach new colleagues how &lt;p&gt; and &lt;/p&gt; tags work.",
    ],
)
def test_greenhouse_plain_descriptions_keep_literal_entities(value: str) -> None:
    assert _normalize(_raw(description=value), IngestRun(NOW)).description == value


def test_greenhouse_inline_heading_and_form_instructions_are_not_job_requirements() -> None:
    value = (
        "&lt;strong&gt;About the role&lt;/strong&gt;"
        "&lt;p&gt;Experience with Go is required. If you have a preferred name, "
        "enter it on the required form.&lt;/p&gt;"
        "&lt;p&gt;You have experience with remote teams.&lt;/p&gt;"
    )
    posting = _normalize(_raw(description=value), IngestRun(NOW))
    assert posting.description.startswith("About the role\n")
    assert "preferred name" in posting.description
    req = extract_fields(posting)["requirements"]
    assert req.value == [
        "Experience with Go is required.",
        "You have experience with remote teams.",
    ]
    text = posting_fields_text(posting)
    assert [text[e.start : e.end] for e in req.evidence] == req.value


def test_other_feeds_keep_literal_markup_examples() -> None:
    example = "The guide shows &lt;p&gt; and &lt;/p&gt; in a plain example."
    posting = _normalize(_raw(source="lever", description=example), IngestRun(NOW))
    assert posting.description == example


def test_native_html_keeps_escaped_code_as_text() -> None:
    value = "<p>Explain &lt;T&gt; syntax and a &lt; b in a technical interview.</p>"
    assert _normalize(_raw(description=value), IngestRun(NOW)).description == (
        "Explain <T> syntax and a < b in a technical interview."
    )


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    return dot / (left_norm * right_norm)


class _FakeEmbedder:
    """Deterministic vectors keyed by title; no model and no network."""

    def __init__(self, vectors: dict[str, tuple[float, ...]]) -> None:
        self._vectors = vectors

    async def embed(self, posting: JobPosting) -> Sequence[float]:
        return self._vectors[posting.title]


async def _rows() -> list[JobPostingRow]:
    async with session_scope() as session:
        return list((await session.scalars(select(JobPostingRow))).all())


def _ids(result: IngestResult) -> dict[str, UUID]:
    return {item.dedup_key: item.posting_id for item in result.postings}


def _semantic(result: IngestResult, dedup: str) -> SemanticOutcome:
    return next(item.semantic for item in result.postings if item.dedup_key == dedup)


async def _seed_settings(
    store: SettingsStore, user_id: UUID, patch: SettingsPatch
) -> None:
    await store.update(user_id, patch)


async def test_ingest_is_idempotent_and_isolates_failures(
    jobs_database: str, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "users")
    first_user = await _create_user()
    second_user = await _create_user()

    base = _raw()
    changed_description = _raw(
        source_job_id="syn-2",
        url="https://boards.example.test/acme-synthetic/jobs/2",
        title="Staff Backend Engineer",
        description="Maintain synthetic backend services and their on-call rotation.",
    )
    missing_work_type = _raw(
        source="remoteok",
        source_job_id=None,
        url="https://remoteok.com/remote-jobs/synthetic-42",
        title="Platform Engineer (Synthetic)",
        company="Globex Synthetic",
        work_type=None,
    )
    invalid = _raw(
        source="lever",
        source_job_id="bad-url",
        url="javascript:alert(1)",
        company="Initech Synthetic",
    )
    run = IngestRun(
        observed_at=NOW,
        failures=(SourceFailureInfo("ashby", "request failed", False),),
    )

    service = IngestService(settings=store)
    first = await service.ingest(first_user, (base, changed_description, missing_work_type), run)
    assert isinstance(first, IngestResult)
    assert len(first.postings) == 3
    assert first.invalid == 0
    assert first.failures == (IngestFailure("ashby", "request failed"),)
    base_key = dedup_key(normalize_posting(_posting_payload(base)))
    assert base_key in _ids(first)

    stored = await _rows()
    assert len(stored) == 3
    canonical = next(row for row in stored if row.dedup_key == base_key)
    missing = next(row for row in stored if row.company == "Globex Synthetic")
    assert missing.work_type is None
    assert canonical.first_seen_at == COLLECTED
    assert canonical.last_seen_at == max(COLLECTED, NOW)

    again = await service.ingest(first_user, (base, changed_description, missing_work_type), run)
    assert _ids(again) == _ids(first)
    assert len(await _rows()) == 3

    isolation = await service.ingest(second_user, (base, invalid), run)
    assert isolation.invalid == 1
    assert len(isolation.postings) == 1
    assert _ids(isolation)[base_key] == _ids(first)[base_key]
    assert {failure.source for failure in isolation.failures} == {"ashby", "lever"}
    assert any(
        failure.reason == "invalid posting" and failure.source == "lever"
        for failure in isolation.failures
    )
    assert "javascript" not in repr(isolation.failures)
    assert len(await _rows()) == 3

    two_users = await _rows()
    assert isinstance(two_users[0].id, UUID)

    with pytest.raises(ValueError):
        SemanticMatcher(embedder=_FakeEmbedder({}), threshold=0.96)

    vectors = {
        "Senior Backend Engineer": (1.0, 0.0, 0.0),
        "Principal Backend Engineer": (0.995, 0.099875, 0.0),
        "Frontend Engineer": (0.8, 0.6, 0.0),
    }
    near_a = _raw(source_job_id="sem-1", title="Senior Backend Engineer")
    near_b = _raw(
        source_job_id="sem-2",
        title="Principal Backend Engineer",
        url="https://boards.example.test/acme-synthetic/jobs/2",
    )
    below = _raw(
        source_job_id="sem-3",
        title="Frontend Engineer",
        url="https://boards.example.test/acme-synthetic/jobs/3",
    )
    semantic_service = IngestService(
        settings=store, semantic=SemanticMatcher(embedder=_FakeEmbedder(vectors))
    )
    semantic_result = await semantic_service.ingest(
        first_user, (near_a, near_b, below), IngestRun(observed_at=NOW)
    )
    a_id = dedup_key(normalize_posting(_posting_payload(near_a)))
    b_id = dedup_key(normalize_posting(_posting_payload(near_b)))
    c_id = dedup_key(normalize_posting(_posting_payload(below)))

    outcome_a = _semantic(semantic_result, a_id)
    outcome_b = _semantic(semantic_result, b_id)
    outcome_c = _semantic(semantic_result, c_id)
    assert outcome_a.outcome == "not_linked"
    assert outcome_b.outcome == "duplicate"
    assert outcome_b.posting_id == _ids(semantic_result)[a_id]
    assert outcome_b.similarity is not None and outcome_b.similarity >= 0.97
    assert outcome_c.outcome == "below_threshold"
    assert outcome_c.posting_id is None
    assert outcome_c.similarity is not None and outcome_c.similarity < 0.97
    assert semantic_result.linked == 1

    async with _app_role_session(jobs_database) as session:
        links = (
            await session.execute(
                text(
                    "SELECT posting_id, duplicate_of, similarity "
                    "FROM job_duplicate_links"
                )
            )
        ).all()
    assert len(links) == 1
    assert links[0][0] == _ids(semantic_result)[b_id]
    assert links[0][1] == _ids(semantic_result)[a_id]

    repeat_semantic = await semantic_service.ingest(
        first_user, (near_a, near_b, below), IngestRun(observed_at=NOW)
    )
    assert repeat_semantic.linked == 1
    async with _app_role_session(jobs_database) as session:
        assert (
            await session.scalar(text("SELECT count(*) FROM job_duplicate_links"))
        ) == 1

    no_semantic = await service.ingest(
        second_user, (near_a,), IngestRun(observed_at=NOW)
    )
    assert _semantic(no_semantic, a_id).outcome == "not_configured"

    await _seed_settings(
        store,
        first_user,
        SettingsPatch(
            followed_companies=["Acme Synthetic Systems", "Globex Synthetic", "Initech"],
            followed_keywords=["python", "postgresql", "fastapi", "remote", "backend"],
            blocked_companies=["Acme Synthetic Systems"],
        ),
    )
    preferences = WorkspacePreferences.from_settings(await store.get(first_user))
    query = preferences.query
    assert len(query.companies) == 3
    assert len(query.keywords) == 5
    assert not hasattr(preferences, "subscription")
    assert not hasattr(preferences, "feed")
    assert set(preferences.model_dump()) == {
        "followed_companies",
        "followed_keywords",
        "blocked_companies",
        "dedup_threshold",
    }

    blocked = await service.ingest(
        first_user, (base, missing_work_type), IngestRun(observed_at=NOW)
    )
    unblocked = await service.ingest(
        second_user, (base, missing_work_type), IngestRun(observed_at=NOW)
    )
    acme_key = dedup_key(normalize_posting(_posting_payload(base)))
    globex_key = dedup_key(normalize_posting(_posting_payload(missing_work_type)))
    assert next(item.visible for item in blocked.postings if item.dedup_key == acme_key) is False
    assert next(item.visible for item in blocked.postings if item.dedup_key == globex_key) is True
    assert all(item.visible for item in unblocked.postings)
    assert {row.dedup_key for row in await _rows()} >= {acme_key, globex_key}


def _posting_payload(raw: RawPosting) -> dict[str, object]:
    return {
        "source": raw.source,
        "source_job_id": raw.source_job_id,
        "url": raw.url,
        "title": raw.title,
        "company": raw.company,
        "location": raw.location,
        "work_type": raw.work_type,
        "salary_min": raw.salary_min,
        "salary_max": raw.salary_max,
        "salary_currency": raw.salary_currency,
        "salary_period": raw.salary_period,
        "keywords": list(raw.keywords),
        "description": raw.description,
        "attribution": raw.attribution,
        "posted_at": raw.posted_at,
        "collected_at": raw.collected_at,
        "first_seen_at": raw.collected_at,
        "last_seen_at": raw.collected_at,
    }


async def test_ingest_migration_restores_nullable_work_type_and_links(
    jobs_database: str,
) -> None:
    url = jobs_database

    async def state() -> tuple[str | None, str | None, set[str], bool]:
        async with session_scope() as session:
            revision = await session.scalar(text("SELECT version_num FROM alembic_version"))
            nullable = await session.scalar(
                text(
                    "SELECT is_nullable FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'job_postings' "
                    "AND column_name = 'work_type'"
                )
            )
            tables = set(
                (
                    await session.execute(
                        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                    )
                ).scalars()
            )
            link_is_definer = bool(
                await session.scalar(
                    text(
                        "SELECT prosecdef FROM pg_proc WHERE proname = 'link_job_duplicate'"
                    )
                )
            )
        return revision, nullable, tables, link_is_definer

    revision, nullable, tables, definer = await state()
    assert revision == "0027_jobicy_status"
    assert nullable == "YES"
    assert "job_duplicate_links" in tables
    assert definer is True

    await asyncio.to_thread(_downgrade, url, "0005_jobs")
    revision, nullable, tables, definer = await state()
    assert revision == "0005_jobs"
    assert nullable == "NO"
    assert "job_duplicate_links" not in tables
    assert definer is False

    await asyncio.to_thread(_upgrade, url)
    revision, nullable, tables, definer = await state()
    assert revision == "0027_jobicy_status"
    assert nullable == "YES"
    assert "job_duplicate_links" in tables
    assert definer is True


async def test_duplicate_link_boundary_is_narrow_and_idempotent(
    jobs_database: str, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "users")
    user_id = await _create_user()
    first = _raw(source_job_id="link-1", title="Synthetic Link Source")
    second = _raw(
        source_job_id="link-2",
        title="Synthetic Link Copy",
        url="https://boards.example.test/acme-synthetic/jobs/link-2",
    )
    third = _raw(
        source_job_id="link-3",
        title="Synthetic Link Candidate",
        url="https://boards.example.test/acme-synthetic/jobs/link-3",
    )
    result = await IngestService(settings=store).ingest(
        user_id, (first, second, third), IngestRun(observed_at=NOW)
    )
    ids = {item.dedup_key: item.posting_id for item in result.postings}
    source_id = dedup_key(normalize_posting(_posting_payload(first)))
    copy_id = dedup_key(normalize_posting(_posting_payload(second)))
    third_id = dedup_key(normalize_posting(_posting_payload(third)))

    async with _app_role_session(jobs_database) as session:
        with pytest.raises(Exception) as direct_insert:
            await session.execute(
                text(
                    "INSERT INTO job_duplicate_links (posting_id, duplicate_of, similarity) "
                    "VALUES (:posting_id, :duplicate_of, 0.99)"
                ),
                {"posting_id": ids[copy_id], "duplicate_of": ids[source_id]},
            )
        assert _sqlstate(direct_insert.value) == "42501"

    async with _app_role_session(jobs_database, user_id) as session:
        with pytest.raises(Exception) as low_similarity:
            await session.execute(
                text("SELECT public.link_job_duplicate(:a, :b, 0.96)"),
                {"a": ids[copy_id], "b": ids[source_id]},
            )
        assert _sqlstate(low_similarity.value) == "22023"

    async with _app_role_session(jobs_database, user_id) as session:
        with pytest.raises(Exception) as self_link:
            await session.execute(
                text("SELECT public.link_job_duplicate(:a, :a, 0.99)"),
                {"a": ids[copy_id]},
            )
        assert _sqlstate(self_link.value) == "22023"

    async with _app_role_session(jobs_database, user_id) as session:
        created = await session.scalar(
            text("SELECT public.link_job_duplicate(:a, :b, 0.99)"),
            {"a": ids[copy_id], "b": ids[source_id]},
        )
        repeated = await session.scalar(
            text("SELECT public.link_job_duplicate(:a, :b, 0.995)"),
            {"a": ids[copy_id], "b": ids[source_id]},
        )
        assert created is True
        assert repeated is False
        assert (
            await session.scalar(text("SELECT count(*) FROM job_duplicate_links"))
        ) == 1
        assert await session.scalar(
            text("SELECT similarity FROM job_duplicate_links WHERE posting_id = :a"),
            {"a": ids[copy_id]},
        ) == Decimal("0.9950")

    async with _app_role_session(jobs_database, user_id) as session:
        worse_target = await session.scalar(
            text("SELECT public.link_job_duplicate(:a, :c, 0.98)"),
            {"a": ids[copy_id], "c": ids[third_id]},
        )
        assert worse_target is False
        assert (
            await session.scalar(
                text("SELECT duplicate_of FROM job_duplicate_links WHERE posting_id = :a"),
                {"a": ids[copy_id]},
            )
        ) == ids[source_id]
        assert await session.scalar(
            text("SELECT similarity FROM job_duplicate_links WHERE posting_id = :a"),
            {"a": ids[copy_id]},
        ) == Decimal("0.9950")

    async with _app_role_session(jobs_database, user_id) as session:
        better_target = await session.scalar(
            text("SELECT public.link_job_duplicate(:a, :c, 0.999)"),
            {"a": ids[copy_id], "c": ids[third_id]},
        )
        assert better_target is True
        assert (
            await session.scalar(
                text("SELECT duplicate_of FROM job_duplicate_links WHERE posting_id = :a"),
                {"a": ids[copy_id]},
            )
        ) == ids[third_id]
        assert await session.scalar(
            text("SELECT similarity FROM job_duplicate_links WHERE posting_id = :a"),
            {"a": ids[copy_id]},
        ) == Decimal("0.9990")
        assert (
            await session.scalar(
                text("SELECT public.link_job_duplicate(:a, :c, 0.999)"),
                {"a": ids[copy_id], "c": ids[third_id]},
            )
        ) is False
        assert (
            await session.scalar(text("SELECT count(*) FROM job_duplicate_links"))
        ) == 1


def _downgrade(url: str, revision: str) -> None:
    from alembic import command
    from alembic.config import Config

    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[1] / "migrations")
    )
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.downgrade(config, revision)


def _upgrade(url: str) -> None:
    from alembic import command
    from alembic.config import Config

    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[1] / "migrations")
    )
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, "head")


async def test_newer_sparse_work_type_preserves_known_mode(
    jobs_database: str, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "users")
    user_id = await _create_user()
    service = IngestService(settings=store)

    hybrid = _raw(source_job_id="wt-1", work_type="hybrid")
    await service.ingest(user_id, (hybrid,), IngestRun(observed_at=NOW))

    sparse = _raw(
        source_job_id="wt-1",
        work_type=None,
        collected_at=datetime(2026, 12, 8, 9, 30, tzinfo=UTC),
    )
    await service.ingest(
        user_id,
        (sparse,),
        IngestRun(observed_at=datetime(2026, 12, 8, 10, tzinfo=UTC)),
    )
    known = next(row for row in await _rows() if row.source_job_id == "wt-1")
    assert known.work_type == "hybrid"
    assert known.collected_at == datetime(2026, 12, 8, 9, 30, tzinfo=UTC)

    absent = _raw(source_job_id="wt-2", work_type=None)
    absent_sparse = _raw(
        source_job_id="wt-2",
        work_type=None,
        collected_at=datetime(2026, 12, 8, 9, 45, tzinfo=UTC),
    )
    await service.ingest(user_id, (absent, absent_sparse), IngestRun(observed_at=NOW))
    still_absent = next(row for row in await _rows() if row.source_job_id == "wt-2")
    assert still_absent.work_type is None


async def test_null_work_type_downgrade_fails_honestly_then_recovers(
    jobs_database: str, tmp_path: Path
) -> None:
    url = jobs_database
    store = SettingsStore(tmp_path / "users")
    user_id = await _create_user()
    service = IngestService(settings=store)

    first = _raw(source_job_id="dg-1", work_type="remote")
    second = _raw(
        source_job_id="dg-2",
        url="https://boards.example.test/acme-synthetic/jobs/dg-2",
        work_type="hybrid",
    )
    result = await service.ingest(user_id, (first, second), IngestRun(observed_at=NOW))
    ids = {item.dedup_key: item.posting_id for item in result.postings}
    link_key = dedup_key(normalize_posting(_posting_payload(first)))
    other_key = dedup_key(normalize_posting(_posting_payload(second)))
    async with _app_role_session(jobs_database, user_id) as session:
        assert await session.scalar(
            text("SELECT public.link_job_duplicate(:a, :b, 0.99)"),
            {"a": ids[link_key], "b": ids[other_key]},
        )

    unknown = _raw(
        source_job_id="dg-3",
        url="https://boards.example.test/acme-synthetic/jobs/dg-3",
        work_type=None,
    )
    await service.ingest(user_id, (unknown,), IngestRun(observed_at=NOW))

    with pytest.raises(Exception) as failure:
        await asyncio.to_thread(_downgrade, url, "0005_jobs")
    message = str(failure.value).lower()
    assert "work_type" in message
    assert "not-null" in message or "not null" in message

    async with session_scope() as session:
        revision = await session.scalar(text("SELECT version_num FROM alembic_version"))
        links = await session.scalar(text("SELECT count(*) FROM job_duplicate_links"))
    assert revision == "0027_jobicy_status"
    assert links == 1

    async with session_scope() as session:
        await session.execute(
            text("DELETE FROM job_postings WHERE work_type IS NULL")
        )

    await asyncio.to_thread(_downgrade, url, "0005_jobs")
    async with session_scope() as session:
        assert (
            await session.scalar(text("SELECT version_num FROM alembic_version"))
        ) == "0005_jobs"

    await asyncio.to_thread(_upgrade, url)
    async with session_scope() as session:
        assert (
            await session.scalar(text("SELECT version_num FROM alembic_version"))
        ) == "0027_jobicy_status"
    async with _app_role_session(jobs_database, user_id) as session:
        assert await session.scalar(
            text("SELECT public.link_job_duplicate(:a, :b, 0.995)"),
            {"a": ids[link_key], "b": ids[other_key]},
        ) is True
        assert (
            await session.scalar(text("SELECT count(*) FROM job_duplicate_links"))
        ) == 1
        assert await session.scalar(
            text("SELECT has_function_privilege(current_user, :function, 'EXECUTE')"),
            {"function": "public.link_job_duplicate(uuid, uuid, numeric)"},
        ) is True


async def test_wrong_dimension_embeddings_do_not_block_persistence(
    jobs_database: str, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "users")
    user_id = await _create_user()
    vectors = {
        "Senior Backend Engineer": (1.0, 0.0, 0.0),
        "Principal Backend Engineer": (1.0, 0.0),
    }
    service = IngestService(
        settings=store, semantic=SemanticMatcher(embedder=_FakeEmbedder(vectors))
    )
    first = _raw(source_job_id="dim-1", title="Senior Backend Engineer")
    second = _raw(
        source_job_id="dim-2",
        title="Principal Backend Engineer",
        url="https://boards.example.test/acme-synthetic/jobs/dim-2",
    )
    result = await service.ingest(user_id, (first, second), IngestRun(observed_at=NOW))

    second_key = dedup_key(normalize_posting(_posting_payload(second)))
    assert len(result.postings) == 2
    assert _semantic(result, second_key).outcome == "unavailable"
    assert any(
        failure.source == "greenhouse" and "semantic" in failure.reason
        for failure in result.failures
    )
    assert len(await _rows()) == 2


async def test_zero_vector_embedding_does_not_block_persistence(
    jobs_database: str, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "users")
    user_id = await _create_user()
    vectors = {
        "Senior Backend Engineer": (1.0, 0.0),
        "Principal Backend Engineer": (0.0, 0.0),
    }
    service = IngestService(
        settings=store, semantic=SemanticMatcher(embedder=_FakeEmbedder(vectors))
    )
    first = _raw(source_job_id="zero-1", title="Senior Backend Engineer")
    second = _raw(
        source_job_id="zero-2",
        title="Principal Backend Engineer",
        url="https://boards.example.test/acme-synthetic/jobs/zero-2",
    )
    result = await service.ingest(user_id, (first, second), IngestRun(observed_at=NOW))

    second_key = dedup_key(normalize_posting(_posting_payload(second)))
    assert len(result.postings) == 2
    assert _semantic(result, second_key).outcome == "unavailable"
    assert any("semantic" in failure.reason for failure in result.failures)
    assert len(await _rows()) == 2


async def test_link_failure_is_contained_without_rolling_back_rows(
    jobs_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.services.ingest as ingest_module

    async def failing_link(session: object, *args: object, **kwargs: object) -> bool:
        await session.execute(text("SELECT 1 / 0"))  # type: ignore[attr-defined]
        return False

    monkeypatch.setattr(ingest_module, "link_duplicate", failing_link)
    store = SettingsStore(tmp_path / "users")
    user_id = await _create_user()
    vectors = {
        "Senior Backend Engineer": (1.0, 0.0),
        "Principal Backend Engineer": (0.995, 0.099875),
    }
    service = IngestService(
        settings=store, semantic=SemanticMatcher(embedder=_FakeEmbedder(vectors))
    )
    first = _raw(source_job_id="link-fail-1", title="Senior Backend Engineer")
    second = _raw(
        source_job_id="link-fail-2",
        title="Principal Backend Engineer",
        url="https://boards.example.test/acme-synthetic/jobs/link-fail-2",
    )
    result = await service.ingest(user_id, (first, second), IngestRun(observed_at=NOW))

    second_key = dedup_key(normalize_posting(_posting_payload(second)))
    assert len(result.postings) == 2
    assert _semantic(result, second_key).outcome == "unavailable"
    assert result.linked == 0
    assert any("semantic" in failure.reason for failure in result.failures)
    assert len(await _rows()) == 2


@pytest.mark.parametrize(
    ("malformed", "good"),
    [
        ((0.0, 0.0), (1.0, 0.0)),
        ((math.nan, 0.0), (1.0, 0.0)),
    ],
    ids=["zero", "nan"],
)
async def test_malformed_first_embedding_does_not_poison_later_pair(
    jobs_database: str,
    tmp_path: Path,
    malformed: tuple[float, ...],
    good: tuple[float, ...],
) -> None:
    store = SettingsStore(tmp_path / "users")
    user_id = await _create_user()
    vectors = {
        "Malformed First Role": malformed,
        "Later Source Role": good,
        "Later Copy Role": good,
    }
    service = IngestService(
        settings=store, semantic=SemanticMatcher(embedder=_FakeEmbedder(vectors))
    )
    first = _raw(source_job_id="mal-1", title="Malformed First Role")
    second = _raw(
        source_job_id="mal-2",
        title="Later Source Role",
        url="https://boards.example.test/acme-synthetic/jobs/mal-2",
    )
    third = _raw(
        source_job_id="mal-3",
        title="Later Copy Role",
        url="https://boards.example.test/acme-synthetic/jobs/mal-3",
    )
    result = await service.ingest(user_id, (first, second, third), IngestRun(observed_at=NOW))

    first_key = dedup_key(normalize_posting(_posting_payload(first)))
    second_key = dedup_key(normalize_posting(_posting_payload(second)))
    third_key = dedup_key(normalize_posting(_posting_payload(third)))
    ids = _ids(result)
    assert _semantic(result, first_key).outcome == "unavailable"
    assert _semantic(result, second_key).outcome == "not_linked"
    assert _semantic(result, third_key).outcome == "duplicate"
    assert result.linked == 1
    assert len(await _rows()) == 3
    assert any(
        failure.source == "greenhouse" and "semantic" in failure.reason
        for failure in result.failures
    )
    async with _app_role_session(jobs_database) as session:
        row = (
            await session.execute(
                text(
                    "SELECT duplicate_of FROM job_duplicate_links "
                    "WHERE posting_id = :posting_id"
                ),
                {"posting_id": ids[third_key]},
            )
        ).one()
    assert row[0] == ids[second_key]


async def test_identical_vectors_clamp_to_the_ceiling_and_link(
    jobs_database: str, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "users")
    user_id = await _create_user()
    vector = (1.0, 1.0, 1.0)
    vectors = {"Identical Source Role": vector, "Identical Copy Role": vector}
    service = IngestService(
        settings=store, semantic=SemanticMatcher(embedder=_FakeEmbedder(vectors))
    )
    first = _raw(source_job_id="same-1", title="Identical Source Role")
    second = _raw(
        source_job_id="same-2",
        title="Identical Copy Role",
        url="https://boards.example.test/acme-synthetic/jobs/same-2",
    )
    result = await service.ingest(user_id, (first, second), IngestRun(observed_at=NOW))

    second_key = dedup_key(normalize_posting(_posting_payload(second)))
    outcome = _semantic(result, second_key)
    assert outcome.outcome == "duplicate"
    assert outcome.similarity == 1.0
    assert result.linked == 1
    async with _app_role_session(jobs_database) as session:
        stored = await session.scalar(
            text("SELECT similarity FROM job_duplicate_links WHERE posting_id = :id"),
            {"id": _ids(result)[second_key]},
        )
    assert stored == Decimal("1.0000")


async def test_concurrent_duplicate_link_reports_one_actual_insert(
    jobs_database: str, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "users")
    user_id = await _create_user()
    first = _raw(source_job_id="race-1", title="Race Source Role")
    second = _raw(
        source_job_id="race-2",
        title="Race Copy Role",
        url="https://boards.example.test/acme-synthetic/jobs/race-2",
    )
    result = await IngestService(settings=store).ingest(
        user_id, (first, second), IngestRun(observed_at=NOW)
    )
    ids = _ids(result)
    source_id = dedup_key(normalize_posting(_posting_payload(first)))
    copy_id = dedup_key(normalize_posting(_posting_payload(second)))

    async def attempt() -> bool:
        async with _app_role_session(jobs_database, user_id) as session:
            return bool(
                await session.scalar(
                    text("SELECT public.link_job_duplicate(:a, :b, 0.99)"),
                    {"a": ids[copy_id], "b": ids[source_id]},
                )
            )

    results = await asyncio.gather(attempt(), attempt())
    assert sorted(results) == [False, True]
    async with _app_role_session(jobs_database, user_id) as session:
        assert (
            await session.scalar(text("SELECT count(*) FROM job_duplicate_links"))
        ) == 1


def test_migration_guard_contains_work_type_coalesce() -> None:
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "migrations" / "versions" / "0006_ingest.py"
    spec = importlib.util.spec_from_file_location("task15_migration_0006", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert "COALESCE(p_work_type, existing.work_type)" in module.UPSERT_PRESERVE_BODY
    assert "RETURNING posting_id INTO v_inserted" in module.LINK_BODY
    assert "RETURN v_inserted IS NOT NULL" in module.LINK_BODY


async def test_first_valid_embedding_sets_run_dimension(
    jobs_database: str, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "users")
    user_id = await _create_user()
    vectors = {
        "First Governance Role": (1.0, 0.0),
        "Outlier One Role": (1.0, 0.0, 0.0),
        "Outlier Two Role": (1.0, 0.0, 0.0),
        "Outlier Three Role": (1.0, 0.0, 0.0),
        "Matching Later Role": (0.995, 0.099875),
    }
    service = IngestService(
        settings=store, semantic=SemanticMatcher(embedder=_FakeEmbedder(vectors))
    )
    titles = list(vectors)
    postings = tuple(
        _raw(
            source_job_id=f"dim-{index}",
            title=title,
            url=f"https://boards.example.test/acme-synthetic/jobs/dim-{index}",
        )
        for index, title in enumerate(titles)
    )
    result = await service.ingest(user_id, postings, IngestRun(observed_at=NOW))
    ids = _ids(result)

    first_key = dedup_key(normalize_posting(_posting_payload(postings[0])))
    assert _semantic(result, first_key).outcome == "not_linked"
    for index in (1, 2, 3):
        key = dedup_key(normalize_posting(_posting_payload(postings[index])))
        assert _semantic(result, key).outcome == "unavailable"

    matching_key = dedup_key(normalize_posting(_posting_payload(postings[4])))
    matching = _semantic(result, matching_key)
    assert matching.outcome == "duplicate"
    assert matching.posting_id == ids[first_key]
    assert result.linked == 1
    assert len(await _rows()) == 5
    assert sum(
        1
        for failure in result.failures
        if failure.source == "greenhouse" and "semantic" in failure.reason
    ) == 3


async def test_overflowing_embedding_is_unavailable_and_does_not_link(
    jobs_database: str, tmp_path: Path
) -> None:
    store = SettingsStore(tmp_path / "users")
    user_id = await _create_user()
    overflow = (1e200, 1e200)
    vectors = {"Overflow Source Role": overflow, "Overflow Copy Role": overflow}
    service = IngestService(
        settings=store, semantic=SemanticMatcher(embedder=_FakeEmbedder(vectors))
    )
    first = _raw(source_job_id="overflow-1", title="Overflow Source Role")
    second = _raw(
        source_job_id="overflow-2",
        title="Overflow Copy Role",
        url="https://boards.example.test/acme-synthetic/jobs/overflow-2",
    )
    result = await service.ingest(user_id, (first, second), IngestRun(observed_at=NOW))

    first_key = dedup_key(normalize_posting(_posting_payload(first)))
    second_key = dedup_key(normalize_posting(_posting_payload(second)))
    assert _semantic(result, first_key).outcome == "unavailable"
    assert _semantic(result, second_key).outcome == "unavailable"
    assert result.linked == 0
    assert len(await _rows()) == 2
    assert sum(
        1
        for failure in result.failures
        if failure.source == "greenhouse" and "semantic" in failure.reason
    ) == 2
    async with _app_role_session(jobs_database) as session:
        assert (
            await session.scalar(text("SELECT count(*) FROM job_duplicate_links"))
        ) == 0


def test_overflow_norms_are_rejected_before_similarity() -> None:
    with pytest.raises(ValueError):
        validate_embedding((1e200, 1e200))
    with pytest.raises(ValueError):
        cosine_similarity((1e200, 1e200), (1.0, 0.0))


async def test_run_membership_upgrade_preserves_unknown_history(identity_database: str) -> None:
    from app.tables.discovery import RunPostingRow
    from domain.job_query import JobFilter, query_jobs

    owner = await _create_user()
    completed_run = text(
        "INSERT INTO discovery_runs(user_id, status) VALUES (:owner, 'completed') RETURNING id"
    )
    await asyncio.to_thread(_downgrade, identity_database, "0020_drop_billing")
    async with session_scope(user_id=owner) as session:
        legacy = await session.scalar(completed_run, {"owner": owner})
    await asyncio.to_thread(_upgrade, identity_database)
    async with session_scope(user_id=owner) as session:
        current = await session.scalar(completed_run, {"owner": owner})
        old = await query_jobs(session, user_id=owner, filter=JobFilter(), run_id=legacy)
        new = await query_jobs(session, user_id=owner, filter=JobFilter(), run_id=current)
        assert not await session.scalar(select(RunPostingRow.posting_id))
        assert old.state == "untracked" and not old.run.membership_tracked
        assert new.state == "empty" and new.run.membership_tracked


@pytest.mark.parametrize('separate', [True, False])
async def test_public_observations_keep_conflicts_by_owner(
    jobs_database: str, tmp_path: Path, separate: bool
) -> None:
    from domain.job_card import resolve
    from domain.job_query import JobFilter, query_job_detail

    owner, other = await _create_user(), await _create_user()
    async with session_scope(user_id=owner) as session:
        rid = await session.scalar(text(
            "INSERT INTO discovery_runs(user_id, status) VALUES (:owner, 'completed') RETURNING id"
        ), {"owner": owner})
    store = SettingsStore(tmp_path / "roles")
    first = _raw(location="US")
    second = _raw(location="worldwide")
    batch = IngestRun(NOW, discovery_run_id=rid)
    ingest = IngestService(store)
    items = [first] if separate else [first, second, first]
    outcome = await ingest.ingest(owner, items, batch)
    if separate:
        await ingest.ingest(owner, [second], batch)
        await ingest.ingest(owner, [second], batch)
    job = outcome.postings[0].posting_id
    await ingest.ingest(owner, [first], batch)
    async with session_scope(user_id=owner) as session:
        detail = await query_job_detail(session, user_id=owner, job_id=job, filter=JobFilter())
        assert detail is not None
        claims = [r for r in detail.observations if r.field == "hiring_region"]
        assert {r.value for r in claims} == {"US", "worldwide"} and len(claims) == 2
        card = resolve(first.url, claims, at=NOW)
        assert card["conflicts"]["hiring_region"] == ["US", "worldwide"]
        assert not card["fields"] and card["status"] == "unknown"
    async with session_scope(user_id=other) as session:
        other_detail = await query_job_detail(
            session, user_id=other, job_id=job, filter=JobFilter()
        )
        assert other_detail is not None and not other_detail.observations


async def test_unscoped_ingest_shares_exact_origin_and_keeps_qualified_facts(
    jobs_database: str, tmp_path: Path
) -> None:
    from dataclasses import replace

    from domain.job_card import resolve
    from domain.job_query import JobFilter, query_job_detail

    owner = await _create_user()
    service = IngestService(SettingsStore(tmp_path / "owners"))
    origin = "https://jobs.lever.co/acme/role-100"
    source = _raw(
        source="lever", url=origin, location="US only",
        description="Work authorization is required. Salary is EUR 100,000 per year.",
    )
    mirror = replace(source, source="remoteok", url="https://remoteok.com/jobs/acme-100",
                     original_url=origin + "?utm_source=feed", location="Remote worldwide",
                     source_lineage="https://feed.example.org/job-100")
    copy = replace(mirror, source="jobicy", url="https://jobicy.com/jobs/acme-100")
    result = await service.ingest(owner, [source, mirror, copy], IngestRun(NOW))
    for item in result.postings:
        async with session_scope(user_id=owner) as session:
            detail = await query_job_detail(
                session, user_id=owner, filter=JobFilter(), job_id=item.posting_id,
            )
        assert detail and detail.public_check and detail.public_check["canonical_url"] == origin
        card = resolve(origin, detail.observations, at=source.collected_at)
        assert card["origin_count"] == 2
        assert card["fields"]["hiring_region"] == "US only"
        assert "salary" not in card["fields"]
        assert set(card["conflicts"]["salary"]) == {
            "EUR 100,000 per year", "USD 120,000.00–160,000.00 per year",
        }
        assert card["fields"]["work_authorization"] == "Work authorization is required."
        assert card["conflicts"]["hiring_region"] == ["Remote worldwide", "US only"]


async def test_frequent_mirror_cannot_displace_employer_claim(
    jobs_database: str, tmp_path: Path
) -> None:
    from dataclasses import replace
    from datetime import timedelta

    from domain.job_query import JobFilter, query_job_detail

    owner = await _create_user()
    service = IngestService(SettingsStore(tmp_path / "owners"))
    origin = "https://jobs.lever.co/acme/role-100"
    start = datetime.now(UTC) - timedelta(hours=1)
    source = replace(
        _raw(source="lever", url=origin, location="US only"), collected_at=start
    )
    outcome = await service.ingest(owner, [source], IngestRun(start))
    mirror = replace(
        source, source="remoteok", url="https://remoteok.com/jobs/acme-100",
        original_url=origin + "?utm_source=feed", location="Remote worldwide",
        source_lineage="https://feed.example.org/job-100",
    )
    for minute in range(1, 34):
        at = start + timedelta(minutes=minute)
        await service.ingest(owner, [replace(mirror, collected_at=at)], IngestRun(at))
    async with session_scope(user_id=owner) as session:
        detail = await query_job_detail(
            session, user_id=owner, filter=JobFilter(), job_id=outcome.postings[0].posting_id
        )
    assert detail and detail.public_check
    assert detail.public_check["fields"]["hiring_region"] == "US only"
    assert detail.public_check["conflicts"]["hiring_region"] == ["Remote worldwide", "US only"]
    assert len([r for r in detail.observations if r.field == "hiring_region"]) == 2
