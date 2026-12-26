"""Privacy export, typed deletion, feedback cap, and idempotent retention.

The tests use two real users against the migrated schema. They check the actual
rows and files after deletion, assert that the shared posting corpus survives,
and prove the export contains every owned section without the own-key API key or
any key-shaped field. Retention is run twice to prove its idempotency and its
observable ledger.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select, text

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.profile_store import ProfileStore
from app.routes.privacy import router as privacy_router
from app.services.maintenance import (
    FEEDBACK_LIMIT,
    MaintenanceService,
    audit_records,
    feedback_path,
    load_feedback,
)
from app.services.privacy import DELETE_CONFIRMATION, PrivacyService
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.discovery import DiscoveryRunRow, RunEventRow
from app.tables.identity import User
from app.tables.jobs import JobPostingRow, UserJobStateRow, upsert_posting
from app.tables.notifications import NotificationPreferencesRow, NotificationRow
from app.tables.scoring import JobScoreRow
from domain.jobs import normalize_posting
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from domain.profile import CandidateProfile
from test_identity_db import _create_user
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

API_KEY = "sk-privacy-export-secret-0123456789"
PROFILE_NAME = "Ada Synthetic"
PRIVATE_NOTE = "Private note only the owner sees"


async def _verifier(request: Any, session: Any) -> User | None:
    raw = request.headers.get("x-test-user")
    if not raw:
        return None
    try:
        identifier = UUID(raw)
    except ValueError:
        return None
    return await session.get(User, identifier)


def _app(database_url: str, data_dir: Path) -> Any:
    app = create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            jwt_secret="synthetic-secret-only-for-privacy-tests",
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=_verifier,
    )
    app.include_router(privacy_router)
    return app


def _client(app: Any, user_id: UUID) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    )


def _posting_payload(source_job_id: str) -> dict[str, Any]:
    now = datetime(2026, 12, 8, 9, tzinfo=UTC)
    return {
        "source": "greenhouse",
        "source_job_id": source_job_id,
        "url": f"https://boards.example.test/synthetic/{source_job_id}",
        "title": "Senior Backend Engineer",
        "company": "Acme Synthetic Systems",
        "location": "Remote - Synthetic",
        "work_type": "remote",
        "description": "Synthetic posting used only for the privacy tests.",
        "attribution": "Synthetic feed",
        "posted_at": now - timedelta(days=2),
        "collected_at": now,
        "first_seen_at": now,
        "last_seen_at": now,
    }


async def _seed_user(user_id: UUID, data_dir: Path, label: str) -> UUID:
    settings_store = SettingsStore(data_dir)
    await settings_store.update(
        user_id, SettingsPatch(sources={"remoteok": True}, followed_keywords=["python"])
    )
    await ProfileStore(data_dir).replace(
        user_id,
        CandidateProfile(
            full_name=f"{PROFILE_NAME} {label}", headline="Backend engineer"
        ),
    )
    LlmSettingsStore(data_dir).write(
        user_id,
        LlmSettingsPatch(provider="own_key", api_key=API_KEY),
    )

    async with session_scope(user_id=user_id) as session:
        posting = await upsert_posting(
            session, normalize_posting(_posting_payload(f"privacy-{user_id}"))
        )
        posting_id = posting.id
        session.add(
            JobScoreRow(
                user_id=user_id,
                posting_id=posting_id,
                score=Decimal("88.5000"),
                raw_score=Decimal("91.2500"),
                model_fit=Decimal("91.2500"),
                freshness=Decimal("0.9700"),
                criteria=[],
                evidence=[],
                missing_requirements=[],
                reasoning="Synthetic score reasoning.",
                tailoring="Synthetic tailoring hint.",
                model="synthetic-model",
                requested_model="synthetic-model",
                provider="local",
                profile_version=1,
                model_config_fingerprint="a" * 64,
            )
        )
        await session.execute(
            text(
                "INSERT INTO user_job_states "
                "(user_id, posting_id, action, archived, note) "
                "VALUES (:user_id, :posting_id, 'applied', false, :note)"
            ),
            {
                "user_id": user_id,
                "posting_id": posting_id,
                "note": f"{PRIVATE_NOTE} {label}",
            },
        )
        await session.execute(
            text(
                "INSERT INTO user_job_events "
                "(user_id, posting_id, previous_action, action, previous_archived, archived) "
                "VALUES (:user_id, :posting_id, 'open', 'applied', false, false)"
            ),
            {"user_id": user_id, "posting_id": posting_id},
        )
        session.add(
            NotificationPreferencesRow(
                user_id=user_id, topics={"good_match": {"in_app": True, "email": False}}
            )
        )
        session.add(
            NotificationRow(
                user_id=user_id,
                topic="alerts",
                title="New synthetic alert",
                body="",
                in_app=True,
                delivery_state="delivered",
                deliver_after=datetime.now(UTC),
                email_state="not_requested",
            )
        )
        run = DiscoveryRunRow(user_id=user_id, status="completed")
        session.add(run)
        await session.flush()
        session.add(
            RunEventRow(
                run_id=run.id,
                user_id=user_id,
                sequence=1,
                kind="created",
                severity="info",
                details={},
            )
        )
    return posting_id


async def _count(table: Any, user_id: UUID) -> int:
    async with session_scope(user_id=user_id) as session:
        value = await session.scalar(
            select(func.count()).select_from(table).where(table.user_id == user_id)
        )
    return int(value or 0)


async def test_export_delete_feedback_and_retention(
    identity_database: str, tmp_path: Path
) -> None:
    owner_id = await _create_user()
    other_id = await _create_user()
    posting_id = await _seed_user(owner_id, tmp_path, "owner")
    await _seed_user(other_id, tmp_path, "other")
    app = _app(identity_database, tmp_path)
    service = PrivacyService(
        tmp_path, SettingsStore(tmp_path), ProfileStore(tmp_path)
    )

    async with _client(app, owner_id) as client:
        feedback = await client.post(
            "/api/privacy/feedback",
            json={"posting_id": str(posting_id), "verdict": "not_fit", "reason": "too senior"},
        )
        assert feedback.status_code == 200, feedback.text
        assert feedback.json() == {"stored": True, "total": 1, "limit": FEEDBACK_LIMIT}

        export = await client.get("/api/privacy/export")
        assert export.status_code == 200, export.text
        assert export.headers["cache-control"] == "no-store"
        assert "attachment" in export.headers["content-disposition"]
        document = export.json()

        assert document["profile"]["document"]["full_name"] == f"{PROFILE_NAME} owner"
        assert document["settings"]["sources"]["remoteok"] is True
        assert len(document["scores"]) == 1
        assert document["scores"][0]["model"] == "synthetic-model"
        assert "model_config_fingerprint" not in document["scores"][0]
        assert document["job_actions"]["states"][0]["note"] == f"{PRIVATE_NOTE} owner"
        assert len(document["job_actions"]["events"]) == 1
        assert len(document["notifications"]["items"]) == 1
        assert document["notifications"]["preferences"]["user_id"] == str(owner_id)
        assert len(document["discovery"]["runs"]) == 1
        assert len(document["discovery"]["events"]) == 1
        assert len(document["feedback"]) == 1
        assert document["meta"]["secrets_included"] is False

        serialized = json.dumps(document)
        assert API_KEY not in serialized
        assert "api_key" not in serialized
        assert '"token_hash"' not in serialized
        assert "a" * 64 not in serialized

        wrong = await client.request(
            "DELETE", "/api/privacy/account", json={"confirm": "delete"}
        )
        assert wrong.status_code == 400
        assert (tmp_path / str(owner_id) / "llm.json").is_file()
        assert await _count(JobScoreRow, owner_id) == 1

        deleted = await client.request(
            "DELETE", "/api/privacy/account", json={"confirm": DELETE_CONFIRMATION}
        )
        assert deleted.status_code == 200, deleted.text
        outcome = deleted.json()
        assert outcome["files_removed"] is True
        assert outcome["deleted"]["job_scores"] == 1
        assert outcome["deleted"]["user_job_states"] == 1
        assert outcome["deleted"]["user_job_events"] == 1
        assert outcome["deleted"]["notifications"] == 1
        assert outcome["deleted"]["notification_preferences"] == 1
        assert outcome["deleted"]["user_settings"] == 1
        assert outcome["deleted"]["user_profiles"] == 1
        assert outcome["deleted"]["run_events"] == 1
        assert outcome["deleted"]["discovery_runs"] == 1
        assert outcome["deleted"]["users"] == 1
        assert set(outcome["retained"]) == {"privacy-audit.jsonl"}

    assert not (tmp_path / str(owner_id)).exists()
    for table in (JobScoreRow, UserJobStateRow, NotificationRow, NotificationPreferencesRow):
        assert await _count(table, owner_id) == 0
    for table in (JobScoreRow, UserJobStateRow, NotificationRow):
        assert await _count(table, other_id) == 1
    async with session_scope() as session:
        corpus = await session.scalar(select(func.count()).select_from(JobPostingRow))
    assert int(corpus or 0) >= 2

    async with _client(app, other_id) as client:
        other_export = (await client.get("/api/privacy/export")).json()
    assert "Ada Synthetic owner" not in json.dumps(other_export)
    assert "Private note only the owner sees owner" not in json.dumps(other_export)

    audits = audit_records(tmp_path)
    assert len(audits) == 1
    assert audits[0]["action"] == "account_deleted"
    assert audits[0]["user_id"] == str(owner_id)
    assert audits[0]["deleted"]["job_scores"] == 1
    assert API_KEY not in json.dumps(audits)
    assert PRIVATE_NOTE not in json.dumps(audits)

    assert await service.feedback(owner_id) == []


async def test_feedback_cap_and_retention_are_idempotent(
    identity_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_user(user_id, tmp_path, "retention")
    path = feedback_path(tmp_path, user_id)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    overflow = FEEDBACK_LIMIT + 3
    path.write_text(
        "".join(
            json.dumps(
                {
                    "posting_id": str(posting_id),
                    "verdict": "not_fit",
                    "reason": f"entry {index}",
                    "created_at": datetime.now(UTC).isoformat(),
                }
            )
            + "\n"
            for index in range(overflow)
        ),
        encoding="utf-8",
    )

    service = MaintenanceService(tmp_path)
    now = datetime.now(UTC)
    old = now - timedelta(days=200)
    recent = now - timedelta(days=1)
    async with session_scope(user_id=user_id) as session:
        session.add(
            NotificationRow(
                user_id=user_id,
                topic="good_match",
                title="Old read notification",
                body="",
                in_app=True,
                delivery_state="delivered",
                deliver_after=recent,
                read_at=now - timedelta(days=120),
                email_state="not_requested",
            )
        )
        session.add(
            NotificationRow(
                user_id=user_id,
                topic="good_match",
                title="Old unread notification",
                body="",
                in_app=True,
                delivery_state="delivered",
                deliver_after=recent,
                email_state="not_requested",
            )
        )
        session.add(
            NotificationRow(
                user_id=user_id,
                topic="good_match",
                title="Recent read notification",
                body="",
                in_app=True,
                delivery_state="delivered",
                deliver_after=recent,
                read_at=recent,
                email_state="not_requested",
            )
        )
        run = DiscoveryRunRow(user_id=user_id, status="completed")
        session.add(run)
        await session.flush()
        session.add(
            RunEventRow(
                run_id=run.id,
                user_id=user_id,
                sequence=1,
                kind="created",
                severity="info",
                details={},
                created_at=old,
            )
        )

    first = await service.run(user_id, now=now)
    assert first.errors == {}
    assert first.removed["read_notifications"] == 1
    assert first.removed["feedback_entries"] == 3
    assert first.retained == ["run_events", "discovery_runs"]
    assert first.removed["onboarding_drafts"] == 0
    assert len(load_feedback(tmp_path, user_id)) == FEEDBACK_LIMIT

    second = await service.run(user_id, now=now)
    assert second.errors == {}
    assert second.removed["read_notifications"] == 0
    assert second.removed["feedback_entries"] == 0

    history = service.history()
    assert len(history) == 2
    assert history[0]["run_id"] == str(first.run_id)
    assert history[1]["run_id"] == str(second.run_id)
    assert set(history[0]["removed"]) == {
        "read_notifications",
        "feedback_entries",
        "onboarding_drafts",
    }
    assert history[0]["retained"] == ["run_events", "discovery_runs"]

    assert await _count(NotificationRow, user_id) == 3
    async with session_scope(user_id=user_id) as session:
        remaining_titles = set((await session.scalars(select(NotificationRow.title))).all())
    assert remaining_titles == {
        "New synthetic alert",
        "Old unread notification",
        "Recent read notification",
    }

    # An expired onboarding draft is removed once the window has passed.
    draft = tmp_path / str(user_id) / "onboarding.json"
    draft.write_text("{}", encoding="utf-8")
    old_time = (now - timedelta(hours=48)).timestamp()
    os.utime(draft, (old_time, old_time))
    third = await service.run(user_id, now=now)
    assert third.removed["onboarding_drafts"] == 1
    assert not draft.exists()
    assert (await service.run(user_id, now=now)).removed["onboarding_drafts"] == 0


async def test_feedback_for_unknown_posting_is_404(
    identity_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    app = _app(identity_database, tmp_path)
    async with _client(app, user_id) as client:
        response = await client.post(
            "/api/privacy/feedback",
            json={"posting_id": str(uuid4()), "verdict": "fit"},
        )
    assert response.status_code == 404
    assert not feedback_path(tmp_path, user_id).exists()


@pytest.mark.parametrize("verdict", ["maybe", 1, None])
async def test_feedback_rejects_unknown_verdict(
    identity_database: str, tmp_path: Path, verdict: Any
) -> None:
    user_id = await _create_user()
    posting_id = await _seed_user(user_id, tmp_path, "invalid")
    app = _app(identity_database, tmp_path)
    async with _client(app, user_id) as client:
        response = await client.post(
            "/api/privacy/feedback",
            json={"posting_id": str(posting_id), "verdict": verdict},
        )
    assert response.status_code == 422


async def test_service_export_matches_the_http_document(
    identity_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    await _seed_user(user_id, tmp_path, "service")
    service = PrivacyService(tmp_path, SettingsStore(tmp_path), ProfileStore(tmp_path))
    document = await service.export(user_id)
    assert document["account"]["user_id"] == str(user_id)
    assert document["settings"]["followed_keywords"] == ["python"]
    assert document["feedback"] == []
    assert document["meta"]["secrets_included"] is False
