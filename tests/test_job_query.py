from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.settings_store import SettingsPatch
from app.tables.identity import get_or_create_owner
from app.tables.jobs import JobPostingRow, UserJobStateRow, link_duplicate, upsert_posting
from app.tables.scoring import JobScoreRow
from domain.job_query import (
    JobFilter,
    query_digest,
    query_facets,
    query_job_detail,
    query_jobs,
    query_stats,
)
from domain.jobs import normalize_posting
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_job_persistence import jobs_database as jobs_database


def _posting(
    *,
    source: str,
    source_job_id: str | None,
    title: str,
    company: str,
    location: str | None,
    work_type: str | None,
    posted_at: datetime | None,
    collected_at: datetime,
    description: str = "Synthetic posting used only to exercise query semantics.",
) -> dict[str, Any]:
    host = "remoteok.com/remote-jobs" if source == "remoteok" else f"boards.example.test/{source}"
    return {
        "source": source,
        "source_job_id": source_job_id,
        "url": f"https://{host}/{source_job_id or uuid4().hex}",
        "title": title,
        "company": company,
        "location": location,
        "work_type": work_type,
        "salary_min": 100000,
        "salary_max": 140000,
        "salary_currency": "USD",
        "salary_period": "year",
        "keywords": ["Synthetic", "Backend"],
        "description": description,
        "attribution": f"Synthetic {source} feed",
        "posted_at": posted_at,
        "collected_at": collected_at,
        "first_seen_at": collected_at,
        "last_seen_at": collected_at,
    }


async def _seed_corpus() -> tuple[UUID, dict[str, UUID]]:
    async with session_scope() as session:
        owner = await get_or_create_owner(session)
        owner_id = owner.id
        rows = {
            "a": _posting(
                source="greenhouse",
                source_job_id="syn-100",
                title="Senior Backend Engineer 100% Remote",
                company="Acme Synthetic Systems",
                location="Remote - Synthetic",
                work_type="remote",
                posted_at=datetime(2026, 11, 20, 9, tzinfo=UTC),
                collected_at=datetime(2026, 12, 8, 9, tzinfo=UTC),
            ),
            "b": _posting(
                source="greenhouse",
                source_job_id="syn-101",
                title="Staff Backend Engineer 100X Remote",
                company="Acme Synthetic Systems",
                location="Remote - Synthetic",
                work_type="remote",
                posted_at=datetime(2026, 11, 21, 9, tzinfo=UTC),
                collected_at=datetime(2026, 12, 7, 9, tzinfo=UTC),
            ),
            "c": _posting(
                source="lever",
                source_job_id="syn-200",
                title="Data Platform Engineer",
                company="Globex Synthetic",
                location="Tel Aviv",
                work_type="hybrid",
                posted_at=datetime(2026, 11, 25, 9, tzinfo=UTC),
                collected_at=datetime(2026, 12, 6, 9, tzinfo=UTC),
            ),
            "d": _posting(
                source="lever",
                source_job_id="syn-201",
                title="Product Designer",
                company="Initech Synthetic",
                location="Haifa",
                work_type="onsite",
                posted_at=datetime(2026, 11, 1, 9, tzinfo=UTC),
                collected_at=datetime(2026, 11, 30, 9, tzinfo=UTC),
            ),
            "e": _posting(
                source="remoteok",
                source_job_id=None,
                title="ML Engineer (Synthetic)",
                company="Umbrella Synthetic",
                location=None,
                work_type=None,
                posted_at=None,
                collected_at=datetime(2026, 12, 8, 10, tzinfo=UTC),
            ),
            "f": _posting(
                source="ashby",
                source_job_id="syn-300",
                title="Engineering Manager",
                company="Acme Synthetic Systems",
                location="Remote - Synthetic",
                work_type="remote",
                posted_at=datetime(2026, 10, 1, 9, tzinfo=UTC),
                collected_at=datetime(2026, 10, 2, 9, tzinfo=UTC),
            ),
            "g": _posting(
                source="greenhouse",
                source_job_id="syn-102",
                title="Backend Engineer",
                company="Blocked Synthetic Co",
                location="London",
                work_type="onsite",
                posted_at=datetime(2026, 11, 18, 9, tzinfo=UTC),
                collected_at=datetime(2026, 12, 8, 11, tzinfo=UTC),
            ),
        }
        ids: dict[str, UUID] = {}
        for key, payload in rows.items():
            created = await upsert_posting(session, normalize_posting(payload))
            ids[key] = created.id
        session.add_all(
            [
                UserJobStateRow(
                    user_id=owner_id, posting_id=ids["a"], action="saved", archived=False
                ),
                UserJobStateRow(
                    user_id=owner_id, posting_id=ids["b"], action="applied", archived=True
                ),
                UserJobStateRow(
                    user_id=owner_id, posting_id=ids["c"], action="interview", archived=False
                ),
                UserJobStateRow(
                    user_id=owner_id, posting_id=ids["d"], action="open", archived=True
                ),
                UserJobStateRow(
                    user_id=owner_id, posting_id=ids["e"], action="skipped", archived=False
                ),
            ]
        )
    return owner_id, ids


