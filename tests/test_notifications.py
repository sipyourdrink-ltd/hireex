"""Notifications: opt-in topics, quiet hours, dedup, and the email boundary.

The tests exercise the stored decisions rather than a UI: a default account
produces no row at all, a below-threshold score is not a good match, an open
alert is not duplicated but a dismissed one may notify again, quiet hours defer
both the inbox row and email until the local window ends, and email is only
"sent" when an injected sender accepted it. Signed unsubscribe works without a
session, and row-level security keeps every decision inside one tenant.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.db import close_database, configure_database, session_scope
from app.main import create_app
from app.routes.notifications import router as notifications_router
from app.services.notifications import (
    InvalidUnsubscribeToken,
    NotificationService,
    OutgoingEmail,
    PreferencePatch,
    QuietHours,
    UnknownNotification,
    quiet_hours_end,
)
from app.tables.identity import User
from app.tables.jobs import JobPostingRow
from app.tables.notifications import NotificationPreferencesRow, NotificationRow
from test_identity_db import _app_role_session, _create_user, _reset_schema
from test_identity_db import postgres_database as postgres_database

SECRET = "notification-test-secret-0123456789abcdef"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _upgrade_all_heads(url: str) -> None:
    """Apply every migration branch while the coordinator rechains revisions.

    Other lanes add sibling revisions on the same parent; upgrading ``heads``
    builds the schema my tables need without editing a coordinator-owned file.
    Once rechain lands there is a single head and this call is a plain upgrade.
    """

    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.upgrade(config, "heads")


@pytest.fixture
async def notification_database(postgres_database: str) -> AsyncIterator[str]:
    await _reset_schema(postgres_database)
    await asyncio.to_thread(_upgrade_all_heads, postgres_database)
    configure_database(postgres_database)
    try:
        yield postgres_database
    finally:
        await close_database()


def _verifier(request: Any, session: Any) -> Any:
    raw = request.headers.get("x-test-user")
    if not raw:
        return None
    try:
        identifier = UUID(raw)
    except ValueError:
        return None
    return session.get(User, identifier)


def _app(
    database_url: str,
    data_dir: Path,
    *,
    sender: Any = None,
    secret: str = SECRET,
) -> FastAPI:
    app = create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            jwt_secret="synthetic-secret-only-for-notification-tests",
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=_verifier,
    )
    app.state.notification_secret = secret
    if sender is not None:
        app.state.notification_email_sender = sender
    app.include_router(notifications_router)
    return app


def _as(user_id: UUID) -> dict[str, str]:
    return {"x-test-user": str(user_id)}


async def _enable(user_id: UUID, topic: str, *, in_app: bool = True, email: bool = False) -> None:
    service = NotificationService(SECRET)
    await service.update_preferences(
        user_id,
        PreferencePatch(topics={topic: {"in_app": in_app, "email": email}}),
    )


async def _rows(user_id: UUID) -> list[NotificationRow]:
    async with session_scope(user_id=user_id) as session:
        statement = select(NotificationRow).where(NotificationRow.user_id == user_id)
        return list((await session.scalars(statement)).all())


async def _preferences_row_count(user_id: UUID) -> int:
    async with session_scope(user_id=user_id) as session:
        statement = (
            select(func.count())
            .select_from(NotificationPreferencesRow)
            .where(NotificationPreferencesRow.user_id == user_id)
        )
        return int((await session.scalar(statement)) or 0)


async def test_defaults_send_nothing_and_topics_are_independent(
    notification_database: str,
) -> None:
    user = await _create_user()
    service = NotificationService(SECRET)

    defaults = await service.get_preferences(user)
    assert defaults.email_address is None
    assert defaults.digest_frequency == "off"
    assert set(defaults.topics) == {"good_match", "alerts", "digest"}
    assert all(not topic.in_app and not topic.email for topic in defaults.topics.values())

    outcome = await service.record_good_match(
        user,
        posting_id=uuid4(),
        title="Backend Engineer",
        company="Acme",
        score=0.95,
        threshold=0.7,
    )
    assert outcome.status == "opted_out"
    assert await _rows(user) == []
    assert await _preferences_row_count(user) == 0

    await _enable(user, "good_match")
    independent = await service.record(
        user, "alerts", title="A saved search opened", dedup_key="alerts:1"
    )
    assert independent.status == "opted_out"
    assert await _rows(user) == []

    good = await service.record_good_match(
        user,
        posting_id=uuid4(),
        title="Backend Engineer",
        company="Acme",
        score=0.95,
        threshold=0.7,
    )
    assert good.status == "created"
    assert good.delivery_state == "delivered"
    assert good.email_state == "not_requested"
    rows = await _rows(user)
    assert len(rows) == 1
    assert rows[0].topic == "good_match"
    assert rows[0].in_app is True


async def test_only_threshold_scored_good_postings_and_open_alert_dedup(
    notification_database: str,
) -> None:
    user = await _create_user()
    await _enable(user, "good_match")
    await _enable(user, "alerts")
    service = NotificationService(SECRET)
    posting = uuid4()

    below = await service.record_good_match(
        user,
        posting_id=posting,
        title="Backend Engineer",
        company="Acme",
        score=0.2,
        threshold=0.75,
    )
    assert below.status == "below_threshold"
    assert await _rows(user) == []

    first = await service.record_good_match(
        user,
        posting_id=posting,
        title="Backend Engineer",
        company="Acme",
        score=0.75,
        threshold=0.75,
    )
    duplicate = await service.record_good_match(
        user,
        posting_id=posting,
        title="Backend Engineer",
        company="Acme",
        score=0.9,
        threshold=0.75,
    )
    assert first.status == "created"
    assert duplicate.status == "duplicate"
    rows = await _rows(user)
    assert len(rows) == 1
    assert rows[0].title == "New match: Backend Engineer at Acme"
    assert "fail" not in rows[0].body.casefold()

    alert = uuid4()
    opened = await service.record_open_alert(
        user, alert_id=alert, title="Saved search opened"
    )
    repeated = await service.record_open_alert(
        user, alert_id=alert, title="Saved search opened"
    )
    assert opened.status == "created"
    assert repeated.status == "duplicate"
    assert (await service.unread_count(user)) == 2

    await service.dismiss(user, opened.notification_id or uuid4())
    again = await service.record_open_alert(
        user, alert_id=alert, title="Saved search opened"
    )
    assert again.status == "created"
    assert (await service.unread_count(user)) == 2


def test_quiet_hours_window_wraps_and_uses_the_user_timezone() -> None:
    wrapping = QuietHours(
        start_minute=22 * 60, end_minute=7 * 60, timezone="Europe/Berlin"
    )
    # 21:30 UTC in December is 22:30 Berlin (UTC+1): inside the window.
    now = datetime(2026, 12, 8, 21, 30, tzinfo=UTC)
    assert quiet_hours_end(now, wrapping) == datetime(2026, 12, 9, 6, 0, tzinfo=UTC)
    # The end minute is already outside the half-open window.
    after = datetime(2026, 12, 9, 7, 0, tzinfo=UTC)  # 08:00 Berlin
    assert quiet_hours_end(after, wrapping) is None
    # Early morning local time still points at today's end.
    early = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)  # 04:00 Berlin
    assert quiet_hours_end(early, wrapping) == datetime(2026, 12, 9, 6, 0, tzinfo=UTC)

    jerusalem = QuietHours(
        start_minute=22 * 60, end_minute=7 * 60, timezone="Asia/Jerusalem"
    )
    # 21:00 UTC in December is 23:00 Jerusalem (UTC+2).
    assert quiet_hours_end(
        datetime(2026, 12, 8, 21, 0, tzinfo=UTC), jerusalem
    ) == datetime(2026, 12, 9, 5, 0, tzinfo=UTC)

    daytime = QuietHours(
        start_minute=9 * 60, end_minute=17 * 60, timezone="Europe/Berlin"
    )
    assert quiet_hours_end(
        datetime(2026, 12, 8, 9, 0, tzinfo=UTC), daytime
    ) == datetime(2026, 12, 8, 16, 0, tzinfo=UTC)
    assert quiet_hours_end(datetime(2026, 12, 8, 16, 0, tzinfo=UTC), daytime) is None
    assert quiet_hours_end(datetime(2026, 12, 8, 7, 0, tzinfo=UTC), daytime) is None

    disabled = QuietHours()
    assert quiet_hours_end(datetime(2026, 12, 8, 22, 0, tzinfo=UTC), disabled) is None

    with pytest.raises(ValueError):
        quiet_hours_end(datetime(2026, 12, 8, 22, 0), wrapping)
    with pytest.raises(ValueError):
        QuietHours(start_minute=10, end_minute=10)
    with pytest.raises(ValueError):
        QuietHours(start_minute=10)
    with pytest.raises(ValueError):
        QuietHours(start_minute=10, end_minute=20, timezone="Mars/Olympus")


async def test_quiet_hours_defer_inbox_and_email_until_the_window_ends(
    notification_database: str,
) -> None:
    user = await _create_user()
    service = NotificationService(SECRET)
    await service.update_preferences(
        user,
        PreferencePatch(
            topics={"good_match": {"in_app": True, "email": True}},
            quiet_hours={
                "start_minute": 22 * 60,
                "end_minute": 7 * 60,
                "timezone": "Europe/Berlin",
            },
            email_address="owner@example.test",
        ),
    )
    sent: list[OutgoingEmail] = []

    async def sender(message: OutgoingEmail) -> bool:
        sent.append(message)
        return True

    sending = NotificationService(SECRET, email_sender=sender)
    now = datetime(2026, 12, 8, 21, 30, tzinfo=UTC)  # 22:30 Berlin
    outcome = await sending.record_good_match(
        user,
        posting_id=uuid4(),
        title="Backend Engineer",
        company="Acme",
        score=0.9,
        threshold=0.5,
        now=now,
    )
    assert outcome.status == "created"
    assert outcome.delivery_state == "deferred_quiet_hours"
    assert outcome.email_state == "suppressed_quiet_hours"
    assert outcome.deliver_after == datetime(2026, 12, 9, 6, 0, tzinfo=UTC)
    assert sent == []

    before = await sending.list_notifications(user, now=now)
    assert before.items == []
    assert before.unread == 0
    assert await sending.unread_count(user, now=now) == 0

    after_end = await sending.list_notifications(
        user, now=datetime(2026, 12, 9, 6, 0, tzinfo=UTC)
    )
    assert len(after_end.items) == 1
    assert after_end.unread == 1


async def test_email_boundary_reports_unavailable_and_only_sends_when_accepted(
    notification_database: str,
) -> None:
    user = await _create_user()
    disabled = NotificationService(SECRET)
    await disabled.update_preferences(
        user,
        PreferencePatch(
            topics={"good_match": {"in_app": False, "email": True}},
            email_address="owner@example.test",
        ),
    )
    unavailable = await disabled.record_good_match(
        user,
        posting_id=uuid4(),
        title="Backend Engineer",
        company="Acme",
        score=0.9,
        threshold=0.5,
    )
    assert unavailable.status == "created"
    assert unavailable.delivery_state == "not_requested"
    assert unavailable.email_state == "unavailable"
    assert disabled.email_configured() is False

    sent: list[OutgoingEmail] = []

    async def sender(message: OutgoingEmail) -> bool:
        sent.append(message)
        return True

    configured = NotificationService(SECRET, email_sender=sender)
    delivered = await configured.record_good_match(
        user,
        posting_id=uuid4(),
        title="Staff Engineer",
        company="Beta",
        score=0.9,
        threshold=0.5,
    )
    assert delivered.email_state == "sent"
    assert len(sent) == 1
    assert sent[0].recipient == "owner@example.test"
    assert sent[0].subject == "New match: Staff Engineer at Beta"

    async def broken(message: OutgoingEmail) -> bool:
        raise RuntimeError("mail transport down")

    failing = NotificationService(SECRET, email_sender=broken)
    failed = await failing.record_good_match(
        user,
        posting_id=uuid4(),
        title="Principal Engineer",
        company="Gamma",
        score=0.9,
        threshold=0.5,
    )
    assert failed.status == "created"
    assert failed.email_state == "failed"

    # The record is the truth: two "sent", one "failed", one "unavailable".
    rows = await _rows(user)
    assert sorted(row.email_state for row in rows) == [
        "failed",
        "sent",
        "unavailable",
    ]


async def test_inbox_paging_read_dismiss_and_tenant_isolation(
    notification_database: str, tmp_path: Path
) -> None:
    first = await _create_user()
    second = await _create_user()
    await _enable(first, "alerts")
    service = NotificationService(SECRET)
    base = datetime.now(UTC) - timedelta(days=1)

    for index in range(21):
        outcome = await service.record(
            first,
            "alerts",
            title=f"Alert {index}",
            dedup_key=f"alerts:{index}",
            now=base + timedelta(seconds=index),
        )
        assert outcome.status == "created"

    page = await service.list_notifications(first, limit=20, now=base + timedelta(minutes=1))
    assert len(page.items) == 20
    assert page.unread == 21
    assert page.next_cursor is not None
    assert page.items[0].title == "Alert 20"

    rest = await service.list_notifications(
        first, limit=20, cursor=page.next_cursor, now=base + timedelta(minutes=1)
    )
    assert len(rest.items) == 1
    assert rest.items[0].title == "Alert 0"
    assert rest.next_cursor is None

    later = base + timedelta(minutes=5)
    await service.mark_read(first, page.items[0].id, now=later)
    assert await service.unread_count(first, now=later) == 20
    assert await service.mark_all_read(first, now=later) == 20
    assert await service.unread_count(first, now=later) == 0

    foreign = await service.list_notifications(second, now=later)
    assert foreign.items == []
    assert foreign.unread == 0
    with pytest.raises(UnknownNotification):
        await service.mark_read(second, page.items[0].id)

    app = _app(notification_database, tmp_path / "api")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        own = await client.get("/api/notifications", headers=_as(first))
        assert own.status_code == 200
        assert own.headers["cache-control"] == "no-store"
        assert own.json()["unread"] == 0
        assert len(own.json()["items"]) == 20

        foreign_list = await client.get("/api/notifications", headers=_as(second))
        assert foreign_list.json() == {"items": [], "unread": 0, "next_cursor": None}

        foreign_mark = await client.post(
            f"/api/notifications/{page.items[0].id}/read", headers=_as(second)
        )
        assert foreign_mark.status_code == 404

        dismissed = await client.post("/api/notifications/dismiss-all", headers=_as(first))
        assert dismissed.status_code == 200
        assert dismissed.json() == {"changed": 21, "unread": 0}
        remaining = await client.get("/api/notifications", headers=_as(first))
        assert remaining.json()["items"] == []

    # Row-level security: the application role sees only its stamped tenant.
    async with _app_role_session(notification_database, first) as session:
        visible = (
            await session.scalars(
                select(func.count()).select_from(NotificationRow)
            )
        ).one()
        assert visible == 21
    async with _app_role_session(notification_database, second) as session:
        visible = (
            await session.scalars(
                select(func.count()).select_from(NotificationRow)
            )
        ).one()
        assert visible == 0


async def test_signed_unsubscribe_needs_no_login_and_rejects_forgery(
    notification_database: str,
) -> None:
    user = await _create_user()
    await _enable(user, "good_match", in_app=True, email=True)
    service = NotificationService(SECRET)

    token = service.sign_unsubscribe(user, "good_match")
    with pytest.raises(InvalidUnsubscribeToken):
        service.verify_unsubscribe(token + "00")
    with pytest.raises(InvalidUnsubscribeToken):
        service.verify_unsubscribe("not-a-token")

    app = _app(notification_database, Path("/tmp") / f"notif-{uuid4().hex}")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        # No x-test-user header at all: the link works without a session.
        stopped = await client.get("/api/notifications/unsubscribe", params={"token": token})
        assert stopped.status_code == 200
        assert stopped.json() == {"unsubscribed": True, "topic": "good_match"}

        refused = await client.get(
            "/api/notifications/unsubscribe", params={"token": token + "00"}
        )
        assert refused.status_code == 400

    preferences = await service.get_preferences(user)
    assert preferences.topics["good_match"].in_app is False
    assert preferences.topics["good_match"].email is False


async def test_preferences_validation_persistence_and_digest_gate(
    notification_database: str, tmp_path: Path
) -> None:
    user = await _create_user()
    app = _app(notification_database, tmp_path / "prefs")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        bad_window = await client.put(
            "/api/notifications/settings",
            headers=_as(user),
            json={"quiet_hours": {"start_minute": 600}},
        )
        assert bad_window.status_code == 422

        bad_zone = await client.put(
            "/api/notifications/settings",
            headers=_as(user),
            json={"quiet_hours": {"start_minute": 600, "end_minute": 700, "timezone": "X"}},
        )
        assert bad_zone.status_code == 422

        bad_topic = await client.put(
            "/api/notifications/settings",
            headers=_as(user),
            json={"topics": {"marketing": {"in_app": True}}},
        )
        assert bad_topic.status_code == 422

        saved = await client.put(
            "/api/notifications/settings",
            headers=_as(user),
            json={
                "topics": {"alerts": {"in_app": True}},
                "quiet_hours": {
                    "start_minute": 1320,
                    "end_minute": 420,
                    "timezone": "Asia/Jerusalem",
                },
                "digest_frequency": "weekly",
                "email_address": "owner@example.test",
            },
        )
        assert saved.status_code == 200
        assert saved.json()["topics"]["alerts"] == {"in_app": True, "email": False}
        assert saved.json()["topics"]["good_match"] == {"in_app": False, "email": False}
        assert saved.json()["quiet_hours"] == {
            "start_minute": 1320,
            "end_minute": 420,
            "timezone": "Asia/Jerusalem",
        }

        reread = await client.get("/api/notifications/settings", headers=_as(user))
        assert reread.json() == saved.json()

        status = await client.get("/api/notifications/email-status", headers=_as(user))
        assert status.status_code == 200
        assert status.json() == {"configured": False, "state": "unavailable"}

        others = await client.get("/api/notifications/settings", headers=_as(uuid4()))
        assert others.status_code == 401

    service = NotificationService(SECRET)
    blocked = await service.record(user, "digest", title="Weekly digest")
    assert blocked.status == "opted_out"
    await service.update_preferences(
        user, PreferencePatch(topics={"digest": {"in_app": True}})
    )
    allowed = await service.record(user, "digest", title="Weekly digest")
    assert allowed.status == "created"


async def test_stream_emits_stored_unread_count_and_polling_fallback(
    notification_database: str, tmp_path: Path
) -> None:
    user = await _create_user()
    await _enable(user, "alerts")
    service = NotificationService(SECRET)
    await service.record(user, "alerts", title="One", dedup_key="alerts:stream")

    app = _app(notification_database, tmp_path / "stream")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        stream = await client.get(
            "/api/notifications/stream?seconds=0", headers=_as(user)
        )
        assert stream.status_code == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        assert "event: unread" in stream.text
        assert '"unread":1' in stream.text

        count = await client.get("/api/notifications/unread-count", headers=_as(user))
        assert count.json() == {"unread": 1}


async def test_duplicate_open_dedup_is_enforced_by_the_database(
    notification_database: str,
) -> None:
    user = await _create_user()
    values = dict(
        user_id=user,
        topic="alerts",
        title="One",
        body="",
        link=None,
        dedup_key=f"alerts:{uuid4()}",
        in_app=True,
        delivery_state="delivered",
        deliver_after=datetime.now(UTC),
        email_state="not_requested",
    )
    with pytest.raises(IntegrityError):
        async with session_scope(user_id=user) as session:
            session.add(NotificationRow(id=uuid4(), **values))
            await session.flush()
            session.add(NotificationRow(id=uuid4(), **values))
            await session.flush()


async def test_a_good_match_notice_names_the_source_and_links_the_posting(
    notification_database: str,
) -> None:
    user = await _create_user()
    await _enable(user, "good_match")
    posting_id = uuid4()
    async with session_scope() as session:
        session.add(
            JobPostingRow(
                id=posting_id,
                url="https://remoteok.com/remote-jobs/1",
                attribution="Remote OK",
                source="remoteok",
                title="Backend Engineer",
                company="Acme",
                description="Synthetic role.",
                dedup_key="b" * 64,
                collected_at=datetime.now(UTC),
                first_seen_at=datetime.now(UTC),
                last_seen_at=datetime.now(UTC),
            )
        )
    await NotificationService(SECRET).record_good_match(
        user,
        posting_id=posting_id,
        title="Backend Engineer",
        company="Acme",
        score=0.9,
        threshold=0.7,
    )
    [row] = await _rows(user)
    assert "Source: Remote OK https://remoteok.com/remote-jobs/1" in row.body
    assert row.link == "https://remoteok.com/remote-jobs/1"
