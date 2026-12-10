"""Local demo data only. No network, provider, external project, or degree is needed."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.auth import identity
from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.persistence import UnsafeDataPath
from app.profile_store import ProfileSnapshot
from app.requirement_evidence import EvidenceContext, EvidenceStore, LinkDraft
from app.routes.job_evidence import router
from app.routes.jobs import router as jobs_router
from app.routes.jobs import visible_job_detail
from app.tables.jobs import upsert_posting
from domain.job_query import JobDetail, JobEvaluation, JobItem
from domain.jobs import JobPosting, normalize_posting
from domain.profile import CandidateProfile
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

APPRENTICESHIP = "Completed an industrial controls apprenticeship."
PRIVATE = "Private relay controller commissioning report"
REQUIREMENT = "Experience with production control systems is required."
SECOND = "Knowledge of incident response is required."


def detail_for(job_id: UUID, description: str, criteria: tuple[str, ...] = ()) -> JobDetail:
    now = datetime(2025, 6, 1, tzinfo=UTC)
    item = JobItem(
        id=job_id,
        url="https://example.test/controls",
        title="Controls technician",
        company="Synthetic workshop",
        description=description,
        source="test",
        source_job_id=None,
        attribution="Synthetic",
        posted_at=None,
        collected_at=now,
        first_seen_at=now,
        last_seen_at=now,
        action="open",
        archived=False,
        keywords=[],
        duplicate=None,
        score=None,
        raw_score=None,
        salary_min=None,
        salary_max=None,
        salary_currency=None,
        salary_period=None,
        work_type=None,
        location=None,
    )
    evaluation = (
        JobEvaluation(
            posting_id=job_id,
            score=30,
            raw_score=30,
            model_fit=30,
            freshness=30,
            criteria=[{"name": name, "met": None} for name in criteria],
            missing_requirements=["First aid"],
            evidence=[],
            model="synthetic",
            provider="offline",
            updated_at=now,
            reasoning="",
            tailoring="",
            profile_version=1,
        )
        if criteria
        else None
    )
    return JobDetail(item=item, previous_id=None, next_id=None, evaluation=evaluation)


@pytest.fixture
def api(tmp_path: Path):
    first, second, posting = uuid4(), uuid4(), uuid4()

    class Profiles:
        data_dir = tmp_path

        async def get(self, user_id: UUID) -> ProfileSnapshot:
            return state.profiles[user_id]

    profile = ProfileSnapshot(profile=CandidateProfile(summary=APPRENTICESHIP), version=1)
    state = SimpleNamespace(
        user_id=first,
        second=second,
        posting=posting,
        detail=detail_for(posting, f"{REQUIREMENT}\n{SECOND}"),
        profiles={first: profile, second: ProfileSnapshot(profile=CandidateProfile(), version=0)},
    )

    def authorized_detail(job_id: UUID) -> JobDetail:
        if job_id != state.posting:
            raise HTTPException(404)
        return state.detail

    application = FastAPI()
    application.include_router(router)
    application.include_router(jobs_router)
    application.state.profile_store = Profiles()
    application.dependency_overrides[identity] = lambda: SimpleNamespace(id=state.user_id)
    application.dependency_overrides[visible_job_detail] = authorized_detail
    with TestClient(application) as client:
        yield client, state, f"/api/jobs/{posting}/evidence"


def draft(req: dict, version: int = 1, **changes: object) -> dict:
    return {
        "requirement_id": req["id"],
        "requirement_version": req["version"],
        "profile_version": version,
        "source_type": "profile_excerpt",
        "source_label": "Profile",
        "attribution": "self_report",
        "excerpt": APPRENTICESHIP,
        "source_date": "2025-05-04",
        "verification_status": "unverified",
        "gap": "Factory handoff still needs a witness.",
        "next_action": "Ask the shift supervisor for the signed handoff.",
        **changes,
    }


def test_offline_links_reorder_missing_and_private_reference(api):
    client, state, url = api
    page = client.get(url)
    assert page.headers["cache-control"] == "no-store"
    first, second = page.json()["requirements"]
    assert first["label"] == REQUIREMENT and not first["evidence_ids"]
    created = client.post(url, json=draft(first))
    assert created.status_code == 201
    link = created.json()
    assert link["review_reasons"] == [] and link["attribution"] == "self_report"
    project = client.post(
        url,
        json=draft(
            first,
            source_type="work_sample",
            source_label=PRIVATE,
            excerpt="",
            attribution="external_reference",
            verification_status="verified",
        ),
    ).json()
    assert project["source_label"] == PRIVATE and project["verification_status"] == "verified"
    state.detail = detail_for(state.posting, f"{SECOND}\n{REQUIREMENT}")
    by_id = {item["id"]: item for item in client.get(url).json()["requirements"]}
    assert by_id[first["id"]]["evidence_ids"] == [link["id"], project["id"]]
    assert by_id[second["id"]]["evidence_ids"] == []
    assert by_id[first["id"]]["version"] == first["version"]
    assert client.get(f"/api/jobs/{uuid4()}/evidence").status_code == 404


def test_changed_profile_and_requirement_keep_snapshot_for_review(api):
    client, state, url = api
    first = client.get(url).json()["requirements"][0]
    link = client.post(url, json=draft(first)).json()
    state.profiles[state.user_id] = ProfileSnapshot(
        profile=CandidateProfile(summary="New summary"), version=2
    )
    page = client.get(url).json()
    assert page["profile_version"] == 2
    assert set(page["links"][0]["review_reasons"]) == {"profile_changed", "excerpt_missing"}
    assert client.post(url, json=draft(first)).status_code == 409
    state.detail = detail_for(state.posting, REQUIREMENT.upper())
    changed = client.get(url).json()
    assert changed["requirements"][0]["id"] == first["id"]
    assert changed["requirements"][0]["evidence_ids"] == []
    assert "requirement_changed" in changed["links"][0]["review_reasons"]
    assert client.post(url, json=draft(first, version=2)).status_code == 409
    state.detail = detail_for(state.posting, "Listing withdrawn.")
    removed = client.get(url).json()
    assert not removed["requirements"] and removed["links"][0]["id"] == link["id"]
    assert "requirement_removed" in removed["links"][0]["review_reasons"]


def test_edit_review_and_delete_are_scoped_to_profile_and_job(api):
    client, state, url = api
    first = client.get(url).json()["requirements"][0]
    body = draft(
        first,
        source_type="artifact",
        source_label=PRIVATE,
        excerpt="Logbook entry 12",
        attribution="external_reference",
        verification_status="verified",
    )
    link = client.post(url, json=body).json()
    link_url = f"{url}/{link['id']}"
    original_user = state.user_id
    state.user_id = state.second
    assert client.get(url).json()["links"] == []
    assert (
        client.put(
            link_url, json={**body, "profile_version": 0, "expected_revision": 1}
        ).status_code
        == 404
    )
    assert client.delete(link_url).status_code == 404
    state.user_id = original_user
    edited_body = {**body, "excerpt": "Correction from the project handoff."}
    changed = client.put(link_url, json={**edited_body, "expected_revision": 1}).json()
    assert changed["revision"] == 2
    assert changed["verification_status"] == "unverified"
    assert changed["review_reasons"] == ["source_edited"]
    assert client.put(link_url, json={**body, "expected_revision": 1}).status_code == 409
    confirmed = client.put(
        link_url, json={**edited_body, "expected_revision": 2, "reviewed": True}
    ).json()
    assert confirmed["review_reasons"] == [] and confirmed["verification_status"] == "verified"
    deleted = client.delete(link_url)
    assert deleted.status_code == 204 and deleted.content == b""
    page = client.get(url).json()
    assert not page["links"] and not page["requirements"][0]["evidence_ids"]
    assert client.delete(link_url).status_code == 404


@pytest.mark.parametrize("change", ["profile", "requirement", "target"])
def test_rebinding_verified_evidence_requires_explicit_review(api, change):
    client, state, url = api
    original, second = client.get(url).json()["requirements"]
    body = draft(
        original,
        source_type="work_sample",
        source_label=PRIVATE,
        excerpt="",
        attribution="external_reference",
        verification_status="verified",
    )
    link = client.post(url, json=body).json()
    link_url = f"{url}/{link['id']}"
    target = original
    if change == "profile":
        state.profiles[state.user_id] = ProfileSnapshot(profile=CandidateProfile(), version=2)
    elif change == "requirement":
        state.detail = detail_for(state.posting, REQUIREMENT.upper())
        target = client.get(url).json()["requirements"][0]
    else:
        target = second

    page = client.get(url).json()
    update = {
        **body,
        "profile_version": page["profile_version"],
        "requirement_id": target["id"],
        "requirement_version": target["version"],
        "expected_revision": link["revision"],
        "next_action": "Request project approval.",
    }
    rejected = client.put(link_url, json={**update, "reviewed": False})
    assert rejected.status_code == 409
    assert rejected.json()["detail"] == "review_required"
    assert client.get(url).json()["links"] == page["links"]

    confirmed = client.put(link_url, json={**update, "reviewed": True})
    assert confirmed.is_success
    saved = confirmed.json()
    assert saved["review_reasons"] == [] and saved["verification_status"] == "verified"
    assert saved["requirement_id"] == target["id"] and saved["revision"] == link["revision"] + 1
    edited = client.put(
        link_url,
        json={
            **update,
            "expected_revision": saved["revision"],
            "reviewed": True,
            "excerpt": "Corrected source.",
        },
    ).json()
    assert (
        edited["review_reasons"] == ["source_edited"]
        and edited["verification_status"] == "unverified"
    )


def test_scored_reordering_and_duplicate_labels_keep_explicit_identity(api):
    client, state, url = api
    state.detail = detail_for(state.posting, "", ("python", "Incident response", "Python"))
    initial = {req["label"]: req for req in client.get(url).json()["requirements"]}
    assert set(initial) == {"Python", "Incident response", "First aid"}
    link = client.post(url, json=draft(initial["Python"])).json()
    state.detail = detail_for(state.posting, "", ("Python", "python", "Incident response"))
    current = {req["label"]: req for req in client.get(url).json()["requirements"]}
    assert current["Python"]["id"] == initial["Python"]["id"]
    assert current["Python"]["evidence_ids"] == [link["id"]]
    assert current["Incident response"]["evidence_ids"] == []


def test_match_drawer_only_uses_current_scoped_links(api):
    client, state, url = api
    state.detail = detail_for(state.posting, "", ("Python", "Incident response"))
    page = client.get(url).json()
    python = next(item for item in page["requirements"] if item["label"] == "Python")
    link = client.post(url, json=draft(python)).json()

    def criteria():
        response = client.get(url.removesuffix("/evidence"))
        assert response.is_success
        return {row["name"]: row for row in response.json()["evaluation"]["criteria"]}

    state.detail = detail_for(state.posting, "", ("Incident response", "Python"))
    rows = criteria()
    assert rows["Python"]["requirement_id"] == python["id"]
    assert rows["Python"]["evidence_ids"] == [link["id"]]
    assert rows["Incident response"]["evidence_ids"] == []
    first_owner = state.user_id
    state.user_id = state.second
    state.profiles[state.second] = state.profiles[first_owner]
    assert not criteria()["Python"]["evidence_ids"]
    state.user_id = first_owner
    state.detail = detail_for(state.posting, "", ("PYTHON",))
    assert not criteria()["PYTHON"]["evidence_ids"]
    state.detail = detail_for(state.posting, "", ("Python",))
    state.profiles[first_owner] = ProfileSnapshot(profile=CandidateProfile(), version=2)
    assert not criteria()["Python"]["evidence_ids"]


def test_parallel_adds_and_safe_local_paths(tmp_path):
    owner, job = uuid4(), uuid4()
    store = EvidenceStore(tmp_path, owner, job)
    context = EvidenceContext.from_detail(detail_for(job, REQUIREMENT), CandidateProfile(), 1)
    requirement = next(iter(context.requirements.values()))
    payload = LinkDraft.model_validate(draft(requirement.model_dump(), source_type="work_sample"))
    with ThreadPoolExecutor(max_workers=6) as pool:
        saved = list(pool.map(lambda _: store.save(context, payload), range(12)))
    assert {link.id for link in store.read()} == {link.id for link in saved}
    assert len(saved) == 12
    target = tmp_path / str(owner) / store.filename
    assert target.stat().st_mode & 0o777 == 0o600
    other_job = EvidenceStore(tmp_path, owner, uuid4())
    assert not other_job.read()
    (target.parent / other_job.filename).symlink_to(target)
    with pytest.raises(UnsafeDataPath):
        other_job.read()


async def test_real_app_local_evidence_visibility_export_and_profile_edit(
    identity_database: str, tmp_path: Path
) -> None:
    app = create_app(Settings(database_url=identity_database), require_web=False, data_dir=tmp_path)
    posting = detail_for(uuid4(), REQUIREMENT).item.model_dump(include=set(JobPosting.model_fields))
    posting.update(source="greenhouse", source_job_id="test-controls")
    async with session_scope() as session:
        row = await upsert_posting(session, normalize_posting(posting))
        url = f"/api/jobs/{row.id}/evidence"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        profile = await client.put("/api/settings/profile", json={"summary": APPRENTICESHIP})
        assert profile.status_code == 200
        page = (await client.get(url)).json()
        added = await client.post(url, json=draft(page["requirements"][0], page["profile_version"]))
        assert added.status_code == 201
        exported = (await client.get("/api/privacy/export")).json()
        assert exported["requirement_evidence"][0]["id"] == added.json()["id"]
        assert exported["meta"]["sections"]["requirement_evidence"] == 1
        assert (await client.put("/api/settings/profile", json={"summary": "Revised."})).is_success
        changed = (await client.get(url)).json()["links"][0]
        assert set(changed["review_reasons"]) == {"profile_changed", "excerpt_missing"}
        blocked = await client.put(
            "/api/settings", json={"blocked_companies": ["Synthetic workshop"]}
        )
        assert blocked.is_success
        assert (await client.get(url)).status_code == 404