@pytest.fixture
async def corpus(jobs_database: str) -> AsyncIterator[tuple[str, UUID, dict[str, UUID]]]:
    owner_id, ids = await _seed_corpus()
    yield jobs_database, owner_id, ids


def _expected_order(rows: list[dict[str, Any]], sort: str) -> list[UUID]:
    if sort in {"adjusted", "raw"}:
        return [row["id"] for row in sorted(rows, key=lambda row: row["id"])]
    if sort == "posted":
        return [
            row["id"]
            for row in sorted(
                rows,
                key=lambda row: (row["posted_at"] or datetime.min.replace(tzinfo=UTC), row["id"]),
                reverse=True,
            )
        ]
    return [
        row["id"]
        for row in sorted(rows, key=lambda row: (row["collected_at"], row["id"]), reverse=True)
    ]


async def _universe(owner_id: UUID) -> list[dict[str, Any]]:
    async with session_scope(user_id=owner_id) as session:
        rows = (
            await session.execute(
                select(JobPostingRow.id, JobPostingRow.collected_at, JobPostingRow.posted_at)
            )
        ).all()
    return [
        {"id": row.id, "collected_at": row.collected_at, "posted_at": row.posted_at}
        for row in rows
    ]


async def test_old_remoteok_employer_link_is_hidden_without_deleting_history(
    corpus: tuple[str, UUID, dict[str, UUID]],
) -> None:
    _, owner_id, ids = corpus
    async with session_scope(user_id=owner_id) as session:
        row = await session.get(JobPostingRow, ids["e"])
        assert row is not None
        row.url = "https://example.org/apply"
        await session.flush()
        page = await query_jobs(session, user_id=owner_id, filter=JobFilter())
        assert page.total == 6
        assert ids["e"] not in {job.id for job in page.items}
        assert await query_job_detail(
            session, user_id=owner_id, filter=JobFilter(), job_id=ids["e"]
        ) is None
        assert await session.scalar(
            select(UserJobStateRow.action).where(
                UserJobStateRow.posting_id == ids["e"], UserJobStateRow.user_id == owner_id
            )
        ) == "skipped"


async def test_every_filter_sort_and_total_is_consistent(
    corpus: tuple[str, UUID, dict[str, UUID]],
) -> None:
    _, owner_id, ids = corpus

    async def run(filter: JobFilter) -> Any:
        async with session_scope(user_id=owner_id) as session:
            return await query_jobs(session, user_id=owner_id, filter=filter)

    literal = await run(JobFilter(q="100%"))
    assert [item.id for item in literal.items] == [ids["a"]]
    assert literal.total == 1
    assert literal.items[0].title == "Senior Backend Engineer 100% Remote"

    assert (await run(JobFilter(q="100_"))).total == 0

    role = await run(JobFilter(role="backend"))
    assert {item.id for item in role.items} == {ids["a"], ids["b"], ids["g"]}

    company = await run(JobFilter(company="globex"))
    assert [item.id for item in company.items] == [ids["c"]]

    assert (await run(JobFilter(source="lever"))).total == 2
    assert [item.id for item in (await run(JobFilter(work_type="hybrid"))).items] == [ids["c"]]
    assert [item.id for item in (await run(JobFilter(location="tel aviv"))).items] == [
        ids["c"]
    ]

    posted = await run(
        JobFilter(
            posted_from=datetime(2026, 11, 15, tzinfo=UTC),
            posted_to=datetime(2026, 11, 30, 23, 59, tzinfo=UTC),
        )
    )
    assert {item.id for item in posted.items} == {ids["a"], ids["b"], ids["c"], ids["g"]}

    collected = await run(
        JobFilter(
            collected_from=datetime(2026, 12, 1, tzinfo=UTC),
            collected_to=datetime(2026, 12, 7, 23, 59, tzinfo=UTC),
        )
    )
    assert {item.id for item in collected.items} == {ids["b"], ids["c"]}

    assert [item.id for item in (await run(JobFilter(action="saved"))).items] == [ids["a"]]
    assert {item.id for item in (await run(JobFilter(archived=True))).items} == {
        ids["b"],
        ids["d"],
    }
    assert len((await run(JobFilter(archived=False))).items) == 5
    assert (await run(JobFilter(action="open", archived=False))).total == 2

    combined = await run(JobFilter(source="greenhouse", work_type="remote", archived=False))
    assert {item.id for item in combined.items} == {ids["a"]}
    assert combined.total == 1

    scored = JobFilter(min_score=60, max_score=80)
    scored_page = await run(scored)
    assert scored_page.total == 0
    assert scored_page.items == []
    assert scored_page.has_next is False
    async with session_scope(user_id=owner_id) as session:
        stats = await query_stats(session, user_id=owner_id, filter=scored)
    assert stats.total == 0
    assert stats.scored == 0
    assert stats.min_score is None
    assert stats.max_score is None
    assert stats.avg_score is None

    universe = await _universe(owner_id)
    for sort in ("adjusted", "raw", "recent", "posted"):
        page = await run(JobFilter(sort=sort, page_size=2, page=1))
        assert page.total == len(universe)
        assert page.items
        assert all(item.score is None for item in page.items)
        first_two = [item.id for item in page.items]
        assert first_two == _expected_order(universe, sort)[:2]

    adjusted = await run(JobFilter(sort="adjusted", page_size=100))
    raw = await run(JobFilter(sort="raw", page_size=100))
    assert [item.id for item in adjusted.items] == [item.id for item in raw.items]
    assert adjusted.items[-1].score is None

    recent_all = _expected_order(universe, "recent")
    page_three = await run(JobFilter(sort="recent", page_size=2, page=3))
    assert page_three.total == len(universe)
    assert page_three.page == 3
    assert page_three.page_size == 2
    assert [item.id for item in page_three.items] == recent_all[4:6]
    assert page_three.has_next is (len(universe) > 6)

    beyond = await run(JobFilter(page_size=2, page=99))
    assert beyond.items == []
    assert beyond.total == len(universe)
    assert beyond.has_next is False

    async with session_scope(user_id=owner_id) as session:
        recent_stats = await query_stats(session, user_id=owner_id, filter=JobFilter())
    assert recent_stats.total == len(recent_all)
    assert recent_stats.scored == 0


