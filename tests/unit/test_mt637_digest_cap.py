"""MT-637 — per-user daily-shortlist digest cap.

The bug: ``daily_shortlist_mail.send_for_user`` re-sent the digest on
every score-flow flag-flip / batch fan-out / cron drift; users got 2-3
"your shortlist is ready" emails on the same day, marked one as spam,
poisoned the ``mail.example.com`` reputation.

The fix:

* New ``user_notification_log`` table holds one row per send;
  ``send_for_user`` short-circuits on ``MAX(sent_at) >= now() - 20h``
  (slightly under 24 h so the 07:30 UTC catch-up cron does not drift
  into tomorrow's slot).
* New ``users.email_digest_enabled`` boolean opt-out (default TRUE).
* The two send sites (score-flow + 07:30 UTC catch-up) record source
  attribution so the operator can triage "user got two emails".

These tests mock the outbox enqueue to ``True`` and exercise the cap
+ opt-out gates against an in-memory sqlite that mirrors the prod
schema for ``users``, ``job_listings``, ``job_scores``,
``email_outbox``, and ``user_notification_log``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

# excluded-pending-rewrite: the email catalogs are removed; these tests run
# the mail paths on the raw-key fallback of ``core.i18n.t``.
pytestmark = pytest.mark.usefixtures("i18n_raw_key_fallback")

# ---------------------------------------------------------------------------
# In-memory schema
# ---------------------------------------------------------------------------


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """Sqlite mirror of the prod schema needed for the cap tests."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE users ("
                " id TEXT PRIMARY KEY,"
                " email TEXT,"
                " deleted_at TIMESTAMP,"
                " email_digest_enabled INTEGER NOT NULL DEFAULT 1,"
                # MT-803: ``send_all_due`` reads ``u.plan`` so the
                # daily digest can pass it through to the per-user
                # send (paid-tier liveness footer). Mirrors the
                # production ``users.plan`` column.
                " plan TEXT NOT NULL DEFAULT 'free'"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE job_listings ("
                " id INTEGER PRIMARY KEY,"
                " title TEXT,"
                " company TEXT,"
                " location TEXT"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE job_scores ("
                " job_id INTEGER NOT NULL,"
                " user_id TEXT NOT NULL,"
                " match_score REAL NOT NULL,"
                " scored_at TIMESTAMP NOT NULL"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE email_outbox ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " to_email TEXT NOT NULL,"
                " subject TEXT NOT NULL,"
                " body_text TEXT NOT NULL,"
                " body_html TEXT NOT NULL,"
                " reply_to TEXT,"
                " attempts INTEGER NOT NULL DEFAULT 0,"
                " last_error TEXT,"
                " next_retry TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                " sent_at TIMESTAMP,"
                " dead_lettered_at TIMESTAMP,"
                " created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                " body_hash TEXT NOT NULL DEFAULT ''"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE user_notification_log ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id TEXT NOT NULL,"
                " channel TEXT NOT NULL,"
                " kind TEXT NOT NULL,"
                " sent_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                " source TEXT NOT NULL DEFAULT 'unknown'"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE email_suppressions ("
                " email TEXT PRIMARY KEY,"
                " reason TEXT,"
                " suppressed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
                ")",
            ),
        )
    Session = async_sessionmaker(engine, expire_on_commit=False)
    async with Session() as s:
        yield s
    await engine.dispose()


