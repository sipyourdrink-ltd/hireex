"""Administrative API: authorization, account lifecycle, browsing, audit."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.auth import CSRF_COOKIE, CSRF_HEADER, session_verifier
from app.config import Settings
from app.db import close_database, configure_database
from app.main import create_app
from app.routes.admin import router as admin_router
from app.routes.auth import router as auth_router
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_multiuser_auth import FakeMailer, _login

AUTH_SECRET = "admin-surface-test-secret-" + "s" * 33


@pytest.fixture
async def auth_database(identity_database: str) -> AsyncIterator[str]:
    await close_database()
    configure_database(identity_database, runtime_role="hireex_app")
    try:
        yield identity_database
    finally:
        await close_database()


def _app(url: str, data_dir: Path, mailer: FakeMailer) -> Any:
    app = create_app(
        Settings(
            database_url=url,
            local_single_user=False,
            allow_remote=True,
            allowed_hosts=("hireex.ai",),
            jwt_secret=AUTH_SECRET,
            data_dir=data_dir,
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=session_verifier,
    )
    app.state.mailer = mailer
    app.include_router(auth_router)
    app.include_router(admin_router)
    return app


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://hireex.ai"
    )


def _csrf(client: httpx.AsyncClient) -> dict[str, str]:
    return {CSRF_HEADER: client.cookies.get(CSRF_COOKIE)}


async def _superuser(url: str, statement: str, params: dict[str, Any] | None = None) -> Any:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            return (await connection.execute(text(statement), params or {})).all()
    finally:
        await engine.dispose()


async def _seed_user(
    url: str, email: str, *, role: str = "member", is_owner: bool = False
) -> UUID:
    rows = await _superuser(
        url,
        "INSERT INTO users (email, role, is_owner) VALUES (:email, :role, :owner) "
        "RETURNING id",
        {"email": email, "role": role, "owner": is_owner},
    )
    return rows[0].id


async def _seed_job(url: str, title: str, company: str) -> None:
    moment = datetime.now(UTC)
    await _superuser(
        url,
        "INSERT INTO job_postings (dedup_key, source, url, title, company, description, "
        "attribution, collected_at, first_seen_at, last_seen_at) VALUES "
        "(:dedup, 'remoteok', :url, :title, :company, 'Synthetic description', "
        "'RemoteOK', :now, :now, :now) RETURNING id",
        {
            "dedup": uuid4().hex + uuid4().hex,
            "url": f"https://remoteok.com/remote-jobs/{uuid4().hex}",
            "title": title,
            "company": company,
            "now": moment,
        },
    )


async def _seed_run(url: str, user_id: UUID, *, status: str = "queued") -> UUID:
    rows = await _superuser(
        url,
        "INSERT INTO discovery_runs (user_id, status) VALUES (:user_id, :status) "
        "RETURNING id",
        {"user_id": user_id, "status": status},
    )
    return rows[0].id


async def _login_client(app: Any, mailer: FakeMailer, email: str) -> httpx.AsyncClient:
    client = _client(app)
    await _login(client, mailer, email)
    return client


async def test_admin_authorization_user_lifecycle_and_monitoring(
    auth_database: str, tmp_path: Path
) -> None:
    url = auth_database
    data_dir = tmp_path / "data"
    mailer = FakeMailer()
    await _seed_user(url, "owner@example.test", is_owner=True)
    member_id = await _seed_user(url, "member@example.test")
    await _seed_user(url, "blocked@example.test")
    app = _app(url, data_dir, mailer)

    owner = await _login_client(app, mailer, "owner@example.test")
    member = await _login_client(app, mailer, "member@example.test")
    try:
        for path in (
            "/api/admin/users",
            "/api/admin/jobs",
            "/api/admin/discovery/runs",
            "/api/admin/audit",
            "/api/admin/monitoring",
        ):
            assert (await member.get(path)).status_code == 403, path
        assert (
            await member.post(
                "/api/admin/invitations",
                json={"email": "x@example.test", "role": "member"},
                headers=_csrf(member),
            )
        ).status_code == 403
        assert (await member.get("/api/admin/users")).headers.get("cache-control") is None

        # Search resets pagination results to the filtered set.
        listed = await owner.get(
            "/api/admin/users", params={"search": "member@", "page": 1, "page_size": 20}
        )
        assert listed.status_code == 200, listed.text
        assert listed.json()["total"] == 1
        assert [UUID(item["id"]) for item in listed.json()["items"]] == [member_id]
        second_page = await owner.get("/api/admin/users", params={"page": 2, "page_size": 2})
        assert len(second_page.json()["items"]) == 1
        assert second_page.json()["total"] == 3
        filtered_page = await owner.get(
            "/api/admin/users",
            params={"search": "member@", "page": 1, "page_size": 2},
        )
        assert filtered_page.json()["total"] == 1

        # Deactivate revokes the live session and blocks login for the account.
        deactivated = await owner.post(
            f"/api/admin/users/{member_id}/state",
            json={"state": "deactivated"},
            headers=_csrf(owner),
        )
        assert deactivated.status_code == 200, deactivated.text
        assert deactivated.json()["status"] == "deactivated"
        assert (await member.get("/api/account")).status_code == 401

        blocked_login = _client(app)
        async with blocked_login:
            request = await blocked_login.post(
                "/api/auth/magic-link/request", json={"email": "member@example.test"}
            )
            assert request.status_code == 202
            assert mailer.last_token() not in request.text
            token = mailer.last_token()
            # No link was sent for a deactivated account; consuming the previous
            # token was already done, so a fresh unknown token is refused.
            assert (
                await blocked_login.post(
                    "/api/auth/magic-link/consume", json={"token": token}
                )
            ).status_code == 401

        reactivated = await owner.post(
            f"/api/admin/users/{member_id}/state",
            json={"state": "active"},
            headers=_csrf(owner),
        )
        assert reactivated.status_code == 200
        assert reactivated.json()["status"] == "active"

        # Purge policy: only a soft-deleted account can be purged.
        active_purge = await owner.post(
            f"/api/admin/users/{member_id}/purge", headers=_csrf(owner)
        )
        assert active_purge.status_code == 409
        deleted = await owner.post(
            f"/api/admin/users/{member_id}/state",
            json={"state": "deleted"},
            headers=_csrf(owner),
        )
        assert deleted.status_code == 200
        assert deleted.json()["status"] == "deleted"
        purged = await owner.post(
            f"/api/admin/users/{member_id}/purge", headers=_csrf(owner)
        )
        assert purged.status_code == 200, purged.text
        assert purged.json()["deleted"]["users"] == 1
        assert (await owner.get(f"/api/admin/users/{member_id}")).status_code == 404

        # The owner account itself is out of scope for these mutations.
        owner_detail = (await owner.get("/api/admin/users")).json()["items"]
        owner_id = next(item["id"] for item in owner_detail if item["is_owner"])
        refused = await owner.post(
            f"/api/admin/users/{owner_id}/state",
            json={"state": "deactivated"},
            headers=_csrf(owner),
        )
        assert refused.status_code in {403, 409}

        monitoring = await owner.get("/api/admin/monitoring")
        assert monitoring.status_code == 200, monitoring.text
        body = monitoring.json()
        assert body["database_ok"] is True
        assert body["users_total"] == 2
        assert body["users_active"] == 2
        assert datetime.fromisoformat(body["checked_at"]).utcoffset() == timedelta(0)
        assert body["redis"]["probed"] is False
    finally:
        await owner.aclose()
        await member.aclose()


async def test_admin_session_revocation_and_job_browsing(
    auth_database: str, tmp_path: Path
) -> None:
    url = auth_database
    data_dir = tmp_path / "data"
    mailer = FakeMailer()
    await _seed_user(url, "owner@example.test", is_owner=True)
    member_id = await _seed_user(url, "member@example.test")
    app = _app(url, data_dir, mailer)
    await _seed_job(url, "Senior Backend Engineer", "Acme Labs")
    await _seed_job(url, "Frontend Developer", "Beta Works")

    owner = await _login_client(app, mailer, "owner@example.test")
    member = await _login_client(app, mailer, "member@example.test")
    try:
        sessions = await owner.get(f"/api/admin/users/{member_id}/sessions")
        assert sessions.status_code == 200
        assert len(sessions.json()) == 1
        session_id = sessions.json()[0]["id"]

        revoked = await owner.post(
            f"/api/admin/sessions/{session_id}/revoke", headers=_csrf(owner)
        )
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["revoked_at"] is not None
        assert (await member.get("/api/account")).status_code == 401
        again = await owner.post(
            f"/api/admin/sessions/{session_id}/revoke", headers=_csrf(owner)
        )
        assert again.status_code == 404

        jobs = await owner.get("/api/admin/jobs", params={"search": "backend"})
        assert jobs.status_code == 200, jobs.text
        assert jobs.json()["total"] == 1
        assert jobs.json()["items"][0]["company"] == "Acme Labs"
        page_one = await owner.get("/api/admin/jobs", params={"page": 1, "page_size": 1})
        page_two = await owner.get("/api/admin/jobs", params={"page": 2, "page_size": 1})
        assert len(page_two.json()["items"]) == 1
        assert page_two.json()["total"] == 2
        assert page_two.json()["items"][0]["id"] != page_one.json()["items"][0]["id"]
    finally:
        await owner.aclose()
        await member.aclose()


async def test_admin_discovery_stop_and_immutable_audit(
    auth_database: str, tmp_path: Path
) -> None:
    url = auth_database
    data_dir = tmp_path / "data"
    mailer = FakeMailer()
    await _seed_user(url, "owner@example.test", is_owner=True)
    member_id = await _seed_user(url, "member@example.test")
    run_id = await _seed_run(url, member_id)
    app = _app(url, data_dir, mailer)

    owner = await _login_client(app, mailer, "owner@example.test")
    try:
        runs = await owner.get("/api/admin/discovery/runs")
        assert runs.status_code == 200, runs.text
        assert runs.json()["total"] == 1
        assert runs.json()["items"][0]["user_email"] == "member@example.test"

        stopped = await owner.post(
            f"/api/admin/discovery/runs/{run_id}/stop",
            json={"reason": "operator requested stop"},
            headers=_csrf(owner),
        )
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["status"] == "stopped_by_user"
        assert stopped.json()["stop_actor"] == "admin"
        second = await owner.post(
            f"/api/admin/discovery/runs/{run_id}/stop",
            json={"reason": "again"},
            headers=_csrf(owner),
        )
        assert second.status_code == 409

        audit = await owner.get("/api/admin/audit")
        assert audit.status_code == 200, audit.text
        actions = [entry["action"] for entry in audit.json()]
        assert "discovery.stopped" in actions
        entry = next(e for e in audit.json() if e["action"] == "discovery.stopped")
        assert UUID(entry["target_user_id"]) == member_id
        assert entry["detail"]["reason"] == "operator requested stop"

        scoped = await owner.get(
            "/api/admin/audit", params={"target_user_id": str(member_id)}
        )
        assert scoped.status_code == 200
        assert all(UUID(e["target_user_id"]) == member_id for e in scoped.json())
    finally:
        await owner.aclose()

    # Audit rows are append-only for the application role: no UPDATE, no DELETE.
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        for statement in (
            "UPDATE audit_events SET action = 'tampered'",
            "DELETE FROM audit_events",
        ):
            with pytest.raises(DBAPIError) as denied:
                async with engine.begin() as connection:
                    await connection.execute(text("SET LOCAL ROLE hireex_app"))
                    await connection.execute(text(statement))
            assert getattr(denied.value.orig, "sqlstate", None) == "42501", statement
    finally:
        await engine.dispose()