async def test_facets_and_digest_share_the_filtered_universe(
    corpus: tuple[str, UUID, dict[str, UUID]],
) -> None:
    _, owner_id, ids = corpus

    async with session_scope(user_id=owner_id) as session:
        facets = await query_facets(
            session, user_id=owner_id, filter=JobFilter(source="greenhouse")
        )
        stats = await query_stats(
            session, user_id=owner_id, filter=JobFilter(source="greenhouse")
        )
        page = await query_jobs(
            session, user_id=owner_id, filter=JobFilter(source="greenhouse", page_size=100)
        )
        everything = await query_facets(session, user_id=owner_id, filter=JobFilter())
        digest = await query_digest(session, user_id=owner_id, filter=JobFilter(), limit=10)
        lever_digest = await query_digest(
            session, user_id=owner_id, filter=JobFilter(source="lever"), limit=10
        )

    assert stats.total == page.total == 3
    assert [(entry.value, entry.count) for entry in facets.sources] == [("greenhouse", 3)]
    assert dict((entry.value, entry.count) for entry in facets.work_types) == {
        "remote": 2,
        "onsite": 1,
    }
    assert dict((entry.value, entry.count) for entry in facets.actions) == {
        "open": 1,
        "applied": 1,
        "saved": 1,
    }

    assert everything.total == 7
    assert sum(entry.count for entry in everything.sources) == 7
    assert sum(entry.count for entry in everything.locations) == 7
    assert sum(entry.count for entry in everything.actions) == 7

    universe = await _universe(owner_id)
    open_rows = [row for row in universe if row["id"] in {ids["f"], ids["g"]}]
    assert digest.total == 2
    assert [item.id for item in digest.items] == _expected_order(open_rows, "adjusted")
    assert all(item.action == "open" and item.archived is False for item in digest.items)

    assert lever_digest.total == 0
    assert lever_digest.items == []


async def test_detail_resolves_off_page_id_with_neighbours(
    corpus: tuple[str, UUID, dict[str, UUID]],
) -> None:
    _, owner_id, ids = corpus
    universe = await _universe(owner_id)
    recent = _expected_order(universe, "recent")
    target = recent[4]

    async with session_scope(user_id=owner_id) as session:
        third_page = await query_jobs(
            session,
            user_id=owner_id,
            filter=JobFilter(sort="recent", page_size=2, page=3),
        )
        detail = await query_job_detail(
            session,
            user_id=owner_id,
            filter=JobFilter(sort="recent", page_size=1, page=1),
            job_id=target,
        )
        missing = await query_job_detail(
            session, user_id=owner_id, filter=JobFilter(), job_id=uuid4()
        )
        filtered_out = await query_job_detail(
            session,
            user_id=owner_id,
            filter=JobFilter(source="lever"),
            job_id=ids["a"],
        )
        first = await query_job_detail(
            session,
            user_id=owner_id,
            filter=JobFilter(sort="recent"),
            job_id=recent[0],
        )
        last = await query_job_detail(
            session,
            user_id=owner_id,
            filter=JobFilter(sort="recent"),
            job_id=recent[-1],
        )

    assert target in [item.id for item in third_page.items]
    assert detail is not None
    assert detail.item.id == target
    assert detail.previous_id == recent[3]
    assert detail.next_id == recent[5]
    assert first is not None and first.previous_id is None
    assert first.next_id == recent[1]
    assert last is not None and last.next_id is None
    assert last.previous_id == recent[-2]
    host = "remoteok.com/remote-jobs" if detail.item.source == "remoteok" else "boards.example.test"
    assert detail.item.url.startswith(f"https://{host}/")
    assert detail.item.source in {"greenhouse", "lever", "remoteok", "ashby"}
    assert detail.item.score is None
    assert detail.item.action in {"open", "saved", "applied", "interview", "skipped"}
    assert missing is None
    assert filtered_out is None