@pytest.fixture
def stub_send_email(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Replace ``send_email`` with a stub returning ``True``.

    ``daily_shortlist_mail`` imports the symbol at module top, so we
    rebind on the module — mocking ``core.admin.email_client`` directly
    would not reach the bound import.

    Also stubs ``_fetch_top_scores`` so the sqlite test does not have
    to deal with the Postgres-only ``js.user_id::text`` cast in the
    real query — we only care about the cap / opt-out / log
    behaviour, not the score JOIN itself.
    """
    from core.maintenance import daily_shortlist_mail

    stub = AsyncMock(return_value=True)
    monkeypatch.setattr(daily_shortlist_mail, "send_email", stub)

    fake_rows = [
        daily_shortlist_mail.ShortlistRow(
            job_id=1,
            title="Engineer",
            company="Acme",
            location="Remote",
            match_score=91.5,
        ),
    ]

    async def _fake_fetch(*_a: object, **_kw: object) -> list[object]:
        return fake_rows

    monkeypatch.setattr(
        daily_shortlist_mail,
        "_fetch_top_scores",
        _fake_fetch,
    )
    return stub


@pytest.fixture
def stub_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub ``get_settings`` so ``send_for_user`` can build the body."""
    from core.maintenance import daily_shortlist_mail

    fake = type(
        "Settings",
        (),
        {
            "web": type("Web", (), {"public_origin": "https://app.example.com"})(),
        },
    )()
    monkeypatch.setattr(daily_shortlist_mail, "get_settings", lambda: fake)


async def _seed_user_with_score(
    session: AsyncSession,
    *,
    user_id: str,
    email: str,
) -> None:
    """Insert one user (and a shared job_listings row) so the digest can render."""
    await session.execute(
        text(
            "INSERT INTO users (id, email, email_digest_enabled) "
            "VALUES (:id, :email, 1)",
        ),
        {"id": user_id, "email": email},
    )
    # Idempotent insert — multiple users in send_all_due tests share
    # the same job_listings row, so the second seed call must not
    # clash on the PK. ``OR IGNORE`` is sqlite-only but this fixture
    # is sqlite-only by design.
    await session.execute(
        text(
            "INSERT OR IGNORE INTO job_listings "
            "(id, title, company, location) "
            "VALUES (1, 'Engineer', 'Acme', 'Remote')",
        ),
    )
    await session.execute(
        text(
            "INSERT INTO job_scores "
            "(job_id, user_id, match_score, scored_at) "
            "VALUES (1, :uid, 91.5, :now)",
        ),
        {"uid": user_id, "now": datetime.now(UTC)},
    )
    await session.commit()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_call_enqueues_and_logs(
    session: AsyncSession,
    stub_send_email: AsyncMock,
    stub_settings: None,
) -> None:
    """First send_for_user call enqueues + writes user_notification_log."""
    from core.maintenance.daily_shortlist_mail import send_for_user

    uid = "user-1"
    await _seed_user_with_score(session, user_id=uid, email="a@b.test")
    sent = await send_for_user(
        session,
        user_id=uid,
        email="a@b.test",
    )
    assert sent is True
    stub_send_email.assert_awaited_once()

    rows = (
        (
            await session.execute(
                text(
                    "SELECT user_id, channel, kind, source FROM user_notification_log",
                ),
            )
        )
        .mappings()
        .all()
    )
    assert len(rows) == 1
    assert rows[0]["channel"] == "email"
    assert rows[0]["kind"] == "daily_shortlist"
    assert rows[0]["source"] == "score_flow"


@pytest.mark.asyncio
async def test_second_call_within_cap_window_short_circuits(
    session: AsyncSession,
    stub_send_email: AsyncMock,
    stub_settings: None,
) -> None:
    """Two calls within 20 h → first enqueues, second is suppressed."""
    from core.maintenance.daily_shortlist_mail import send_for_user

    uid = "user-2"
    await _seed_user_with_score(session, user_id=uid, email="b@b.test")
    first = await send_for_user(
        session,
        user_id=uid,
        email="b@b.test",
    )
    assert first is True
    # Five minutes later — well inside the 20 h cap.
    second = await send_for_user(
        session,
        user_id=uid,
        email="b@b.test",
    )
    assert second is False
    # send_email called once total (the second was capped before render).
    assert stub_send_email.await_count == 1

    rows = (
        (
            await session.execute(
                text("SELECT count(*) AS n FROM user_notification_log"),
            )
        )
        .mappings()
        .all()
    )
    assert rows[0]["n"] == 1


@pytest.mark.asyncio
async def test_call_after_cap_window_fires_again(
    session: AsyncSession,
    stub_send_email: AsyncMock,
    stub_settings: None,
) -> None:
    """A 21-h-old log row does not block today's send."""
    from core.maintenance.daily_shortlist_mail import send_for_user

    uid = "user-3"
    await _seed_user_with_score(session, user_id=uid, email="c@b.test")
    # Plant a stale log row outside the window. Pass the datetime
    # through SQLAlchemy's bind-parameter pipeline so sqlite stores
    # the same ISO-8601 form the cap query later compares against;
    # passing ``str(...)`` directly stored a non-comparable shape.
    stale = datetime.now(UTC) - timedelta(hours=21)
    await session.execute(
        text(
            "INSERT INTO user_notification_log "
            "(user_id, channel, kind, sent_at, source) "
            "VALUES (:uid, 'email', 'daily_shortlist', :ts, 'catch_up_cron')",
        ),
        {"uid": uid, "ts": stale},
    )
    await session.commit()

    sent = await send_for_user(session, user_id=uid, email="c@b.test")
    assert sent is True
    stub_send_email.assert_awaited_once()


@pytest.mark.asyncio
async def test_opted_out_user_is_skipped_silently(
    session: AsyncSession,
    stub_send_email: AsyncMock,
    stub_settings: None,
) -> None:
    """``email_digest_enabled = FALSE`` blocks the digest; cap unaffected."""
    from core.maintenance.daily_shortlist_mail import send_for_user

    uid = "user-4"
    await _seed_user_with_score(session, user_id=uid, email="d@b.test")
    await session.execute(
        text(
            "UPDATE users SET email_digest_enabled = 0 WHERE id = :uid",
        ),
        {"uid": uid},
    )
    await session.commit()

    sent = await send_for_user(session, user_id=uid, email="d@b.test")
    assert sent is False
    stub_send_email.assert_not_awaited()
    # No log row inserted — opt-out short-circuits before send.
    rows = (
        (
            await session.execute(
                text("SELECT count(*) AS n FROM user_notification_log"),
            )
        )
        .mappings()
        .all()
    )
    assert rows[0]["n"] == 0


@pytest.mark.asyncio
async def test_send_all_due_attributes_cap_and_optout_in_stats(
    session: AsyncSession,
    stub_send_email: AsyncMock,
    stub_settings: None,
) -> None:
    """``send_all_due`` separates digest_capped vs digest_opted_out."""
    from core.maintenance.daily_shortlist_mail import send_all_due

    # Three users: one fresh, one capped, one opted out.
    await _seed_user_with_score(session, user_id="u-fresh", email="f@b.test")
    await _seed_user_with_score(session, user_id="u-capped", email="c@b.test")
    await _seed_user_with_score(session, user_id="u-out", email="o@b.test")
    await session.execute(
        text(
            "INSERT INTO user_notification_log "
            "(user_id, channel, kind, sent_at, source) "
            "VALUES ('u-capped', 'email', 'daily_shortlist', "
            "        :ts, 'score_flow')",
        ),
        {"ts": datetime.now(UTC) - timedelta(hours=1)},
    )
    await session.execute(
        text("UPDATE users SET email_digest_enabled = 0 WHERE id = 'u-out'"),
    )
    await session.commit()

    stats = await send_all_due(session)
    assert stats.rows_touched == 3
    assert stats.enqueued == 1
    assert stats.digest_capped == 1
    assert stats.digest_opted_out == 1
