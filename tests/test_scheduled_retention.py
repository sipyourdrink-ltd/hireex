"""Records about people leave on their own within 30 days.

No user action, in local mode too: the background runner purges them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.config import Settings
from app.db import close_database, session_scope
from app.main import create_app
from app.services import mail
from app.services.mail import SmtpMailer, parse_smtp_url
from app.services.maintenance import RETENTION_WINDOWS, MaintenanceService, append_audit
from test_account_erasure import (
    EMAIL,
    _admin,
    _trail,
    _user,
)
from test_account_erasure import app_role_database as app_role_database
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

_TABLES = (
    "invitations",
    "user_login_tokens",
    "user_sessions",
    "audit_events",
    "run_events",
    "notifications",
)


async def _counts(url: str) -> dict[str, int]:
    return {
        table: (await _admin(url, f"SELECT count(*) FROM {table}"))[0][0]
        for table in _TABLES
    }


async def _seed(url: str, data_dir: Path, *, age: timedelta) -> None:
    """One record of each kind, all ``age`` old, plus a draft and ledger lines."""

    user_id = await _user(url, f"{uuid4().hex}-{EMAIL}")
    await _trail(url, user_id, f"{uuid4().hex}-{EMAIL}")
    await _admin(
        url,
        "INSERT INTO notifications (user_id, topic, title, body, in_app, "
        "delivery_state, deliver_after, email_state, read_at) VALUES "
        "(:user_id, 'alerts', 't', '', true, 'delivered', now(), 'not_requested', now())",
        user_id=user_id,
    )
    moment = datetime.now(UTC) - age
    for statement in (
        "UPDATE invitations SET created_at = :at, expires_at = :at",
        "UPDATE user_login_tokens SET created_at = :at, expires_at = :at",
        "UPDATE user_sessions SET created_at = :at, expires_at = :at",
        "UPDATE audit_events SET created_at = :at",
        "UPDATE notifications SET created_at = :at, read_at = :at",
    ):
        await _admin(url, f"{statement} WHERE created_at > now() - interval '1 hour'", at=moment)
    await _admin(url, "ALTER TABLE run_events DISABLE TRIGGER run_events_append_only")
    await _admin(
        url, "UPDATE run_events SET created_at = :at WHERE user_id = :id", at=moment, id=user_id
    )
    await _admin(url, "ALTER TABLE run_events ENABLE TRIGGER run_events_append_only")
    draft = data_dir / str(user_id) / "onboarding.json"
    draft.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    draft.write_text("{}", encoding="utf-8")
    stamp = moment.timestamp()
    os.utime(draft, (stamp, stamp))
    append_audit(data_dir, {"action": "account_deleted", "at": moment.isoformat()})


def test_no_window_for_records_about_people_exceeds_thirty_days() -> None:
    assert RETENTION_WINDOWS["read_notifications_days"] <= 30
    assert RETENTION_WINDOWS["run_events_days"] <= 30


async def test_purge_removes_expired_records_and_keeps_recent_ones(
    app_role_database: str, tmp_path: Path
) -> None:
    url = app_role_database
    await _seed(url, tmp_path, age=timedelta(days=31))
    await _seed(url, tmp_path, age=timedelta(minutes=1))
    before = await _counts(url)
    service = MaintenanceService(tmp_path)

    run = await service.purge_expired()

    assert run.errors == {}
    after = await _counts(url)
    for table in ("audit_events", "run_events", "notifications", "user_sessions"):
        assert after[table] == before[table] // 2, table
    # A recent token that already expired and an invitation that is still
    # young go by their own rules.
    assert after["invitations"] == before["invitations"] // 2
    assert after["user_login_tokens"] == 0
    assert run.removed["run_events"] == 1
    assert run.removed["onboarding_drafts"] == 1
    assert run.removed["privacy_audit_entries"] == 1
    ledger = (tmp_path / "_meta" / "privacy-audit.jsonl").read_text().splitlines()
    assert len(ledger) == 1
    assert datetime.fromisoformat(json.loads(ledger[0])["at"]) > datetime.now(UTC) - timedelta(
        days=1
    )

    again = await service.purge_expired()
    assert again.errors == {}
    assert not any(again.removed.values())
    assert await _counts(url) == after


async def test_expired_demo_identities_are_removed(
    app_role_database: str, tmp_path: Path
) -> None:
    url = app_role_database
    for expires in ("now() - interval '1 minute'", "now() + interval '1 hour'"):
        await _admin(
            url,
            f"INSERT INTO users (email, demo_expires_at) VALUES (NULL, {expires})",
        )

    run = await MaintenanceService(tmp_path).purge_expired()

    assert run.errors == {}
    assert run.removed["users"] == 1
    assert (await _admin(url, "SELECT count(*) FROM users"))[0][0] == 1


async def test_demo_session_can_still_be_created(app_role_database: str) -> None:
    async with session_scope() as session:
        created = await session.scalar(text("SELECT public.hireex_create_demo_user()"))

    assert created is not None


async def test_local_mode_purges_with_no_user_action(
    app_role_database: str, tmp_path: Path
) -> None:
    url = app_role_database
    await _seed(url, tmp_path, age=timedelta(days=31))
    app = create_app(
        Settings(database_url=url, local_single_user=True),
        require_web=False,
        data_dir=tmp_path,
    )
    await close_database()  # the lifespan configures its own, as at boot
    async with app.router.lifespan_context(app):
        for _ in range(100):
            if (await _counts(url))["run_events"] == 0:
                break
            await asyncio.sleep(0.05)
        assert (await _counts(url))["run_events"] == 0
        assert (await _counts(url))["audit_events"] == 0


async def test_sent_mail_is_logged_without_the_address(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(mail, "_send_sync", lambda *args, **kwargs: None)
    mailer = SmtpMailer(
        parse_smtp_url("smtps://relay.example.test"), from_address="hi@example.test"
    )
    with caplog.at_level(logging.DEBUG):
        assert await mailer(EMAIL, subject="s", body="b")
    assert "mail sent" in caplog.text
    assert EMAIL.lower() not in caplog.text.lower()


def test_database_errors_do_not_echo_parameters() -> None:
    from app.db import Database

    database = Database("postgresql+asyncpg://u:p@127.0.0.1:1/x")
    assert database._engine.sync_engine.hide_parameters is True