async def test_jobs_api_validates_inputs_blocks_companies_and_deep_links(
    corpus: tuple[str, UUID, dict[str, UUID]], tmp_path: Path
) -> None:
    url, owner_id, ids = corpus
    app = create_app(
        Settings(database_url=url),
        require_web=False,
        data_dir=tmp_path / "users",
    )
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        invalid_sort = await client.get("/api/jobs", params={"sort": "sideways"})
        assert invalid_sort.status_code == 400
        assert "sort" in invalid_sort.json()["detail"]

        invalid_work = await client.get("/api/jobs", params={"work_type": "telepathy"})
        assert invalid_work.status_code == 400

        invalid_action = await client.get("/api/jobs", params={"action": "ghosted"})
        assert invalid_action.status_code == 400

        huge_page = await client.get("/api/jobs", params={"page": 10**19})
        assert huge_page.status_code == 400

        listing = await client.get("/api/jobs", params={"sort": "adjusted", "page_size": 3})
        assert listing.status_code == 200
        payload = listing.json()
        assert payload["total"] == 7
        assert payload["page"] == 1
        assert payload["page_size"] == 3
        assert payload["has_next"] is True
        assert [item["id"] for item in payload["items"]] == sorted(
            str(identifier) for identifier in ids.values()
        )[:3]

        recent = await client.get("/api/jobs", params={"page_size": 2, "page": 3})
        off_page_id = recent.json()["items"][0]["id"]
        detail = await client.get(f"/api/jobs/{off_page_id}")
        assert detail.status_code == 200
        detail_payload = detail.json()
        assert detail_payload["item"]["id"] == off_page_id
        assert detail_payload["item"]["score"] is None
        assert detail_payload["previous_id"] is not None
        assert detail_payload["next_id"] is not None

        unknown = await client.get(f"/api/jobs/{uuid4()}")
        assert unknown.status_code == 404

        facets = await client.get("/api/jobs/facets", params={"source": "greenhouse"})
        stats = await client.get("/api/jobs/stats", params={"source": "greenhouse"})
        digest = await client.get("/api/jobs/digest", params={"source": "lever"})
        assert facets.status_code == stats.status_code == digest.status_code == 200
        assert stats.json()["total"] == facets.json()["total"] == 3
        assert digest.json() == {"items": [], "total": 0}

        store = app.state.settings_store
        await store.update(
            owner_id, SettingsPatch(blocked_companies=["Acme Synthetic Systems"])
        )
        blocked = await client.get("/api/jobs", params={"page_size": 100})
        assert blocked.status_code == 200
        assert blocked.json()["total"] == 4
        assert all("Acme" not in item["company"] for item in blocked.json()["items"])

        blocked_stats = await client.get("/api/jobs/stats")
        assert blocked_stats.json()["total"] == 4

        await store.update(owner_id, SettingsPatch(blocked_companies=[]))
        unblocked = await client.get("/api/jobs", params={"page_size": 100})
        assert unblocked.json()["total"] == 7

    async with session_scope() as session:
        assert await session.scalar(select(func.count()).select_from(JobPostingRow)) == 7


def test_filter_rejects_invalid_enums_and_bounds() -> None:
    with pytest.raises(ValidationError):
        JobFilter(sort="sideways")
    with pytest.raises(ValidationError):
        JobFilter(work_type="telepathy")
    with pytest.raises(ValidationError):
        JobFilter(action="ghosted")
    with pytest.raises(ValidationError):
        JobFilter(page=0)
    with pytest.raises(ValidationError):
        JobFilter(page_size=0)
    with pytest.raises(ValidationError):
        JobFilter(page_size=101)
    from domain.job_query import MAX_PAGE

    with pytest.raises(ValidationError):
        JobFilter(page=10**19)
    assert JobFilter(page=MAX_PAGE).page == MAX_PAGE
    with pytest.raises(ValidationError):
        JobFilter(page=MAX_PAGE + 1)
    for field in ("q", "role", "company", "location"):
        with pytest.raises(ValidationError):
            JobFilter(**{field: "synthetic\x7f"})
        with pytest.raises(ValidationError):
            JobFilter(**{field: "synthetic\x85"})
    with pytest.raises(ValidationError):
        JobFilter(min_score=80, max_score=60)
    with pytest.raises(ValidationError):
        JobFilter(
            posted_from=datetime(2026, 12, 2, tzinfo=UTC),
            posted_to=datetime(2026, 12, 1, tzinfo=UTC),
        )
    default = JobFilter()
    assert default.sort == "adjusted"
    assert default.page == 1
    assert default.page_size == 20
    assert default.archived is None
    assert default.blocked_companies == ()

