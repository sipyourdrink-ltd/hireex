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
from sqlalchemy.pool import StaticPool
from sqlmodel import SQLModel

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.main import app
from api.routes.alerts import get_stop_email_session_factory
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
async def db_env(
    tmp_path: Path,
) -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession]]]:
    # A file, not ``:memory:``: the attempt executor cancels its watcher
    # task when the work finishes, and a query cancelled mid-flight
    # invalidates the pooled connection. A fresh ``:memory:`` connection
    # is an empty database ("no such table"); a file keeps the schema.
    # StaticPool keeps the single shared connection the tests had before.
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'alerts.db'}",
        poolclass=StaticPool,
    )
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
    app.dependency_overrides[get_stop_email_session_factory] = lambda: maker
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
        app.dependency_overrides.pop(get_stop_email_session_factory, None)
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
        / "2026_12_03_0002_user_alerts.py"
    )
    spec = importlib.util.spec_from_file_location("mig_alerts", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "2026_12_03_0002"
    assert mod.down_revision == "2026_12_03_0001"
    src = mig_path.read_text(encoding="utf-8")
    assert "emailed_at" in src
    assert "ENABLE ROW LEVEL SECURITY" in src
    assert "unique=True" in src


def _init_wired_alert_db(sync_conn: Any) -> None:
    from core.discovery.models import (
        DiscoveryAttempt,
        DiscoveryAttemptEvent,
        DiscoverySchedule,
    )

    _create_sqlite_tables(sync_conn)
    sync_conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS user_job_actions ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "user_id CHAR(32) NOT NULL, "
            "job_id INTEGER NOT NULL, "
            "action VARCHAR(32) NOT NULL)"
        )
    )
    SQLModel.metadata.create_all(
        sync_conn,
        tables=[
            DiscoverySchedule.__table__,  # type: ignore[list-item]
            DiscoveryAttempt.__table__,  # type: ignore[list-item]
            DiscoveryAttemptEvent.__table__,  # type: ignore[list-item]
        ],
    )


