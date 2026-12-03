"""Offline tests for the operator and admin console (Sections 1-5)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import Table, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlmodel import SQLModel

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.main import app
from api.routes.admin import operator as operator_routes
from core.admin.operator_models import (
    BackgroundJobControl,
    DiscoveryControlState,
    DiscoverySourceFailure,
    OperatorInvite,
    OperatorModelConfig,
    UserAdminState,
)
from core.admin.operator_service import list_operator_audit
from core.alerts.models import AlertEntry, AlertPreferences, MailDeliveryAttempt
from core.config import get_settings
from core.db.models import User
from core.discovery.executor import execute_attempt
from core.discovery.models import (
    DiscoveryAttempt,
    DiscoveryAttemptEvent,
    DiscoverySchedule,
    TriggerKind,
)
from core.discovery.periodic import PeriodicTask, run_periodic_task
from core.discovery.service import enqueue_attempt, update_schedule
from core.discovery.worker import (
    claim_next_queued_attempt,
    run_worker_iteration,
)
from core.posting_fields.models import PostingFieldRecord
from core.settings.personalization import user_files_root


def _create_sqlite_schema(sync_conn: Any) -> None:
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS users ("
            "id CHAR(32) PRIMARY KEY, "
            "email VARCHAR(320) NOT NULL UNIQUE, "
            "display_name VARCHAR(200), "
            "is_admin BOOLEAN NOT NULL DEFAULT 0, "
            "is_ultra_admin BOOLEAN NOT NULL DEFAULT 0, "
            "plan VARCHAR(32) NOT NULL DEFAULT 'free', "
            "deleted_at TIMESTAMP NULL, "
            "last_active_at TIMESTAMP NULL, "
            "created_at TIMESTAMP NULL"
            ")"
        )
    )
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS admin_audit ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "actor_user_id TEXT NULL, "
            "actor_email TEXT NOT NULL, "
            "action TEXT NOT NULL, "
            "target TEXT NULL, "
            "payload TEXT NOT NULL DEFAULT '{}', "
            "created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
            ")"
        )
    )
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS maintenance_runs ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "name TEXT NOT NULL, "
            "started_at TIMESTAMP NOT NULL, "
            "finished_at TIMESTAMP NULL, "
            "ok BOOLEAN NOT NULL DEFAULT 1, "
            "rows_touched INTEGER NOT NULL DEFAULT 0, "
            "error TEXT NULL"
            ")"
        )
    )
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS job_scores ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "user_id CHAR(32) NOT NULL, "
            "job_id INTEGER NOT NULL, "
            "match_score FLOAT, "
            "final_score FLOAT, "
            "reasoning TEXT, "
            "tailoring_hint TEXT, "
            "user_action VARCHAR(32), "
            "user_action_reason TEXT"
            ")"
        )
    )
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS user_job_actions ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "user_id CHAR(32) NOT NULL, "
            "job_id INTEGER NOT NULL, "
            "action VARCHAR(32) NOT NULL, "
            "note TEXT"
            ")"
        )
    )
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS user_settings ("
            "user_id CHAR(32) PRIMARY KEY, "
            "backend VARCHAR(32), "
            "openrouter_api_key TEXT, "
            "tavily_api_key TEXT"
            ")"
        )
    )
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS approved_invitations ("
            "email TEXT PRIMARY KEY, "
            "approved_at TIMESTAMP NOT NULL, "
            "approved_by CHAR(32) NULL"
            ")"
        )
    )
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS app_settings ("
            "key TEXT PRIMARY KEY, "
            "value TEXT NOT NULL"
            ")"
        )
    )
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS cron_runs ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "name TEXT NOT NULL, "
            "started_at TIMESTAMP NOT NULL, "
            "finished_at TIMESTAMP NULL, "
            "ok BOOLEAN NOT NULL DEFAULT 1, "
            "rows_touched INTEGER NOT NULL DEFAULT 0, "
            "error TEXT NULL"
            ")"
        )
    )
    tables: list[Table] = [
        DiscoverySchedule.__table__,  # type: ignore[list-item]
        DiscoveryAttempt.__table__,  # type: ignore[list-item]
        DiscoveryAttemptEvent.__table__,  # type: ignore[list-item]
        AlertPreferences.__table__,  # type: ignore[list-item]
        AlertEntry.__table__,  # type: ignore[list-item]
        MailDeliveryAttempt.__table__,  # type: ignore[list-item]
        PostingFieldRecord.__table__,  # type: ignore[list-item]
        OperatorModelConfig.__table__,  # type: ignore[list-item]
        BackgroundJobControl.__table__,  # type: ignore[list-item]
        OperatorInvite.__table__,  # type: ignore[list-item]
        UserAdminState.__table__,  # type: ignore[list-item]
        DiscoveryControlState.__table__,  # type: ignore[list-item]
        DiscoverySourceFailure.__table__,  # type: ignore[list-item]
    ]
    SQLModel.metadata.create_all(sync_conn, tables=tables)


@pytest.fixture
async def db_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path]]:
    db_file = tmp_path / "operator_admin.sqlite3"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        await conn.run_sync(_create_sqlite_schema)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    # Isolate user files root to tmp_path so purge tests never touch real repo files.
    monkeypatch.setattr("core.admin.operator_service._REPO_ROOT", tmp_path)
    monkeypatch.setattr("api.routes.admin.operator._job_session_factory", maker)
    monkeypatch.delenv("HIREEX_LITE", raising=False)
    monkeypatch.setattr(get_settings().auth, "local_single_user", False)
    try:
        yield engine, maker, tmp_path
    finally:
        await engine.dispose()


async def _insert_user(
    maker: async_sessionmaker[AsyncSession],
    *,
    email: str,
    is_admin: bool = False,
) -> User:
    uid = uuid4()
    now_iso = datetime.now(UTC).isoformat()
    async with maker() as s:
        await s.execute(
            text(
                "INSERT INTO users (id, email, is_admin, last_active_at, created_at) "
                "VALUES (:id, :email, :adm, :ts, :ts)"
            ),
            {"id": uid.hex, "email": email, "adm": 1 if is_admin else 0, "ts": now_iso},
        )
        await s.commit()
    return User(id=uid, email=email, is_admin=is_admin)


@asynccontextmanager
async def _api_client(
    maker: async_sessionmaker[AsyncSession],
    user: User,
) -> AsyncIterator[httpx.AsyncClient]:
    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


# --------------------------------------------------------------------------- #
# Authz & Lite mode gating
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_non_admin_refused_on_all_operator_routes(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
) -> None:
    _, maker, _ = db_env
    regular = await _insert_user(maker, email="regular@example.com", is_admin=False)

    async with _api_client(maker, regular) as client:
        for method, path in (
            ("GET", "/admin/operator/context"),
            ("GET", "/admin/operator/model-check"),
            ("POST", "/admin/operator/model-check"),
            ("GET", "/admin/operator/jobs"),
            ("POST", "/admin/operator/jobs/scheduler_heartbeat/run-now"),
            ("GET", "/admin/operator/users"),
            ("GET", f"/admin/operator/users/{regular.id}/pipeline"),
            ("POST", f"/admin/operator/users/{regular.id}/run-discovery"),
            ("GET", "/admin/operator/discovery/monitor"),
            ("POST", "/admin/operator/discovery/pause"),
        ):
            resp = await client.request(method, path, json={})
            assert resp.status_code == 403, f"Expected 403 for {method} {path}"


@pytest.mark.asyncio
async def test_lite_mode_exposes_only_model_check_and_jobs(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maker, _ = db_env
    admin = await _insert_user(maker, email="lite-owner@example.com", is_admin=True)
    monkeypatch.setenv("HIREEX_LITE", "1")

    async with _api_client(maker, admin) as client:
        ctx = (await client.get("/admin/operator/context")).json()
        assert ctx["lite_mode"] is True
        assert ctx["mode"] == "lite"
        assert ctx["visible_sections"] == ["model_check", "jobs"]

        assert (await client.get("/admin/operator/model-check")).status_code == 200
        assert (await client.get("/admin/operator/jobs")).status_code == 200

        # Multi-user sections are refused in lite mode.
        assert (await client.get("/admin/operator/users")).status_code == 403
        assert (
            await client.get(f"/admin/operator/users/{admin.id}/pipeline")
        ).status_code == 403
        assert (
            await client.get("/admin/operator/discovery/monitor")
        ).status_code == 403


# --------------------------------------------------------------------------- #
# Section 1: Operator model check
# --------------------------------------------------------------------------- #


def _mock_offline_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket as _socket

    monkeypatch.setattr(
        "core.posting_fields.model_client.socket.getaddrinfo",
        lambda host, port, *_a, **_kw: [
            (
                _socket.AF_INET,
                _socket.SOCK_STREAM,
                6,
                "",
                (
                    "127.0.0.1" if host == "localhost" else "104.18.2.115",
                    int(port or 443),
                ),
            )
        ],
    )


@pytest.mark.asyncio
async def test_section1_operator_model_check_uses_only_operator_key(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maker, _ = db_env
    admin = await _insert_user(maker, email="op1@example.com", is_admin=True)
    user_key_reads = 0

    def _forbid_user_settings(_uid: Any) -> dict[str, Any]:
        nonlocal user_key_reads
        user_key_reads += 1
        return {"openrouter_api_key": "sk-user-secret-should-never-be-read"}

    monkeypatch.setattr("core.admin.operator_service.load_user_settings", _forbid_user_settings)
    _mock_offline_dns(monkeypatch)
    captured_calls: list[tuple[str, str, str, str | None, str]] = []

    async def _ok_caller(
        provider: str, base_url: str, model: str, api_key: str | None, prompt: str
    ) -> tuple[bool, str | None, str]:
        captured_calls.append((provider, base_url, model, api_key, prompt))
        return True, "OK", "The operator model responded normally."

    monkeypatch.setattr(operator_routes, "_operator_model_caller", _ok_caller)

    async with _api_client(maker, admin) as client:
        # Unsaved operator key: used for call, never persisted, never returned.
        res = await client.post(
            "/admin/operator/model-check",
            json={
                "provider": "openai_compatible",
                "base_url": "https://openrouter.ai/api/v1",
                "model": "openai/gpt-4o-mini",
                "api_key": "sk-op-ephemeral-secret",
                "save_config": False,
                "prompt": "Say OK",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is True and body["reply"] == "OK" and body["host"] == "openrouter.ai"
        assert body["key_set"] is False
        assert "sk-op-ephemeral-secret" not in json.dumps(body)
        assert captured_calls[-1][3] == "sk-op-ephemeral-secret"

        # Saved operator key: key_set=True, raw key never returned or logged.
        res_save = await client.post(
            "/admin/operator/model-check",
            json={
                "provider": "openai_compatible",
                "base_url": "https://openrouter.ai/api/v1",
                "model": "openai/gpt-4o-mini",
                "api_key": "sk-op-saved-secret",
                "save_config": True,
            },
        )
        assert res_save.status_code == 200 and res_save.json()["key_set"] is True
        status_get = (await client.get("/admin/operator/model-check")).json()
        assert status_get["key_set"] is True and status_get["last_checked_at"] is not None
        assert "sk-op-saved-secret" not in json.dumps(status_get)

    async with maker() as s:
        audit_rows = await list_operator_audit(s)
        audit_blob = json.dumps(audit_rows)
        assert any(r["action"] == "operator.model_check" for r in audit_rows)
        assert "sk-op-ephemeral-secret" not in audit_blob
        assert "sk-op-saved-secret" not in audit_blob
        assert user_key_reads == 0


@pytest.mark.asyncio
async def test_section1_operator_model_check_timeout_and_rejected_key_sentences(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maker, _ = db_env
    admin = await _insert_user(maker, email="op1-err@example.com", is_admin=True)
    _mock_offline_dns(monkeypatch)

    async def _timeout_caller(*_a: Any) -> tuple[bool, str | None, str]:
        raise TimeoutError("timed out")

    async def _rejected_caller(*_a: Any) -> tuple[bool, str | None, str]:
        raise PermissionError("401 unauthorized")

    async with _api_client(maker, admin) as client:
        monkeypatch.setattr(operator_routes, "_operator_model_caller", _timeout_caller)
        res_to = await client.post(
            "/admin/operator/model-check",
            json={"provider": "local", "base_url": "http://localhost:11434", "model": "llama3.2"},
        )
        assert res_to.status_code == 200 and res_to.json()["ok"] is False
        assert "timed out" in res_to.json()["message"].lower()

        monkeypatch.setattr(operator_routes, "_operator_model_caller", _rejected_caller)
        res_rej = await client.post(
            "/admin/operator/model-check",
            json={
                "provider": "openai_compatible",
                "base_url": "https://openrouter.ai/api/v1",
                "model": "openai/gpt-4o-mini",
                "api_key": "sk-bad-key",
            },
        )
        assert res_rej.status_code == 200 and res_rej.json()["ok"] is False
        assert "rejected" in res_rej.json()["message"].lower()
        assert res_rej.json()["message"] != res_to.json()["message"]
        assert "sk-bad-key" not in json.dumps(res_rej.json())


# --------------------------------------------------------------------------- #
# Section 2: Background jobs
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_section2_background_jobs_run_now_overlap_and_user_key_refusal(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maker, _ = db_env
    admin = await _insert_user(maker, email="op2@example.com", is_admin=True)
    ran_tasks: list[str] = []

    async def _fake_runner(_sf: Any, task_id: str) -> int | None:
        ran_tasks.append(task_id)
        async with maker() as s:
            await s.execute(
                text(
                    "INSERT INTO maintenance_runs (name, started_at, finished_at, ok, rows_touched) "
                    "VALUES (:n, :t, :t, 1, 3)"
                ),
                {"n": task_id, "t": datetime.now(UTC).isoformat()},
            )
            await s.commit()
        return 3

    monkeypatch.setattr(operator_routes, "_job_runner", _fake_runner)

    async with _api_client(maker, admin) as client:
        jobs = (await client.get("/admin/operator/jobs")).json()["items"]
        by_id = {j["task_id"]: j for j in jobs}
        assert by_id["scheduler_heartbeat"]["run_now_allowed"] is True
        assert by_id["user_scheduled_discovery"]["run_now_allowed"] is False

        # Run now refused for job that spends a user's key.
        assert (
            await client.post("/admin/operator/jobs/user_scheduled_discovery/run-now")
        ).status_code == 403
        assert ran_tasks == []

        # Run now works for maintenance/system job.
        ok_run = await client.post("/admin/operator/jobs/scheduler_heartbeat/run-now")
        assert ok_run.status_code == 200 and ok_run.json()["started"] is True
        assert ok_run.json()["rows_touched"] == 3 and ran_tasks == ["scheduler_heartbeat"]

        # Already-running guard starts nothing.
        async with maker() as s:
            ctrl = await s.get(BackgroundJobControl, "scheduler_heartbeat")
            assert ctrl is not None
            ctrl.running_since = datetime.now(UTC)
            await s.commit()

        dup = await client.post("/admin/operator/jobs/scheduler_heartbeat/run-now")
        assert dup.status_code == 200 and dup.json()["already_running"] is True
        assert dup.json()["started"] is False and len(ran_tasks) == 1

        runs_log = (
            await client.get("/admin/operator/jobs/scheduler_heartbeat/runs")
        ).json()
        assert len(runs_log["items"]) >= 1 and runs_log["items"][0]["ok"] is True


@pytest.mark.asyncio
async def test_section2_disabled_job_shows_not_scheduled_and_does_not_start_on_schedule(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
) -> None:
    _, maker, _ = db_env
    admin = await _insert_user(maker, email="op2-dis@example.com", is_admin=True)
    scheduled_calls = 0

    async def _scheduled_exec(_session: AsyncSession) -> int:
        nonlocal scheduled_calls
        scheduled_calls += 1
        return 1

    task = PeriodicTask(
        task_id="verify_jobs_sweep",
        lease_id=8_741_300_008,
        period_seconds=3600,
        scope="maintenance",
        execute=_scheduled_exec,
    )

    async with _api_client(maker, admin) as client:
        disabled = await client.put(
            "/admin/operator/jobs/verify_jobs_sweep", json={"enabled": False}
        )
        assert disabled.status_code == 200
        assert disabled.json()["enabled"] is False
        assert disabled.json()["next_run_label"] == "not scheduled"

        assert await run_periodic_task(maker, task, check_db_enabled=True) is None
        assert scheduled_calls == 0

        await client.put(
            "/admin/operator/jobs/verify_jobs_sweep", json={"enabled": True}
        )
        assert await run_periodic_task(maker, task, check_db_enabled=True) == 1
        assert scheduled_calls == 1


# --------------------------------------------------------------------------- #
# Section 3: Users, invites, deactivate/reactivate, delete+undo+purge, last-admin
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_section3_invites_deactivate_role_and_last_admin_guard(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maker, _ = db_env
    admin = await _insert_user(maker, email="sole-admin@example.com", is_admin=True)
    member = await _insert_user(maker, email="member@example.com", is_admin=False)

    async with maker() as s:
        await update_schedule(s, member.id, enabled=True, cadence_minutes=60)
        await s.commit()

    sent_mails: list[Any] = []
    monkeypatch.setenv("HIREEX_MAIL_HOST", "smtp.example.com")
    monkeypatch.setenv("HIREEX_MAIL_FROM", "noreply@example.com")
    monkeypatch.setattr(
        operator_routes, "_mail_transport", lambda _cfg, msg: sent_mails.append(msg)
    )

    async with _api_client(maker, admin) as client:
        # Last-admin guard blocks demote, deactivate, and delete of sole admin.
        assert (
            await client.post(
                f"/admin/operator/users/{admin.id}/role", json={"role": "user"}
            )
        ).status_code == 409
        assert (
            await client.post(f"/admin/operator/users/{admin.id}/deactivate")
        ).status_code == 409
        assert (
            await client.post(
                f"/admin/operator/users/{admin.id}/delete",
                json={"confirm_email": admin.email, "undo_seconds": 60},
            )
        ).status_code == 409

        # Invite by copyable link & email, then withdraw.
        inv_resp = await client.post(
            "/admin/operator/invites",
            json={"email": "newperson@example.com", "expires_in_hours": 48, "send_email": True},
        )
        assert inv_resp.status_code == 201 and "/welcome?invite=" in inv_resp.json()["invite_url"]
        assert inv_resp.json()["sent_via_email"] is True and len(sent_mails) == 1
        wd = await client.post(f"/admin/operator/invites/{inv_resp.json()['id']}/withdraw")
        assert wd.status_code == 200 and wd.json()["status"] == "withdrawn"

        # Deactivate pauses schedule & keeps data; reactivate restores schedule.
        assert (await client.post(f"/admin/operator/users/{member.id}/deactivate")).status_code == 200
        async with maker() as s:
            sched = await s.get(DiscoverySchedule, member.id)
            assert sched is not None and sched.enabled is False

        assert (await client.post(f"/admin/operator/users/{member.id}/reactivate")).status_code == 200
        async with maker() as s:
            sched = await s.get(DiscoverySchedule, member.id)
            assert sched is not None and sched.enabled is True

        # Promote member -> now sole-admin can be demoted, then restored.
        assert (
            await client.post(f"/admin/operator/users/{member.id}/role", json={"role": "admin"})
        ).status_code == 200
        assert (
            await client.post(f"/admin/operator/users/{admin.id}/role", json={"role": "user"})
        ).status_code == 200


@pytest.mark.asyncio
async def test_section3_delete_undo_restores_and_after_expiry_nothing_remains(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
) -> None:
    _, maker, tmp_root = db_env
    admin = await _insert_user(maker, email="del-admin@example.com", is_admin=True)
    member = await _insert_user(maker, email="del-member@example.com", is_admin=False)

    async with maker() as s:
        await update_schedule(s, member.id, enabled=True, cadence_minutes=60)
        await s.execute(
            text(
                "INSERT INTO job_scores (user_id, job_id, match_score, user_action, user_action_reason) "
                "VALUES (:uid, 10, 88.0, 'applied', 'private note')"
            ),
            {"uid": member.id.hex},
        )
        await s.commit()

    member_root = user_files_root(tmp_root, member.id)
    (member_root / "config").mkdir(parents=True, exist_ok=True)
    (member_root / "cv.txt").write_text("Member CV", encoding="utf-8")

    async with _api_client(maker, admin) as client:
        # Wrong confirmation email rejected.
        assert (
            await client.post(
                f"/admin/operator/users/{member.id}/delete",
                json={"confirm_email": "wrong@example.com", "undo_seconds": 300},
            )
        ).status_code == 400

        # Schedule delete + undo within window restores user, schedule, and data.
        sched_del = await client.post(
            f"/admin/operator/users/{member.id}/delete",
            json={"confirm_email": member.email, "undo_seconds": 300},
        )
        assert sched_del.status_code == 200 and sched_del.json()["state"] == "pending_delete"
        assert member_root.exists()

        undone = await client.post(f"/admin/operator/users/{member.id}/undo-delete")
        assert undone.status_code == 200 and undone.json()["state"] == "active"
        assert member_root.exists()
        async with maker() as s:
            sched = await s.get(DiscoverySchedule, member.id)
            assert sched is not None and sched.enabled is True

        # Schedule delete again and advance past undo window -> permanent purge removes all!
        assert (
            await client.post(
                f"/admin/operator/users/{member.id}/delete",
                json={"confirm_email": member.email, "undo_seconds": 5},
            )
        ).status_code == 200
        future = (datetime.now(UTC) + timedelta(seconds=60)).isoformat()
        purged = await client.post("/admin/operator/users/purge-expired", params={"as_of": future})
        assert purged.status_code == 200 and member.email in purged.json()["purged_emails"]
        assert not member_root.exists()

    async with maker() as s:
        u_row = (
            await s.execute(text("SELECT COUNT(*) FROM users WHERE id = :uid"), {"uid": member.id.hex})
        ).scalar_one()
        s_row = (
            await s.execute(text("SELECT COUNT(*) FROM job_scores WHERE user_id = :uid"), {"uid": member.id.hex})
        ).scalar_one()
        assert u_row == 0 and s_row == 0


# --------------------------------------------------------------------------- #
# Section 4: Per-user pipeline overview, privacy markers, AI & search key refusal
# --------------------------------------------------------------------------- #


async def _seed_sentinel_user_data(
    maker: async_sessionmaker[AsyncSession],
    tmp_root: Path,
    users: tuple[User, ...],
    markers: dict[str, str],
) -> None:
    for u in users:
        root = user_files_root(tmp_root, u.id)
        (root / "config").mkdir(parents=True, exist_ok=True)
        (root / "cv.txt").write_text(f"Resume containing {markers['cv']}", encoding="utf-8")
        (root / "config" / "candidate_profile.toml").write_text(
            f'summary = "{markers["cv"]}"\n', encoding="utf-8"
        )
        async with maker() as s:
            await s.execute(
                text(
                    "INSERT INTO job_scores "
                    "(user_id, job_id, match_score, final_score, reasoning, tailoring_hint, user_action, user_action_reason) "
                    "VALUES (:uid, 100, 91.5, 92.0, :reason, :reason, 'applied', :note)"
                ),
                {"uid": u.id.hex, "reason": markers["score"], "note": markers["note"]},
            )
            await s.commit()


@pytest.mark.asyncio
async def test_section4_privacy_markers_and_user_ai_or_search_key_refusal(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    _, maker, tmp_root = db_env
    admin = await _insert_user(maker, email="op4@example.com", is_admin=True)
    ai_key_user = await _insert_user(maker, email="ai-key@example.com")
    search_key_user = await _insert_user(maker, email="search-key@example.com")
    public_only_user = await _insert_user(maker, email="public-only@example.com")

    markers = {
        "cv": "SENTINEL_CV_TEXT_9911",
        "note": "SENTINEL_PRIVATE_NOTE_8822",
        "score": "SENTINEL_SCORE_REASON_7733",
        "ai_key": "sk-or-SENTINEL_AI_KEY_6644",
        "search_key": "tvly-SENTINEL_SEARCH_KEY_5555",
    }
    await _seed_sentinel_user_data(
        maker, tmp_root, (ai_key_user, search_key_user, public_only_user), markers
    )

    settings_by_user: dict[UUID, dict[str, Any]] = {
        ai_key_user.id: {"backend": "openrouter", "openrouter_api_key": markers["ai_key"]},
        search_key_user.id: {"backend": "none", "tavily_api_key": markers["search_key"]},
        public_only_user.id: {"backend": "none"},
    }
    monkeypatch.setattr(
        "core.admin.operator_service.load_user_settings",
        lambda uid: settings_by_user.get(uid if isinstance(uid, UUID) else UUID(str(uid)), {}),
    )

    async with _api_client(maker, admin) as client:
        # 1. User scoring on own AI key -> absent + 403 refusal.
        ai_pipe = (await client.get(f"/admin/operator/users/{ai_key_user.id}/pipeline")).json()
        assert ai_pipe["can_admin_run_discovery"] is False
        assert "ai key" in (ai_pipe["admin_run_blocked_reason"] or "").lower()
        assert (await client.post(f"/admin/operator/users/{ai_key_user.id}/run-discovery")).status_code == 403

        # 2. User with own search key -> absent + 403 refusal.
        search_pipe = (await client.get(f"/admin/operator/users/{search_key_user.id}/pipeline")).json()
        assert search_pipe["can_admin_run_discovery"] is False
        assert "search key" in (search_pipe["admin_run_blocked_reason"] or "").lower()
        assert (await client.post(f"/admin/operator/users/{search_key_user.id}/run-discovery")).status_code == 403

        # 3. Public-only user -> queues ADMIN_COLLECT, worker skips LLM hook.
        pub_pipe = (await client.get(f"/admin/operator/users/{public_only_user.id}/pipeline")).json()
        assert pub_pipe["can_admin_run_discovery"] is True and pub_pipe["counts"]["postings_tracked"] == 1
        start_resp = await client.post(f"/admin/operator/users/{public_only_user.id}/run-discovery")
        assert start_resp.status_code == 202
        assert start_resp.json()["trigger_kind"] == TriggerKind.ADMIN_COLLECT.value

        hook_called = False

        async def _forbid_hook(*_a: Any) -> None:
            nonlocal hook_called
            hook_called = True

        class _StubAdapter:
            source_name = "remoteok"
            display_label = "Remote OK"

            async def search_jobs(self, **_kw: Any) -> list[dict[str, Any]]:
                return [{"id": 1, "role_title": "Backend Engineer", "company_title": "Kestrel Labs"}]

            def parse_job_listing(self, raw: dict[str, Any]) -> Any:
                return SimpleNamespace(**raw)

        assert (
            await run_worker_iteration(
                maker,
                adapter_loader=lambda _u: [_StubAdapter()],
                posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
                post_ingest_hook=_forbid_hook,
            )
            is not None
        )
        assert hook_called is False

        # 4. Assert ZERO sentinel strings leak into ANY admin endpoint response.
        responses_text = json.dumps(
            [
                (await client.get("/admin/operator/users")).json(),
                ai_pipe,
                search_pipe,
                (await client.get(f"/admin/operator/users/{public_only_user.id}/pipeline")).json(),
                (await client.get("/admin/operator/discovery/monitor")).json(),
                (await client.get("/admin/operator/jobs")).json(),
                (await client.get("/admin/operator/model-check")).json(),
                (await client.get("/admin/operator/audit")).json(),
            ]
        )
        for marker in markers.values():
            assert marker not in responses_text, f"Privacy leak detected: {marker}"

    # 5. User sees plain disclosure and that an admin started their run + when.
    async with _api_client(maker, public_only_user) as user_client:
        vis = (await user_client.get("/me/operator-visibility")).json()
        assert "counts" in vis["summary"].lower()
        assert len(vis["admin_started_runs"]) == 1
        assert vis["admin_started_runs"][0]["queued_at"] is not None


# --------------------------------------------------------------------------- #
# Section 5: Discovery monitor (queue, remove, pause/resume FIFO, source groups)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_section5_discovery_monitor_queue_pause_resume_and_source_failures(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
) -> None:
    _, maker, _ = db_env
    admin = await _insert_user(maker, email="op5@example.com", is_admin=True)
    u1 = await _insert_user(maker, email="q1@example.com")
    u2 = await _insert_user(maker, email="q2@example.com")
    u3 = await _insert_user(maker, email="q3@example.com")
    t0 = datetime(2026, 12, 3, 6, 0, tzinfo=UTC)

    async with maker() as s:
        a1, _ = await enqueue_attempt(s, u1.id, now=t0)
        a2, _ = await enqueue_attempt(s, u2.id, now=t0 + timedelta(seconds=10))
        a3, _ = await enqueue_attempt(s, u3.id, now=t0 + timedelta(seconds=20))
        await s.commit()

    async with _api_client(maker, admin) as client:
        # Queue lists waiting runs in FIFO order.
        mon = (await client.get("/admin/operator/discovery/monitor")).json()
        assert [q["attempt_id"] for q in mon["queue"]] == [
            str(a1.id),
            str(a2.id),
            str(a3.id),
        ]

        # Remove middle waiting run (a2).
        rem = await client.delete(f"/admin/operator/discovery/queue/{a2.id}")
        assert rem.status_code == 200

        # Pause service-wide -> NO new run starts while paused!
        paused = await client.post(
            "/admin/operator/discovery/pause",
            json={"reason": "Upstream board outage"},
        )
        assert paused.status_code == 200
        assert paused.json()["paused"] is True

        async with maker() as s:
            assert await claim_next_queued_attempt(s) is None

        # Resume -> waiting runs start in strict FIFO order (a1, then a3)!
        resumed = await client.post("/admin/operator/discovery/resume")
        assert resumed.status_code == 200
        assert resumed.json()["paused"] is False

        async with maker() as s:
            first_claimed = await claim_next_queued_attempt(s)
            second_claimed = await claim_next_queued_attempt(s)
            await s.commit()
        assert first_claimed == a1.id
        assert second_claimed == a3.id

        # Active run cannot be removed via queue endpoint (must use stop).
        assert (
            await client.delete(f"/admin/operator/discovery/queue/{a1.id}")
        ).status_code == 409

        # Source failures across multiple users group under the failing source!
        class _FailingBoardAdapter:
            source_name = "greenhouse"
            display_label = "Greenhouse"

            async def search_jobs(self, **_kw: Any) -> list[dict[str, Any]]:
                raise ConnectionError("board returned 503")

            def parse_job_listing(self, raw: dict[str, Any]) -> Any:
                return raw

        await execute_attempt(
            maker,
            a1.id,
            adapter_loader=lambda _u: [_FailingBoardAdapter()],
            posting_saver=lambda _s, _j: asyncio.sleep(0, result=0),
        )
        await execute_attempt(
            maker,
            a3.id,
            adapter_loader=lambda _u: [_FailingBoardAdapter()],
            posting_saver=lambda _s, _j: asyncio.sleep(0, result=0),
        )

        mon2 = (await client.get("/admin/operator/discovery/monitor")).json()
        assert len(mon2["source_failures"]) == 1
        grp = mon2["source_failures"][0]
        assert grp["source_name"] == "greenhouse"
        assert grp["affected_users_count"] == 2
        assert grp["failure_count"] == 2
        assert grp["latest_error_category"] == "ConnectionError"


def test_operator_migration_chains_from_0004() -> None:
    mig_path = (
        Path(__file__).resolve().parents[2]
        / "core"
        / "db"
        / "migrations"
        / "versions"
        / "2026_12_03_0005_operator_admin_controls.py"
    )
    spec = importlib.util.spec_from_file_location("mig_op", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "2026_12_03_0005"
    assert mod.down_revision == "2026_12_03_0004"
    src = mig_path.read_text(encoding="utf-8")
    assert "ENABLE ROW LEVEL SECURITY" in src
    assert "admin_collect" in src


@pytest.mark.asyncio
async def test_deactivated_user_blocked_at_auth_and_restored_on_reactivate(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
) -> None:
    from fastapi import HTTPException

    from api.deps.auth import _reject_if_operator_deactivated

    _, maker, _ = db_env
    admin = await _insert_user(maker, email="authop@example.com", is_admin=True)
    member = await _insert_user(maker, email="signin-check@example.com")

    # Active user passes auth gate.
    async with maker() as s:
        await _reject_if_operator_deactivated(s, member.id)

    # Deactivated user is rejected with 401.
    async with _api_client(maker, admin) as client:
        assert (
            await client.post(f"/admin/operator/users/{member.id}/deactivate")
        ).status_code == 200

    async with maker() as s:
        with pytest.raises(HTTPException) as exc_info:
            await _reject_if_operator_deactivated(s, member.id)
        assert exc_info.value.status_code == 401
        assert "deactivated" in str(exc_info.value.detail).lower()

    # Reactivated user passes auth gate again.
    async with _api_client(maker, admin) as client:
        assert (
            await client.post(f"/admin/operator/users/{member.id}/reactivate")
        ).status_code == 200

    async with maker() as s:
        await _reject_if_operator_deactivated(s, member.id)


def _build_preflight_invite_app(
    maker: async_sessionmaker[AsyncSession],
    admin: User,
) -> Any:
    from fastapi import FastAPI

    from api.deps.auth import require_admin
    from api.routes.auth import router as auth_router
    from core.config import Settings, get_settings

    app = FastAPI()
    app.include_router(operator_routes.router, prefix="/admin")
    app.include_router(auth_router)

    async def _db_override() -> Any:
        async with maker() as s:
            yield s

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.local_single_user = False
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test"
        s.admin.ultra_admins = []
        s.resend.api_key = ""
        return s

    app.dependency_overrides[get_db] = _db_override
    app.dependency_overrides[get_settings] = _settings_override
    app.dependency_overrides[require_admin] = lambda: admin
    return app


@pytest.mark.asyncio
async def test_b21_2_invite_token_grants_preflight_signin_and_rejects_expired_or_withdrawn(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B21-2: valid unexpired invite grants preflight sign-in; expired/withdrawn do not."""
    from unittest.mock import AsyncMock, MagicMock
    from urllib.parse import parse_qs, urlsplit

    import respx

    from api.middleware.rate_limiter import _reset_email_limiter

    _, maker, _ = db_env
    admin = await _insert_user(maker, email="inv-op@example.com", is_admin=True)

    async with maker() as s:
        await s.execute(
            text("INSERT INTO app_settings (key, value) VALUES ('mode', '\"preflight\"')")
        )
        await s.commit()

    offline = MagicMock(client=None, connected=False)
    offline.connect = AsyncMock(side_effect=RuntimeError("redis offline"))
    monkeypatch.setattr("core.cache.redis_helper.cache", offline)
    _reset_email_limiter()

    pending_emails: list[str] = []

    async def _fake_upsert_pending(_s: Any, *, email: str, **_kw: Any) -> bool:
        pending_emails.append(email)
        return True

    async def _fake_send_email(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr("api.routes.auth.upsert_pending", _fake_upsert_pending)
    monkeypatch.setattr("api.routes.auth.send_email", _fake_send_email)

    app = _build_preflight_invite_app(maker, admin)

    def _tok(inv: dict[str, Any]) -> str:
        return parse_qs(urlsplit(inv["invite_url"]).query)["invite"][0]

    with respx.mock(assert_all_called=False) as mock:
        otp_route = mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={})
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            valid_inv = (
                await client.post(
                    "/admin/operator/invites",
                    json={"email": "valid@example.com", "expires_in_hours": 24},
                )
            ).json()
            login_inv = (
                await client.post(
                    "/admin/operator/invites",
                    json={"email": "login-token@example.com", "expires_in_hours": 24},
                )
            ).json()
            expired_inv = (
                await client.post(
                    "/admin/operator/invites",
                    json={"email": "expired@example.com", "expires_in_hours": 1},
                )
            ).json()
            withdrawn_inv = (
                await client.post(
                    "/admin/operator/invites",
                    json={"email": "withdrawn@example.com", "expires_in_hours": 24},
                )
            ).json()

            async with maker() as s:
                await s.execute(
                    text(
                        "UPDATE operator_invites SET expires_at = :past "
                        "WHERE email = 'expired@example.com'"
                    ),
                    {"past": datetime.now(UTC) - timedelta(hours=2)},
                )
                await s.commit()
            assert (
                await client.post(
                    f"/admin/operator/invites/{withdrawn_inv['id']}/withdraw"
                )
            ).status_code == 200

            valid_tok, login_tok = _tok(valid_inv), _tok(login_inv)
            expired_tok, withdrawn_tok = _tok(expired_inv), _tok(withdrawn_inv)

            # 1. Before accepting: preflight login hits pending branch, no GoTrue OTP.
            assert (
                await client.post("/auth/login", json={"email": "valid@example.com"})
            ).status_code == 202
            assert otp_route.call_count == 0 and "valid@example.com" in pending_emails

            # 2. Inspect + accept valid invite -> 200, approves email, sends GoTrue OTP.
            assert (await client.get(f"/auth/invite/{valid_tok}")).json()["status"] == "pending"
            assert (
                await client.post("/auth/invite/accept", json={"token": valid_tok})
            ).status_code == 200
            assert otp_route.call_count == 1
            assert (
                await client.post("/auth/login", json={"email": "valid@example.com"})
            ).status_code == 202
            assert otp_route.call_count == 2

            # 3. Direct /auth/login with valid invite_token also redeems and grants sign-in.
            assert (
                await client.post(
                    "/auth/login",
                    json={"email": "login-token@example.com", "invite_token": login_tok},
                )
            ).status_code == 202
            assert otp_route.call_count == 3

            # 4 & 5. Expired and withdrawn invites: 410 on inspect/accept, no OTP on login.
            for email_addr, bad_tok in (
                ("expired@example.com", expired_tok),
                ("withdrawn@example.com", withdrawn_tok),
            ):
                assert (await client.get(f"/auth/invite/{bad_tok}")).status_code == 410
                assert (
                    await client.post("/auth/invite/accept", json={"token": bad_tok})
                ).status_code == 410
                assert (
                    await client.post(
                        "/auth/login",
                        json={"email": email_addr, "invite_token": bad_tok},
                    )
                ).status_code == 202
            assert otp_route.call_count == 3