async def test_duplicate_link_does_not_multiply_rows_and_is_exposed(
    corpus: tuple[str, UUID, dict[str, UUID]],
) -> None:
    _, owner_id, ids = corpus
    async with session_scope() as session:
        assert await link_duplicate(session, ids["b"], ids["a"], 0.99) is True

    async with session_scope(user_id=owner_id) as session:
        page = await query_jobs(
            session, user_id=owner_id, filter=JobFilter(page_size=100)
        )
        detail = await query_job_detail(
            session, user_id=owner_id, filter=JobFilter(), job_id=ids["b"]
        )

    assert page.total == 7
    assert len({item.id for item in page.items}) == 7
    duplicate = next(item for item in page.items if item.id == ids["b"])
    assert duplicate.duplicate is not None
    assert duplicate.duplicate.duplicate_of == ids["a"]
    assert duplicate.duplicate.similarity == pytest.approx(0.99)
    assert all(item.duplicate is None for item in page.items if item.id != ids["b"])
    assert detail is not None
    assert detail.item.duplicate is not None
    assert detail.item.duplicate.duplicate_of == ids["a"]


async def test_blocked_company_normalization_covers_unicode_and_whitespace(
    jobs_database: str, tmp_path: Path
) -> None:
    async with session_scope() as session:
        owner = await get_or_create_owner(session)
        owner_id = owner.id
        for index, company in enumerate(
            ("Straße GmbH", "İstanbul Labs", "Acme Synthetic Systems")
        ):
            await upsert_posting(
                session,
                normalize_posting(
                    _posting(
                        source="greenhouse",
                        source_job_id=f"normalized-{index}",
                        title=f"Synthetic Role {index}",
                        company=company,
                        location="Remote - Synthetic",
                        work_type="remote",
                        posted_at=datetime(2026, 11, 20, 9, tzinfo=UTC),
                        collected_at=datetime(2026, 12, 8, 9, tzinfo=UTC),
                    )
                ),
            )

    app = create_app(
        Settings(database_url=jobs_database),
        require_web=False,
        data_dir=tmp_path / "users",
    )
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        store = app.state.settings_store
        await store.update(
            owner_id,
            SettingsPatch(
                blocked_companies=[
                    "Acme  Synthetic   Systems",
                    "Straße GmbH",
                    "İstanbul Labs",
                ]
            ),
        )
        blocked = await client.get("/api/jobs", params={"page_size": 100})
        stats = await client.get("/api/jobs/stats")
        digest = await client.get("/api/jobs/digest")

        assert blocked.status_code == 200
        assert blocked.json()["total"] == 0
        assert blocked.json()["items"] == []
        assert stats.json()["total"] == 0
        assert digest.json() == {"items": [], "total": 0}

        await store.update(owner_id, SettingsPatch(blocked_companies=["Straße GmbH"]))
        only_strasse = await client.get("/api/jobs", params={"page_size": 100})
        assert only_strasse.json()["total"] == 2
        assert all("Straße" not in item["company"] for item in only_strasse.json()["items"])

        await store.update(owner_id, SettingsPatch(blocked_companies=["İstanbul Labs"]))
        no_turkish = await client.get("/api/jobs", params={"page_size": 100})
        assert no_turkish.json()["total"] == 2
        assert all("İstanbul" not in item["company"] for item in no_turkish.json()["items"])

        await store.update(owner_id, SettingsPatch(blocked_companies=[]))
        restored = await client.get("/api/jobs", params={"page_size": 100})
        assert restored.json()["total"] == 3

    async with session_scope() as session:
        assert await session.scalar(select(func.count()).select_from(JobPostingRow)) == 3


