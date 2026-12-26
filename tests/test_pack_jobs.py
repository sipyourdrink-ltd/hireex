"""Job packs recheck public source postings before saving them."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select

from app.db import session_scope
from app.services.actions import get_state, record_action, record_note
from app.services.pack_jobs import fetch_job_postings, import_jobs, job_request
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.jobs import JobPostingRow
from domain.packs.format import JobEntry
from domain.sources import FetchRequest, SourceRegistry, build_registry
from test_discovery import _new_user
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database
from test_packs import cli, export_pack, output, seeded_store

pytestmark = pytest.mark.usefixtures("reopened_sources")

NOW = datetime(2026, 12, 11, tzinfo=UTC)
DESCRIPTION = (
    "Origin text for synthetic posting. Contact fixture@example.invalid or +1 202 555 0100."
)
ORIGIN_FIELDS = {
    "kind",
    "url",
    "adapter",
    "title",
    "company",
    "location",
    "remote",
    "first_seen",
    "last_seen",
    "content_hash",
    "attribution",
}


def _pointer(board: str = "Synthetic-Labs", job_id: int = 101) -> JobEntry:
    return JobEntry(
        kind="job",
        url=f"https://boards.greenhouse.io/{board}/jobs/{job_id}",
        adapter="greenhouse",
        company="Synthetic Employer",
        title="Unverified pack title",
        location="Synthetic City",
        remote=True,
        first_seen="2026-12-01",
        last_seen="2026-12-11",
        content_hash="a" * 64,
    )


class Origin:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.time = 0.0
        self.requests: list[tuple[str, str, float]] = []

    def now(self) -> float:
        return self.time

    async def sleep(self, duration: float) -> None:
        self.time += duration

    def reply(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        assert host == "boards-api.greenhouse.io"
        path = request.url.path
        self.requests.append((host, path, self.time))
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        assert path.startswith("/v1/boards/") and path.endswith("/jobs")
        if self.status != 200:
            return httpx.Response(self.status)
        board = path.split("/")[3]
        first_id = 101 if board == "Synthetic-Labs" else 101 + int(board.rsplit("-", 1)[1])
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": job_id,
                        "title": f"Origin title {job_id}",
                        "absolute_url": f"https://boards.greenhouse.io/{board}/jobs/{job_id}",
                        "content": DESCRIPTION,
                        "location": {"name": "Synthetic City"},
                    }
                    for job_id in (first_id, first_id + 10_000)
                ]
            },
        )

    def registry(self) -> SourceRegistry:
        return build_registry(
            "https://example.invalid",
            transport=httpx.MockTransport(self.reply),
            clock=lambda: NOW,
            monotonic=self.now,
            sleep=self.sleep,
            min_interval=1.25,
        )


async def _source_on(store: SettingsStore, user: UUID, *names: str) -> None:
    await store.update(user, SettingsPatch(sources=dict.fromkeys(names or ("greenhouse",), True)))


async def test_pack_job_pointer_never_reads_a_source_that_is_off(
    discovery_database: str, tmp_path: Path
) -> None:
    user = await _new_user()
    origin = Origin()
    result = await import_jobs(
        SettingsStore(tmp_path), user, [_pointer()], registry_factory=origin.registry
    )
    assert (result.source_off_jobs, result.accepted_jobs, result.failed_jobs) == (1, 0, 0)
    assert origin.requests == []
    assert await _postings(user) == []


async def _postings(user: UUID) -> list[JobPostingRow]:
    async with session_scope(user_id=user) as session:
        return list(await session.scalars(select(JobPostingRow)))


async def test_pack_job_import_uses_only_origin_text_and_attribution(
    discovery_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from domain.packs import __main__ as pack_cli
    from domain.packs.format import build_pack, canonical

    user = await _new_user()
    await _source_on(SettingsStore(tmp_path), user)
    origin = Origin()
    pack = build_pack(
        Ed25519PrivateKey.generate(),
        {"region": "eu", "role_family": "engineering", "language": "en"},
        [_pointer().model_dump()],
    )
    path = tmp_path / "confirmed.json"
    path.write_bytes(canonical(pack))

    async def read_from_test_origin(store: SettingsStore, user: UUID, entries: list[JobEntry]):
        return await import_jobs(store, user, entries, registry_factory=origin.registry)

    async def leave_fixture_database_open() -> None:
        pass

    monkeypatch.setenv("HIREEX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(pack_cli, "configure_database", lambda _url: None)
    monkeypatch.setattr(pack_cli, "close_database", leave_fixture_database_open)
    monkeypatch.setattr(pack_cli, "import_jobs", read_from_test_origin)
    args = pack_cli.parser().parse_args(
        ["import", str(path), "--user", str(user), "--confirm", pack["publisher"]["key_id"]]
    )
    result = await pack_cli.run(args)
    assert result["accepted_jobs"] == 1
    rows = await _postings(user)
    assert len(rows) == 1
    assert rows[0].title == "Origin title 101"
    assert rows[0].description == DESCRIPTION
    assert rows[0].attribution == "Greenhouse board Synthetic-Labs"


@pytest.mark.parametrize(
    ("status", "job_id", "metric"),
    [
        (403, 101, "refused_jobs"),
        (200, 777, "failed_jobs"),
        (404, 101, "failed_jobs"),
    ],
)
async def test_pack_job_refused_or_missing_creates_no_posting(
    discovery_database: str, tmp_path: Path, status: int, job_id: int, metric: str
) -> None:
    user = await _new_user()
    await _source_on(SettingsStore(tmp_path), user)
    origin = Origin(status)
    result = await import_jobs(
        SettingsStore(tmp_path), user, [_pointer(job_id=job_id)], registry_factory=origin.registry
    )
    assert getattr(result, metric) == 1
    assert result.accepted_jobs == 0
    assert await _postings(user) == []


@pytest.mark.parametrize("status", [200, 404, 410])
async def test_pack_job_board_absence_does_not_establish_expiry(status: int) -> None:
    origin = Origin(status)
    postings, counts = await fetch_job_postings(
        [_pointer(job_id=777)], registry_factory=origin.registry
    )
    assert postings == []
    assert counts.failed_jobs == 1
    assert counts.expired_jobs == 0


async def test_pack_job_keeps_valid_result_when_another_board_row_is_unusable() -> None:
    origin = Origin()

    def reply(request: httpx.Request) -> httpx.Response:
        response = origin.reply(request)
        if request.url.path == "/robots.txt":
            return response
        payload = response.json()
        payload["jobs"][1]["content"] = ""
        return httpx.Response(200, json=payload)

    postings, counts = await fetch_job_postings(
        [_pointer(), _pointer(job_id=10_101)],
        registry_factory=lambda: build_registry(
            "https://example.invalid",
            transport=httpx.MockTransport(reply),
            monotonic=origin.now,
            sleep=origin.sleep,
        ),
    )
    assert [posting.url for posting in postings] == [_pointer().url]
    assert counts.failed_jobs == 1
    assert counts.expired_jobs == 0


async def test_pack_job_does_not_call_an_unlisted_ashby_pointer_expired() -> None:
    origin = Origin()
    url = "https://jobs.ashbyhq.com/Synthetic-Labs/direct-only"

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.ashbyhq.com"
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        assert request.url.path == "/posting-api/job-board/Synthetic-Labs"
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "title": "Synthetic direct-link-only role",
                        "jobUrl": url,
                        "descriptionPlain": DESCRIPTION,
                        "isListed": False,
                    }
                ]
            },
        )

    postings, counts = await fetch_job_postings(
        [_pointer().model_copy(update={"adapter": "ashby", "url": url})],
        registry_factory=lambda: build_registry(
            "https://example.invalid",
            transport=httpx.MockTransport(reply),
            monotonic=origin.now,
            sleep=origin.sleep,
        ),
    )
    assert postings == []
    assert counts.failed_jobs == 1
    assert counts.expired_jobs == 0


async def test_pack_job_reimport_keeps_deduplication_notes_and_status(
    discovery_database: str, tmp_path: Path
) -> None:
    user = await _new_user()
    await _source_on(SettingsStore(tmp_path), user)
    store = SettingsStore(tmp_path)
    await import_jobs(store, user, [_pointer()], registry_factory=Origin().registry)
    [before] = await _postings(user)
    async with session_scope(user_id=user) as session:
        await record_action(session, user_id=user, posting_id=before.id, action="saved")
        await record_note(
            session, user_id=user, posting_id=before.id, note="Local note for the synthetic posting"
        )
    await import_jobs(store, user, [_pointer()], registry_factory=Origin().registry)
    [after] = await _postings(user)
    assert after.id == before.id
    async with session_scope(user_id=user) as session:
        state = await get_state(session, user_id=user, posting_id=after.id)
        assert state.action == "saved"
        assert state.note == "Local note for the synthetic posting"


@pytest.mark.parametrize(
    ("board_args", "expected_boards"),
    [
        ((), []),
        (("--select", "greenhouse:synthetic-labs"), [("greenhouse", "synthetic-labs")]),
        (("--adapter", "lever"), [("lever", "synthetic-studio")]),
    ],
    ids=["job-only", "job-and-board", "job-and-adapter"],
)
async def test_pack_job_export_excludes_origin_text_and_contacts(
    discovery_database: str,
    tmp_path: Path,
    board_args: tuple[str, ...],
    expected_boards: list[tuple[str, str]],
) -> None:
    user = await _new_user()
    await _source_on(SettingsStore(tmp_path), user)
    store = await seeded_store(tmp_path, user)
    await import_jobs(store, user, [_pointer()], registry_factory=Origin().registry)
    [posting] = await _postings(user)
    path = tmp_path / "jobs.json"
    await export_pack(
        tmp_path, discovery_database, user, path, "--job", str(posting.id), *board_args
    )
    raw = path.read_text(encoding="utf-8")
    entries = json.loads(raw)["entries"]
    assert [(item["adapter"], item["slug"]) for item in entries if item["kind"] == "source"] == (
        expected_boards
    )
    [entry] = [item for item in entries if item["kind"] == "job"]
    assert set(entry) == ORIGIN_FIELDS
    assert entry["attribution"] == "Greenhouse board Synthetic-Labs"
    assert entry["title"] == "Origin title 101"
    assert entry["url"] == _pointer().url
    assert entry["content_hash"] != _pointer().content_hash
    for private in ("description", "fixture@example.invalid", "+1 202 555 0100"):
        assert private not in raw


async def test_pack_jobs_observe_adapter_delay_and_never_request_foreign_host(
    discovery_database: str, tmp_path: Path
) -> None:
    user = await _new_user()
    await _source_on(SettingsStore(tmp_path), user)
    origin = Origin()
    unsupported = _pointer().model_copy(update={"url": "https://foreign.example.invalid/roles/1"})
    entries = [unsupported, *(_pointer(f"Synthetic-{i}", 101 + i) for i in range(4))]
    result = await import_jobs(
        SettingsStore(tmp_path), user, entries, registry_factory=origin.registry
    )
    assert result.accepted_jobs == 4
    assert all(host == "boards-api.greenhouse.io" for host, _, _ in origin.requests)
    fetch_times = [at for _, path, at in origin.requests if path != "/robots.txt"]
    assert len(fetch_times) == 4
    assert all(
        later - earlier >= 1.25
        for earlier, later in zip(fetch_times, fetch_times[1:], strict=False)
    )


async def test_pack_job_preview_checks_host_without_fetching(
    discovery_database: str, tmp_path: Path
) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from domain.packs.format import build_pack, canonical

    user = await _new_user()
    supported = _pointer()
    unsupported = supported.model_copy(update={"url": "https://foreign.example.invalid/roles/1"})
    pack = build_pack(
        Ed25519PrivateKey.generate(),
        {"region": "eu", "role_family": "engineering", "language": "en"},
        [supported.model_dump(), unsupported.model_dump()],
    )
    path = tmp_path / "job-pointers.json"
    path.write_bytes(canonical(pack))
    preview = output(await cli(tmp_path, "unconfigured", "import", str(path), "--user", str(user)))
    assert preview["valid"] == 1
    assert preview["skipped"] == 1
    assert await _postings(user) == []


def test_workable_pointer_uses_its_public_account_when_the_url_has_no_board() -> None:
    entry = _pointer().model_copy(
        update={
            "adapter": "workable",
            "url": "https://apply.workable.com/j/WK-1",
            "company": "synthetic-account",
        }
    )
    assert job_request(entry) == FetchRequest("workable", slug="synthetic-account")
    assert job_request(entry.model_copy(update={"company": "unexpected/path"})) is None


async def test_pack_jobs_does_not_infer_expiry_from_a_missing_sibling_detail(
    discovery_database: str, tmp_path: Path
) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.smartrecruiters.com"
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if request.url.path.endswith("/postings"):
            return httpx.Response(
                200,
                json={
                    "content": [{"id": "sibling", "name": "Synthetic sibling"}],
                    "totalFound": 1,
                },
            )
        assert request.url.path.endswith("/postings/sibling")
        return httpx.Response(404)

    user = await _new_user()
    await _source_on(SettingsStore(tmp_path), user, "smartrecruiters")
    entry = _pointer().model_copy(
        update={
            "adapter": "smartrecruiters",
            "url": "https://jobs.smartrecruiters.com/Synthetic-Labs/target",
        }
    )
    origin = Origin()
    counts = await import_jobs(
        SettingsStore(tmp_path),
        user,
        [entry],
        registry_factory=lambda: build_registry(
            "https://example.invalid",
            transport=httpx.MockTransport(reply),
            monotonic=origin.now,
            sleep=origin.sleep,
        ),
    )
    assert counts.failed_jobs == 1
    assert counts.expired_jobs == 0
    assert await _postings(user) == []