@pytest.mark.asyncio
async def test_b8_1_wired_producers_and_scheduled_summary_sender_with_fake_mail(
    tmp_path: Path,
) -> None:
    import asyncio
    from types import SimpleNamespace

    from core.alerts.models import AlertKind
    from core.alerts.service import (
        list_alerts,
        notify_tracked_posting_closed,
        run_due_email_summaries,
    )
    from core.discovery.executor import execute_attempt
    from core.discovery.periodic import load_periodic_tasks
    from core.discovery.service import enqueue_attempt

    assert "alert_email_summaries" in {t["task_id"] for t in load_periodic_tasks()}

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'alerts_wired.sqlite3'}")
    async with engine.begin() as conn:
        await conn.run_sync(_init_wired_alert_db)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    try:
        opted_in = await _insert_user(maker, email="wired-on@example.com")
        opted_out = await _insert_user(maker, email="wired-off@example.com")

        async with maker() as s:
            await update_preferences(
                s,
                opted_in.id,
                enabled=True,
                email_frequency=EmailFrequency.DAILY.value,
                quiet_start_hour=22,
                quiet_end_hour=8,
                timezone="UTC",
            )
            a_ok, _ = await enqueue_attempt(s, opted_in.id)
            a_off, _ = await enqueue_attempt(s, opted_out.id)
            await s.execute(
                text(
                    "INSERT INTO user_job_actions (user_id, job_id, action) "
                    "VALUES (:uid, 777, 'applied')"
                ),
                {"uid": opted_in.id.hex},
            )
            await s.commit()

        class _SingleJobAdapter:
            source_name = "remoteok"
            display_label = "Remote OK"

            async def search_jobs(self, **_kw: Any) -> list[dict[str, Any]]:
                return [{"id": 101, "role_title": "Staff Python Engineer", "company_title": "Kestrel Labs"}]

            def parse_job_listing(self, raw: dict[str, Any]) -> Any:
                return SimpleNamespace(**raw)

        for aid in (a_ok.id, a_off.id):
            await execute_attempt(
                maker,
                aid,
                adapter_loader=lambda _u: [_SingleJobAdapter()],
                posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
            )

        async with maker() as s:
            a_fail, _ = await enqueue_attempt(s, opted_in.id)
            await s.commit()

        await execute_attempt(
            maker,
            a_fail.id,
            adapter_loader=lambda _u: (_ for _ in ()).throw(RuntimeError("boom")),
            posting_saver=lambda _s, _j: asyncio.sleep(0, result=0),
        )

        async with maker() as s:
            assert (
                await notify_tracked_posting_closed(
                    s,
                    job_id=777,
                    role_title="Principal Data Engineer",
                    company_title="Bramble Systems",
                )
                == 1
            )
            await s.commit()

            in_alerts, in_total = await list_alerts(s, opted_in.id)
            off_alerts, off_total = await list_alerts(s, opted_out.id)
            assert in_total == 3
            assert {a.kind for a in in_alerts} == {
                AlertKind.GOOD_POSTINGS_SUMMARY.value,
                AlertKind.DISCOVERY_ISSUE.value,
                AlertKind.TRACKED_CLOSED.value,
            }
            assert off_total == 0 and off_alerts == []

        cfg = OperatorMailConfig(host="smtp.example.com", from_address="alerts@example.com")
        sent_messages: list[Any] = []
        async with maker() as s:
            assert (
                await run_due_email_summaries(
                    s,
                    mail_config=cfg,
                    signing_secret="test-secret-123",
                    public_origin="http://localhost:3000",
                    transport=lambda _c, msg: sent_messages.append(msg),
                    now=datetime(2026, 12, 2, 23, 0, tzinfo=UTC),
                )
                == 0
            )
            assert (
                await run_due_email_summaries(
                    s,
                    mail_config=cfg,
                    signing_secret="test-secret-123",
                    public_origin="http://localhost:3000",
                    transport=lambda _c, msg: sent_messages.append(msg),
                    now=datetime(2026, 12, 2, 11, 0, tzinfo=UTC),
                )
                == 1
            )
            await s.commit()
            assert len(sent_messages) == 1
            assert sent_messages[0]["To"] == "wired-on@example.com"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_f8_1_and_f8_2_no_repeat_summary_exact_count_and_recurrence_after_done(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    from core.alerts.service import mark_alert_done

    _, maker = db_env
    user = await _insert_user(maker, email="dedup-count@example.com")
    t0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)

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
        # F8-1: Create 12 pending alerts -> summary must report exact "7 more items".
        for idx in range(12):
            await record_good_postings_summary(
                s,
                user.id,
                [FitPostingHighlight(idx + 1, f"Role {idx + 1}", "Kestrel Labs", 85.0)],
                now=t0 + timedelta(minutes=idx),
            )
        await s.commit()

        cfg = OperatorMailConfig(host="smtp.example.com", from_address="alerts@example.com")
        sent: list[Any] = []
        r1 = await send_due_email_summary(
            s,
            user_id=user.id,
            to_address=user.email,
            signing_secret="secret-f8",
            public_origin="http://localhost:3000",
            mail_config=cfg,
            transport=lambda _c, m: sent.append(m),
            now=t0 + timedelta(hours=1),
        )
        assert r1.sent is True
        assert "7 more items" in sent[0].get_content()

        # Next day with NO new alerts: already-emailed items must NOT repeat!
        r2 = await send_due_email_summary(
            s,
            user_id=user.id,
            to_address=user.email,
            signing_secret="secret-f8",
            public_origin="http://localhost:3000",
            mail_config=cfg,
            transport=lambda _c, m: sent.append(m),
            now=t0 + timedelta(days=2),
        )
        assert r2.sent is False
        assert len(sent) == 1

        # F8-2: Discovery issue deduplicates while pending, then recurs after marked done.
        d1 = await record_discovery_issue(
            s, user.id, problem_key="board_down", action_hint="Check Sources."
        )
        d_dup = await record_discovery_issue(
            s, user.id, problem_key="board_down", action_hint="Check Sources."
        )
        assert d1 is not None
        assert d_dup is None

        await mark_alert_done(s, user.id, d1.id)
        d_recur = await record_discovery_issue(
            s, user.id, problem_key="board_down", action_hint="Board failed again."
        )
        assert d_recur is not None
        assert d_recur.id != d1.id
        await s.commit()