async def test_facets_are_bounded_and_mark_truncation(jobs_database: str) -> None:
    from domain.job_query import MAX_FACET_VALUES

    total_locations = MAX_FACET_VALUES + 5
    async with session_scope() as session:
        owner = await get_or_create_owner(session)
        owner_id = owner.id
        for index in range(total_locations):
            await upsert_posting(
                session,
                normalize_posting(
                    _posting(
                        source="greenhouse",
                        source_job_id=f"facet-{index:03d}",
                        title=f"Synthetic Facet Role {index:03d}",
                        company="Globex Synthetic",
                        location=f"Synthetic City {index:03d}",
                        work_type="remote",
                        posted_at=datetime(2026, 11, 20, 9, tzinfo=UTC),
                        collected_at=datetime(2026, 12, 8, 9, tzinfo=UTC),
                    )
                ),
            )

    async with session_scope(user_id=owner_id) as session:
        facets = await query_facets(session, user_id=owner_id, filter=JobFilter())

    assert facets.total == total_locations
    assert len(facets.locations) == MAX_FACET_VALUES
    assert facets.truncated == ["locations"]
    assert sum(entry.count for entry in facets.locations) == MAX_FACET_VALUES
    values = [entry.value for entry in facets.locations]
    assert values == sorted(values)
    assert len(facets.sources) == 1
    assert facets.work_types[0].value == "remote"
    assert "sources" not in facets.truncated


async def test_detail_posted_nulls_last_without_window_functions(
    jobs_database: str,
) -> None:
    from sqlalchemy.dialects import postgresql

    from domain.job_query import _detail_target_statement, _neighbor_statement

    async with session_scope() as session:
        owner = await get_or_create_owner(session)
        owner_id = owner.id
        postings = {}
        for key, posted_at in (
            ("newer", datetime(2026, 11, 20, 9, tzinfo=UTC)),
            ("older", datetime(2026, 11, 10, 9, tzinfo=UTC)),
            ("null_a", None),
            ("null_b", None),
        ):
            row = await upsert_posting(
                session,
                normalize_posting(
                    _posting(
                        source="greenhouse",
                        source_job_id=f"posted-null-{key}",
                        title=f"Synthetic Posted {key}",
                        company="Globex Synthetic",
                        location="Remote - Synthetic",
                        work_type="remote",
                        posted_at=posted_at,
                        collected_at=datetime(2026, 12, 8, 9, tzinfo=UTC),
                    )
                ),
            )
            postings[key] = row.id

    null_ids = sorted([postings["null_a"], postings["null_b"]], reverse=True)
    expected = [postings["newer"], postings["older"], *null_ids]

    async with session_scope(user_id=owner_id) as session:
        for index, posting_id in enumerate(expected):
            detail = await query_job_detail(
                session,
                user_id=owner_id,
                filter=JobFilter(sort="posted"),
                job_id=posting_id,
            )
            assert detail is not None
            assert detail.previous_id == (expected[index - 1] if index else None)
            assert detail.next_id == (
                expected[index + 1] if index + 1 < len(expected) else None
            )

        target = (
            await session.execute(
                _detail_target_statement(owner_id, JobFilter(sort="posted"), expected[2])
            )
        ).mappings().one()
        for direction in ("previous", "next"):
            statement = _neighbor_statement(
                owner_id, JobFilter(sort="posted"), target, direction
            )
            sql = str(statement.compile(dialect=postgresql.dialect()))
            assert "LAG" not in sql and "LEAD" not in sql
            assert "LIMIT" in sql
            assert "posted_at" in sql


def _posted_direction_order(
    rows: list[dict[str, Any]], direction: str
) -> list[UUID]:
    """Posted order: posted_at direction with NULLS LAST, then id DESC ties."""

    non_null = [row for row in rows if row["posted_at"] is not None]
    nulls = [row for row in rows if row["posted_at"] is None]
    non_null.sort(key=lambda row: row["posted_at"], reverse=direction == "desc")
    ordered: list[UUID] = []
    index = 0
    while index < len(non_null):
        end = index
        while end < len(non_null) and non_null[end]["posted_at"] == non_null[index]["posted_at"]:
            end += 1
        ordered.extend(sorted((row["id"] for row in non_null[index:end]), reverse=True))
        index = end
    ordered.extend(sorted((row["id"] for row in nulls), reverse=True))
    return ordered


async def _seed_direction_corpus() -> tuple[UUID, list[dict[str, Any]]]:
    async with session_scope() as session:
        owner = await get_or_create_owner(session)
        owner_id = owner.id
        moments: dict[str, datetime | None] = {
            "late": datetime(2026, 11, 20, 9, tzinfo=UTC),
            "tie_a": datetime(2026, 11, 10, 9, tzinfo=UTC),
            "tie_b": datetime(2026, 11, 10, 9, tzinfo=UTC),
            "early": datetime(2026, 11, 1, 9, tzinfo=UTC),
            "null_a": None,
            "null_b": None,
        }
        rows: list[dict[str, Any]] = []
        for key, posted_at in moments.items():
            created = await upsert_posting(
                session,
                normalize_posting(
                    _posting(
                        source="greenhouse",
                        source_job_id=f"direction-{key}",
                        title=f"Synthetic Direction {key}",
                        company="Globex Synthetic",
                        location="Remote - Synthetic",
                        work_type="remote",
                        posted_at=posted_at,
                        collected_at=datetime(2026, 12, 8, 9, tzinfo=UTC),
                    )
                ),
            )
            rows.append(
                {
                    "id": created.id,
                    "posted_at": posted_at,
                    "collected_at": datetime(2026, 12, 8, 9, tzinfo=UTC),
                }
            )
    return owner_id, rows