@pytest.mark.asyncio
async def test_h21_3_deactivated_check_uses_admin_rls_scope_and_fails_closed() -> None:
    """H21-3: under a non-bypass Postgres role, check stamps admin RLS, restores it, and fails closed."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from fastapi import HTTPException

    from api.deps.auth import _reject_if_operator_deactivated

    uid = uuid4()
    deactivated_at = datetime.now(UTC)

    class _RowResult:
        def __init__(self, row: Any = None, scalar: Any = None) -> None:
            self._row = row
            self._scalar = scalar

        def first(self) -> Any:
            return self._row

        def scalar_one_or_none(self) -> Any:
            return self._scalar

    class _NoBypassPgSession:
        """Simulates a PostgreSQL NOBYPASSRLS connection enforcing admin-only RLS."""

        def __init__(self, *, fail_query: bool = False) -> None:
            self.is_admin_guc = ""
            self.fail_query = fail_query
            self.saw_admin_during_select = False

        def get_bind(self) -> Any:
            return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        @asynccontextmanager
        async def begin_nested(self) -> Any:
            saved = self.is_admin_guc
            try:
                yield
            except Exception:
                self.is_admin_guc = saved
                raise

        async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> Any:
            sql = str(stmt)
            if "current_setting('app.current_user_is_admin'" in sql:
                return _RowResult(scalar=self.is_admin_guc)
            if "set_config('app.current_user_is_admin'" in sql:
                if params and "prev" in params:
                    self.is_admin_guc = str(params["prev"])
                elif "'true'" in sql:
                    self.is_admin_guc = "true"
                return _RowResult(scalar=self.is_admin_guc)
            if "FROM user_admin_states" in sql:
                if self.fail_query:
                    raise RuntimeError("permission denied for table user_admin_states")
                self.saw_admin_during_select = self.is_admin_guc == "true"
                # Enforce FORCE RLS: only return the row when admin GUC is 'true'!
                if self.is_admin_guc == "true":
                    return _RowResult(row=(deactivated_at, None))
                return _RowResult(row=None)
            return _RowResult()

    # 1. NOBYPASSRLS role sees deactivated row via admin RLS scope -> blocks with 401 and restores GUC.
    sess = _NoBypassPgSession()
    with pytest.raises(HTTPException) as blocked:
        await _reject_if_operator_deactivated(sess, uid)  # type: ignore[arg-type]
    assert blocked.value.status_code == 401
    assert sess.saw_admin_during_select is True
    assert sess.is_admin_guc == ""

    # 2. DB error on Postgres fails CLOSED (HTTP 503), never lets the user through.
    broken = _NoBypassPgSession(fail_query=True)
    with pytest.raises(HTTPException) as failed_closed:
        await _reject_if_operator_deactivated(broken, uid)  # type: ignore[arg-type]
    assert failed_closed.value.status_code == 503
    assert broken.is_admin_guc == ""


@pytest.mark.asyncio
async def test_periodic_expired_user_purge_runs_on_schedule(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession], Path],
) -> None:
    """Expired pending-delete accounts are purged by the scheduled periodic task."""
    from core.discovery.periodic import load_periodic_tasks, run_periodic_task

    _, maker, _ = db_env
    admin = await _insert_user(maker, email="sched-op@example.com", is_admin=True)
    expired_user = await _insert_user(maker, email="gone-sched@example.com")
    active_undo_user = await _insert_user(maker, email="still-undo@example.com")

    async with _api_client(maker, admin) as client:
        assert (
            await client.post(
                f"/admin/operator/users/{expired_user.id}/delete",
                json={"confirm_email": expired_user.email, "undo_seconds": 60},
            )
        ).status_code == 200
        assert (
            await client.post(
                f"/admin/operator/users/{active_undo_user.id}/delete",
                json={"confirm_email": active_undo_user.email, "undo_seconds": 3600},
            )
        ).status_code == 200

    # Move expired_user's delete_after_at into the past.
    async with maker() as s:
        st = await s.get(UserAdminState, expired_user.id)
        assert st is not None
        st.delete_after_at = datetime.now(UTC) - timedelta(minutes=5)
        await s.commit()

    # Run the registered periodic task (NOT list_operator_users / purge-expired).
    task = next(
        t for t in load_periodic_tasks() if t["task_id"] == "expired_user_purge"
    )
    assert task["scope"] == "maintenance"
    purged_count = await run_periodic_task(maker, task)
    assert purged_count == 1

    async with maker() as s:
        remaining = {
            row[0]
            for row in (await s.execute(text("SELECT email FROM users"))).all()
        }
        assert expired_user.email not in remaining
        assert active_undo_user.email in remaining
        assert admin.email in remaining