@pytest.mark.asyncio
async def test_b8_2_stop_email_verifies_token_before_opening_privileged_session(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.db.engine import get_maintenance_session

    assert get_stop_email_session_factory() is get_maintenance_session

    _, maker = db_env
    user_a = await _insert_user(maker, email="stop-a@example.com")
    user_b = await _insert_user(maker, email="stop-b@example.com")

    async with maker() as s:
        await update_preferences(
            s, user_a.id, enabled=True, email_frequency=EmailFrequency.DAILY.value
        )
        await update_preferences(
            s, user_b.id, enabled=True, email_frequency=EmailFrequency.WEEKLY.value
        )
        await s.commit()

    test_secret = "unit-test-signing-key-example"
    monkeypatch.setattr(get_settings().auth, "jwt_secret", test_secret)

    opened = 0

    @asynccontextmanager
    async def _counting_factory() -> AsyncIterator[AsyncSession]:
        nonlocal opened
        opened += 1
        async with maker() as session:
            yield session

    app.dependency_overrides[get_stop_email_session_factory] = lambda: _counting_factory
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            bad = await client.get("/alerts/stop-email?token=not-a-valid-hmac-token")
            assert bad.status_code == 400
            assert opened == 0

            good_token = mint_stop_email_token(user_a.id, test_secret)
            ok = await client.post(f"/alerts/stop-email?token={good_token}")
            assert ok.status_code == 200
            assert ok.json()["stopped"] is True
            assert opened == 1
    finally:
        app.dependency_overrides.pop(get_stop_email_session_factory, None)

    async with maker() as s:
        pa = await s.get(AlertPreferences, user_a.id)
        pb = await s.get(AlertPreferences, user_b.id)
        assert pa is not None and pa.email_frequency == EmailFrequency.NEVER.value
        assert pb is not None and pb.email_frequency == EmailFrequency.WEEKLY.value


@pytest.mark.asyncio
async def test_b8_1_tracked_closed_alerts_periodic_sweep_and_no_repeat_after_done(
    tmp_path: Path,
) -> None:
    from core.alerts.service import (
        list_alerts,
        mark_alert_done,
        run_tracked_closed_alerts,
    )
    from core.discovery.periodic import load_periodic_tasks

    discovery_ids = {t["task_id"] for t in load_periodic_tasks(include_maintenance=False)}
    assert "alert_email_summaries" in discovery_ids
    assert "tracked_closed_alerts" in discovery_ids

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tracked_closed.sqlite3'}")
    async with engine.begin() as conn:
        await conn.run_sync(_init_wired_alert_db)
        await conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS job_listings ("
                "id INTEGER PRIMARY KEY, "
                "role_title VARCHAR(200), "
                "company_title VARCHAR(200), "
                "is_archived BOOLEAN NOT NULL DEFAULT 0)"
            )
        )
        await conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS job_scores ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "user_id CHAR(32) NOT NULL, "
                "job_id INTEGER NOT NULL, "
                "user_action VARCHAR(32))"
            )
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)

    try:
        opted_in = await _insert_user(maker, email="closed-on@example.com")
        opted_out = await _insert_user(maker, email="closed-off@example.com")

        async with maker() as s:
            await update_preferences(
                s, opted_in.id, enabled=True, topic_tracked_closed=True
            )
            await s.execute(
                text(
                    "INSERT INTO job_listings (id, role_title, company_title, is_archived) "
                    "VALUES (501, 'Archived Staff Role', 'Kestrel Labs', 1), "
                    "       (502, 'Still Open Role', 'Linden Forge', 0)"
                )
            )
            await s.execute(
                text(
                    "INSERT INTO job_scores (user_id, job_id, user_action) "
                    "VALUES (:on_id, 501, 'applied'), (:on_id, 502, 'applied'), "
                    "       (:off_id, 501, 'interview')"
                ),
                {"on_id": opted_in.id.hex, "off_id": opted_out.id.hex},
            )
            await s.commit()

        async with maker() as s:
            created = await run_tracked_closed_alerts(s)
            await s.commit()
            assert created == 1
            alerts, total = await list_alerts(s, opted_in.id)
            assert total == 1
            assert "Archived Staff Role" in alerts[0].title
            off_alerts, off_total = await list_alerts(s, opted_out.id)
            assert off_total == 0 and off_alerts == []

            # Mark done -> subsequent periodic sweeps must not re-alert.
            await mark_alert_done(s, opted_in.id, alerts[0].id)
            await s.commit()

        async with maker() as s:
            assert await run_tracked_closed_alerts(s) == 0
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_h8_3_run_due_email_summaries_uses_settings_web_public_origin(
    db_env: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from core.alerts.service import run_due_email_summaries

    _, maker = db_env
    user = await _insert_user(maker, email="origin@example.com")
    monkeypatch.delenv("HIREEX_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setattr(get_settings().web, "public_origin", "https://jobs.example.org")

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
            [FitPostingHighlight(1, "Systems Engineer", "Kestrel Labs", 90.0)],
        )
        await s.commit()

    sent: list[EmailMessage] = []
    cfg = OperatorMailConfig(host="smtp.example.com", from_address="alerts@example.com")
    async with maker() as s:
        count = await run_due_email_summaries(
            s,
            mail_config=cfg,
            signing_secret="h8-3-secret",
            transport=lambda _c, m: sent.append(m),
            now=datetime(2026, 12, 2, 13, 0, tzinfo=UTC),
        )
        await s.commit()

    assert count == 1
    assert "https://jobs.example.org/notifications/stopped?token=" in sent[0].get_content()


@pytest.mark.asyncio
async def test_m8_4_discovery_alerts_sort_by_unified_score_beyond_first_ten(
    tmp_path: Path,
) -> None:
    import asyncio
    from types import SimpleNamespace

    from core.alerts.service import list_alerts
    from core.discovery.executor import execute_attempt
    from core.discovery.service import enqueue_attempt

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'alerts_m8_4.sqlite3'}")
    async with engine.begin() as conn:
        await conn.run_sync(_init_wired_alert_db)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    try:
        user = await _insert_user(maker, email="sorted-fit@example.com")
        async with maker() as s:
            await update_preferences(s, user.id, enabled=True, topic_good_postings=True)
            attempt, _ = await enqueue_attempt(s, user.id)
            await s.commit()

        class _TwelveJobAdapter:
            source_name = "remoteok"
            display_label = "Remote OK"

            async def search_jobs(self, **_kw: Any) -> list[dict[str, Any]]:
                rows = [
                    {
                        "id": i,
                        "role_title": f"Generic Role {i}",
                        "company_title": "Bramble Systems",
                        "unified_score": 50.0,
                    }
                    for i in range(1, 12)
                ]
                rows.append(
                    {
                        "id": 99,
                        "role_title": "Top Scored Architect",
                        "company_title": "Kestrel Labs",
                        "unified_score": 98.5,
                    }
                )
                return rows

            def parse_job_listing(self, raw: dict[str, Any]) -> Any:
                return SimpleNamespace(**raw)

        await execute_attempt(
            maker,
            attempt.id,
            adapter_loader=lambda _u: [_TwelveJobAdapter()],
            posting_saver=lambda _s, jobs: asyncio.sleep(0, result=len(jobs)),
        )

        async with maker() as s:
            alerts, total = await list_alerts(s, user.id)
            assert total == 1
            assert "Top Scored Architect at Kestrel Labs" in alerts[0].body
            assert "9 more postings" in alerts[0].body
    finally:
        await engine.dispose()