async def test_posted_direction_orders_asc_desc_and_null_last_ties(
    jobs_database: str,
) -> None:
    owner_id, rows = await _seed_direction_corpus()
    expected_desc = _posted_direction_order(rows, "desc")
    expected_asc = _posted_direction_order(rows, "asc")

    async def run(direction: str | None) -> Any:
        async with session_scope(user_id=owner_id) as session:
            return await query_jobs(
                session,
                user_id=owner_id,
                filter=JobFilter(sort="posted", direction=direction, page_size=100),
            )

    default = await run(None)
    assert [item.id for item in default.items] == expected_desc
    assert [item.id for item in (await run("desc")).items] == expected_desc
    assert [item.id for item in (await run("asc")).items] == expected_asc
    assert expected_desc != expected_asc
    assert expected_desc[-2:] == sorted(
        (row["id"] for row in rows if row["posted_at"] is None), reverse=True
    )
    assert expected_asc[-2:] == expected_desc[-2:]


async def test_adjusted_and_raw_direction_keep_score_nulls_last_id_ascending(
    jobs_database: str,
) -> None:
    owner_id, rows = await _seed_direction_corpus()
    ascending_ids = sorted(row["id"] for row in rows)

    async with session_scope(user_id=owner_id) as session:
        for sort in ("adjusted", "raw"):
            default = await query_jobs(
                session,
                user_id=owner_id,
                filter=JobFilter(sort=sort, page_size=100),
            )
            ascending = await query_jobs(
                session,
                user_id=owner_id,
                filter=JobFilter(sort=sort, direction="asc", page_size=100),
            )
            descending = await query_jobs(
                session,
                user_id=owner_id,
                filter=JobFilter(sort=sort, direction="desc", page_size=100),
            )
            stats_asc = await query_stats(
                session,
                user_id=owner_id,
                filter=JobFilter(sort=sort, direction="asc"),
            )
            stats_desc = await query_stats(
                session,
                user_id=owner_id,
                filter=JobFilter(sort=sort, direction="desc"),
            )

    assert [item.id for item in default.items] == ascending_ids
    assert [item.id for item in ascending.items] == ascending_ids
    assert [item.id for item in descending.items] == ascending_ids
    assert all(item.score is None for item in ascending.items)
    assert stats_asc.total == stats_desc.total == len(rows)


async def test_direction_filter_and_route_validation() -> None:
    assert JobFilter(sort="posted").direction is None
    assert JobFilter(sort="posted", direction="asc").direction == "asc"
    assert JobFilter(sort="adjusted", direction="desc").direction == "desc"
    assert JobFilter(sort="raw", direction="asc").direction == "asc"

    with pytest.raises(ValidationError):
        JobFilter(sort="recent", direction="asc")
    assert JobFilter(direction="asc").sort == "adjusted"
    with pytest.raises(ValidationError):
        JobFilter(sort="posted", direction="sideways")


async def test_jobs_api_rejects_direction_with_recent_and_invalid_direction(
    jobs_database: str, tmp_path: Path
) -> None:
    await _seed_direction_corpus()
    app = create_app(
        Settings(database_url=jobs_database),
        require_web=False,
        data_dir=tmp_path / "users",
    )
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        for params in (
            {"sort": "recent", "direction": "asc"},
            {"sort": "posted", "direction": "sideways"},
        ):
            response = await client.get("/api/jobs", params=params)
            assert response.status_code == 400
            assert "direction" in response.json()["detail"]

        default_ascending = await client.get(
            "/api/jobs", params={"direction": "asc", "page_size": 100}
        )
        assert default_ascending.status_code == 200
        assert [item["id"] for item in default_ascending.json()["items"]] == sorted(
            item["id"] for item in default_ascending.json()["items"]
        )

        accepted = await client.get(
            "/api/jobs", params={"sort": "posted", "direction": "asc", "page_size": 100}
        )
        assert accepted.status_code == 200
        assert accepted.json()["total"] == 6

        adjusted = await client.get(
            "/api/jobs", params={"sort": "adjusted", "direction": "asc", "page_size": 100}
        )
        raw = await client.get(
            "/api/jobs", params={"sort": "raw", "direction": "desc", "page_size": 100}
        )
        assert adjusted.status_code == raw.status_code == 200
        assert [item["id"] for item in adjusted.json()["items"]] == sorted(
            item["id"] for item in adjusted.json()["items"]
        )
        assert [item["id"] for item in raw.json()["items"]] == sorted(
            item["id"] for item in raw.json()["items"]
        )

        stats = await client.get(
            "/api/jobs/stats", params={"sort": "posted", "direction": "asc"}
        )
        facets = await client.get(
            "/api/jobs/facets", params={"sort": "posted", "direction": "desc"}
        )
        assert stats.json()["total"] == facets.json()["total"] == 6


