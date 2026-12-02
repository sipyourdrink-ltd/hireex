"""Unit tests for calm, opt-in notifications (Part C1, items 1-6)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
import importlib.util
from pathlib import Path
from typing import Any
from uuid import uuid4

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
from core.alerts.mailer import OperatorMailConfig
from core.alerts.models import (
    AlertEntry,
    AlertPreferences,
    EmailFrequency,
    MailDeliveryAttempt,
)
from core.alerts.service import (
    FitPostingHighlight,
    record_discovery_issue,
    record_good_postings_summary,
    record_tracked_posting_closed,
    send_due_email_summary,
    update_preferences,
)
from core.alerts.tokens import mint_stop_email_token
from core.config import get_settings
from core.db.models import User


def _create_sqlite_tables(sync_conn: Any) -> None:
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS users ("
            "id CHAR(32) PRIMARY KEY, "
            "email VARCHAR(320) NOT NULL UNIQUE, "
            "is_admin BOOLEAN NOT NULL DEFAULT 0"
            ")"
        )
    )
    tables: list[Table] = [
        AlertPreferences.__table__,  # type: ignore[list-item]
        AlertEntry.__table__,  # type: ignore[list-item]
        MailDeliveryAttempt.__table__,  # type: ignore[list-item]
    ]
    SQLModel.metadata.create_all(sync_conn, tables=tables)


@pytest.fixture
async def db_env() -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession]]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(_create_sqlite_tables)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield engine, maker
    finally:
        await engine.dispose()


async def _insert_user(
    maker: async_sessionmaker[AsyncSession],
    *,
    email: str,
    is_admin: bool = False,
) -> User:
    uid = uuid4()
    async with maker() as s:
        await s.execute(
            text("INSERT INTO users (id, email, is_admin) VALUES (:id, :email, :adm)"),
            {"id": uid.hex, "email": email, "adm": 1 if is_admin else 0},
        )
        await s.commit()
    return User(id=uid, email=email, is_admin=is_admin)


@asynccontextmanager
async def _api_client(
    maker: async_sessionmaker[AsyncSession],
    user: User | None,
) -> AsyncIterator[httpx.AsyncClient]:
    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    if user is not None:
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
# Item 1: Silence is the default; off queues nothing and sends nothing
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item1_off_by_default_queues_nothing_and_sends_nothing(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="quiet@example.com")

    async with _api_client(maker, user) as client:
        prefs = (await client.get("/alerts/preferences")).json()
        assert prefs["enabled"] is False
        assert prefs["email_frequency"] == "never"

    sent: list[EmailMessage] = []
    mail_cfg = OperatorMailConfig(
        host="mail.example.com",
        from_address="noreply@example.com",
    )
    async with maker() as s:
        e1 = await record_good_postings_summary(
            s,
            user.id,
            [FitPostingHighlight(1, "Backend Engineer", "Kestrel Labs", 92.0)],
        )
        e2 = await record_discovery_issue(
            s,
            user.id,
            problem_key="board_down",
            action_hint="Check Sources & AI.",
        )
        e3 = await record_tracked_posting_closed(
            s,
            user.id,
            posting_id=1,
            role_title="Backend Engineer",
            company_title="Kestrel Labs",
        )
        mail_res = await send_due_email_summary(
            s,
            user_id=user.id,
            to_address=user.email,
            signing_secret="test-secret-key",
            public_origin="http://localhost:3000",
            mail_config=mail_cfg,
            transport=lambda _cfg, msg: sent.append(msg),
        )
        await s.commit()

    assert e1 is None
    assert e2 is None
    assert e3 is None
    assert mail_res.sent is False
    assert sent == []


# --------------------------------------------------------------------------- #
# Item 2: Separate topics, single summary for postings, once-per-problem dedup
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item2_topics_independent_summary_and_dedup_and_calm_tone(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="topics@example.com")

    async with maker() as s:
        await update_preferences(
            s,
            user.id,
            enabled=True,
            topic_good_postings=True,
            topic_discovery_issue=True,
            topic_tracked_closed=False,
        )
        postings = [
            FitPostingHighlight(1, "Role Low", "Bramble Systems", 72.0),
            FitPostingHighlight(2, "Role Top", "Kestrel Labs", 95.0),
            FitPostingHighlight(3, "Role Second", "Linden Forge", 88.0),
            FitPostingHighlight(4, "Role Third", "Osprey Cloud", 84.0),
            FitPostingHighlight(5, "Role Fifth", "Alder Metrics", 70.0),
        ]
        summary = await record_good_postings_summary(s, user.id, postings)
        # Discovery problem emitted once per problem_key.
        d1 = await record_discovery_issue(
            s,
            user.id,
            problem_key="dns_timeout",
            action_hint="Review your enabled sources and try again.",
        )
        d2 = await record_discovery_issue(
            s,
            user.id,
            problem_key="dns_timeout",
            action_hint="Review your enabled sources and try again.",
        )
        # Tracked closed topic is disabled -> None.
        closed = await record_tracked_posting_closed(
            s,
            user.id,
            posting_id=99,
            role_title="Staff Engineer",
            company_title="Cobalt Meadow",
        )
        await s.commit()

    assert summary is not None
    # Leads with highest-fit posting first and states how many more remain.
    assert "Role Top at Kestrel Labs" in summary.body
    assert "2 more postings" in summary.body
    assert "!" not in summary.title and "!" not in summary.body

    assert d1 is not None
    assert d2 is None
    assert "!" not in d1.body
    assert closed is None


# --------------------------------------------------------------------------- #
# Item 3: Email frequency, quiet hours, once-per-period, no default mail host
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item3_email_respects_no_default_config_quiet_hours_and_period_cap(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="digest@example.com")

    # Default OperatorMailConfig ships NO host, sender, reply-to, or provider.
    default_cfg = OperatorMailConfig()
    assert default_cfg.host == ""
    assert default_cfg.from_address == ""
    assert default_cfg.reply_to == ""
    assert default_cfg.is_configured is False

    async with maker() as s:
        await update_preferences(
            s,
            user.id,
            enabled=True,
            email_frequency=EmailFrequency.DAILY.value,
            quiet_start_hour=22,
            quiet_end_hour=8,
            timezone="UTC",
        )
        await record_good_postings_summary(
            s,
            user.id,
            [FitPostingHighlight(10, "Platform Engineer", "Kestrel Labs", 91.0)],
        )

        # Unconfigured operator mail sends nothing.
        no_cfg_res = await send_due_email_summary(
            s,
            user_id=user.id,
            to_address=user.email,
            signing_secret="secret-xyz",
            public_origin="http://localhost:3000",
            mail_config=default_cfg,
            now=datetime(2026, 12, 2, 14, 0, tzinfo=UTC),
        )
        assert no_cfg_res.sent is False
        assert no_cfg_res.configured is False

        configured_cfg = OperatorMailConfig(
            host="smtp.example.com",
            from_address="alerts@example.com",
        )
        sent: list[EmailMessage] = []

        # Quiet hours (23:00 UTC inside 22..08) defers sending.
        quiet_res = await send_due_email_summary(
            s,
            user_id=user.id,
            to_address=user.email,
            signing_secret="secret-xyz",
            public_origin="http://localhost:3000",
            mail_config=configured_cfg,
            transport=lambda _c, m: sent.append(m),
            now=datetime(2026, 12, 2, 23, 0, tzinfo=UTC),
        )
        assert quiet_res.sent is False
        assert sent == []

        # Outside quiet hours (14:00 UTC) sends exactly one summary with stop link.
        t_send = datetime(2026, 12, 2, 14, 0, tzinfo=UTC)
        ok_res = await send_due_email_summary(
            s,
            user_id=user.id,
            to_address=user.email,
            signing_secret="secret-xyz",
            public_origin="http://localhost:3000",
            mail_config=configured_cfg,
            transport=lambda _c, m: sent.append(m),
            now=t_send,
        )
        assert ok_res.sent is True
        assert len(sent) == 1
        body = sent[0].get_content()
        assert "/notifications/stopped?token=" in body
        assert "!" not in body

        # Second attempt in the same 24h daily period is blocked.
        second_res = await send_due_email_summary(
            s,
            user_id=user.id,
            to_address=user.email,
            signing_secret="secret-xyz",
            public_origin="http://localhost:3000",
            mail_config=configured_cfg,
            transport=lambda _c, m: sent.append(m),
            now=t_send + timedelta(hours=3),
        )
        assert second_res.sent is False
        assert len(sent) == 1
        await s.commit()


# --------------------------------------------------------------------------- #
# Item 4: In-app list newest first, paging, mark one done, mark all done
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item4_in_app_list_paging_and_mark_done_actions(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="reader@example.com")
    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

    async with maker() as s:
        await update_preferences(s, user.id, enabled=True)
        a1 = await record_good_postings_summary(
            s,
            user.id,
            [FitPostingHighlight(1, "First Role", "Kestrel Labs", 80.0)],
            now=t0,
        )
        a2 = await record_discovery_issue(
            s,
            user.id,
            problem_key="p1",
            action_hint="Check Sources & AI.",
            now=t0 + timedelta(hours=1),
        )
        a3 = await record_tracked_posting_closed(
            s,
            user.id,
            posting_id=1,
            role_title="First Role",
            company_title="Kestrel Labs",
            now=t0 + timedelta(hours=2),
        )
        await s.commit()
    assert a1 is not None and a2 is not None and a3 is not None

    async with _api_client(maker, user) as client:
        page1 = (await client.get("/alerts?limit=2&offset=0")).json()
        assert page1["total"] == 3
        assert page1["has_more"] is True
        assert [item["id"] for item in page1["items"]] == [str(a3.id), str(a2.id)]
        assert page1["items"][0]["target_path"] == "/applications"

        one_done = await client.post(f"/alerts/{a3.id}/done")
        assert one_done.status_code == 200
        assert one_done.json()["done_at"] is not None

        all_done = await client.post("/alerts/done-all")
        assert all_done.status_code == 200
        assert all_done.json()["marked_done"] == 2


# --------------------------------------------------------------------------- #
# Item 5: One-click stop e-mail without signing in
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item5_one_click_stop_email_works_without_signin(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maker = db_env
    user = await _insert_user(maker, email="stopme@example.com")

    async with maker() as s:
        await update_preferences(
            s,
            user.id,
            enabled=True,
            email_frequency=EmailFrequency.WEEKLY.value,
        )
        await s.commit()

    test_secret = "unit-test-signing-key-example"
    monkeypatch.setattr(get_settings().auth, "jwt_secret", test_secret)
    token = mint_stop_email_token(user.id, test_secret)

    # Call public route with NO auth override / NO cookie / NO bearer header.
    async with _api_client(maker, user=None) as anon_client:
        resp = await anon_client.get(f"/alerts/stop-email?token={token}")
        assert resp.status_code == 200
        body = resp.json()
        assert body["stopped"] is True
        assert "!" not in body["message"]

    # Confirm user's email_frequency is now 'never'.
    async with _api_client(maker, user=user) as authed_client:
        prefs = (await authed_client.get("/alerts/preferences")).json()
        assert prefs["email_frequency"] == "never"


# --------------------------------------------------------------------------- #
# Item 6: Operator outgoing-mail health in one sentence + time + logs
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_item6_operator_mail_health(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, maker = db_env
    admin = await _insert_user(maker, email="admin-mail@example.com", is_admin=True)
    monkeypatch.delenv("HIREEX_MAIL_HOST", raising=False)
    monkeypatch.delenv("HIREEX_MAIL_FROM", raising=False)

    async with _api_client(maker, admin) as client:
        unconf = (await client.get("/admin/alerts/mail-health")).json()
        assert unconf["configured"] is False
        assert unconf["working"] is False
        assert "not configured" in unconf["summary"].lower()
        assert unconf["logs_hint"]

    monkeypatch.setenv("HIREEX_MAIL_HOST", "smtp.example.com")
    monkeypatch.setenv("HIREEX_MAIL_FROM", "alerts@example.com")
    async with maker() as s:
        s.add(
            MailDeliveryAttempt(
                user_id=admin.id,
                ok=True,
                summary_message="Outgoing mail delivered normally.",
                attempted_at=datetime(2026, 12, 2, 15, 30, tzinfo=UTC),
            )
        )
        await s.commit()

    async with _api_client(maker, admin) as client:
        healthy = (await client.get("/admin/alerts/mail-health")).json()
        assert healthy["configured"] is True
        assert healthy["working"] is True
        assert healthy["last_attempt_at"] is not None
        assert "working normally" in healthy["summary"].lower()


def test_alerts_migration_chains_from_discovery_migration() -> None:
    mig_path = (
        Path(__file__).resolve().parents[2]
        / "core"
        / "db"
        / "migrations"
        / "versions"
        / "2026_12_02_0002_user_alerts.py"
    )
    spec = importlib.util.spec_from_file_location("mig_alerts", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "2026_12_02_0002"
    assert mod.down_revision == "2026_12_02_0001"