async def test_detail_posted_neighbours_follow_both_directions(
    jobs_database: str,
) -> None:
    from sqlalchemy.dialects import postgresql

    from domain.job_query import _detail_target_statement, _neighbor_statement

    owner_id, rows = await _seed_direction_corpus()

    async with session_scope(user_id=owner_id) as session:
        for direction in ("desc", "asc"):
            expected = _posted_direction_order(rows, direction)
            assert len(expected) == len(rows)
            for index, posting_id in enumerate(expected):
                detail = await query_job_detail(
                    session,
                    user_id=owner_id,
                    filter=JobFilter(
                        sort="posted", direction=direction, page_size=1, page=1
                    ),
                    job_id=posting_id,
                )
                assert detail is not None
                assert detail.previous_id == (expected[index - 1] if index else None)
                assert detail.next_id == (
                    expected[index + 1] if index + 1 < len(expected) else None
                )

            first_page = await query_jobs(
                session,
                user_id=owner_id,
                filter=JobFilter(
                    sort="posted", direction=direction, page_size=2, page=1
                ),
            )
            off_page_id = expected[-1]
            assert off_page_id not in {item.id for item in first_page.items}
            off_page = await query_job_detail(
                session,
                user_id=owner_id,
                filter=JobFilter(
                    sort="posted", direction=direction, page_size=1, page=1
                ),
                job_id=off_page_id,
            )
            assert off_page is not None
            assert off_page.previous_id == expected[-2]
            assert off_page.next_id is None

            target = (
                await session.execute(
                    _detail_target_statement(
                        owner_id,
                        JobFilter(sort="posted", direction=direction),
                        expected[-1],
                    )
                )
            ).mappings().one()
            for seek_direction in ("previous", "next"):
                statement = _neighbor_statement(
                    owner_id,
                    JobFilter(sort="posted", direction=direction),
                    target,
                    seek_direction,
                )
                sql = str(statement.compile(dialect=postgresql.dialect()))
                assert "LAG" not in sql and "LEAD" not in sql
                assert "LIMIT" in sql
                assert "posted_at" in sql


async def test_raw_sort_recovers_older_role_and_keeps_unscored_open_jobs(
    jobs_database: str,
) -> None:
    owner, rows = await _seed_direction_corpus()
    newer, older = rows[0]["id"], rows[3]["id"]
    assessed = datetime(2026, 11, 19, 9, tzinfo=UTC)
    async with session_scope(user_id=owner) as session:
        for posting, adjusted, raw, stamp in (
            (older, "39.3062", "82.75", assessed),
            (newer, "70", "75", datetime(2026, 12, 11, 9, tzinfo=UTC)),
        ):
            session.add(
                JobScoreRow(
                    user_id=owner,
                    posting_id=posting,
                    score=Decimal(adjusted),
                    raw_score=Decimal(raw),
                    model_fit=Decimal(raw),
                    freshness=Decimal("50"),
                    criteria=[],
                    evidence=[],
                    missing_requirements=[],
                    reasoning="Synthetic assessment.",
                    tailoring="",
                    model="fixture",
                    requested_model="fixture",
                    provider="local",
                    profile_version=1,
                    updated_at=stamp,
                )
            )

    async with session_scope(user_id=owner) as session:
        adjusted_page = await query_jobs(
            session, user_id=owner, filter=JobFilter(action="open", sort="adjusted", page_size=1)
        )
        neutral = await query_jobs(
            session, user_id=owner, filter=JobFilter(action="open", sort="raw", page_size=1)
        )
        all_open = await query_jobs(
            session, user_id=owner, filter=JobFilter(action="open", sort="raw", page_size=100)
        )
        detail = await query_job_detail(
            session, user_id=owner, filter=JobFilter(sort="raw"), job_id=older
        )

    assert adjusted_page.items[0].id == newer
    assert neutral.items[0].id == older
    assert neutral.items[0].raw_score == 82.75
    assert neutral.items[0].score == pytest.approx(39.3062)
    assert detail is not None and detail.evaluation is not None
    assert detail.evaluation.updated_at == assessed
    assert all_open.total == len(rows)
    assert {job.id for job in all_open.items if job.score is None} == {
        row["id"] for row in rows if row["id"] not in {newer, older}
    }
