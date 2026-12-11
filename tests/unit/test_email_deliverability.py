"""Unit tests for the MT-160..168 email-deliverability stack.

Coverage:

* :func:`sign_unsubscribe_token` / :func:`verify_unsubscribe_token` —
  HMAC round-trip + tamper / wrong-key / expiry rejection.
* :func:`list_unsubscribe_headers` — RFC 8058 shape (URL + mailto).
* :func:`html_to_text` — multipart-alt mirror preserves CTA URLs.
* :func:`run_email_outbox` — exponential back-off on a transient
  Resend 5xx; success drains the row; permanent 4xx dead-letters.
* :func:`is_suppressed` — table-missing degrades to ``False``.

All Resend HTTP is intercepted via :mod:`respx` — the suite never
touches the network.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import time
from unittest.mock import patch

import httpx
import pytest
import respx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.admin.email_client import (
    SendResult,
    html_to_text,
    is_suppressed,
    list_unsubscribe_headers,
    post_resend,
)
from core.admin.unsubscribe_token import (
    MAX_AGE_DAYS,
    sign_unsubscribe_token,
    verify_unsubscribe_token,
)
from core.config import Settings
from core.maintenance.email_outbox_worker import (
    BACKOFF_BASE_SECS,
    MAX_ATTEMPTS,
    run_email_outbox,
)

# ----------------------------------------------------------------------------
# Token round-trip + tamper rejection
# ----------------------------------------------------------------------------


def test_unsubscribe_token_round_trip_good_key() -> None:
    """Signed token decodes to the original email when the key matches."""
    token = sign_unsubscribe_token("Alice@Example.COM", "secret")
    assert verify_unsubscribe_token(token, "secret") == "alice@example.com"


def test_unsubscribe_token_rejects_wrong_key() -> None:
    """Tampering with the HMAC key invalidates the signature."""
    token = sign_unsubscribe_token("alice@example.com", "secret")
    assert verify_unsubscribe_token(token, "other") is None


def test_unsubscribe_token_rejects_mangled_payload() -> None:
    """Bit-flipping the email portion invalidates the signature."""
    token = sign_unsubscribe_token("alice@example.com", "secret")
    _head, ts, sig = token.split(".")
    # Re-encode a different email under the same signature.
    bad = sign_unsubscribe_token("eve@example.com", "secret").split(".")[0]
    assert verify_unsubscribe_token(f"{bad}.{ts}.{sig}", "secret") is None


def test_unsubscribe_token_rejects_bad_shape() -> None:
    """Anything that does not split into three dot parts is rejected."""
    assert verify_unsubscribe_token("only.two", "secret") is None
    assert verify_unsubscribe_token("", "secret") is None
    assert verify_unsubscribe_token("a.b.c.d", "secret") is None


def test_unsubscribe_token_rejects_expired() -> None:
    """A token older than ``MAX_AGE_DAYS`` is rejected."""
    token = sign_unsubscribe_token("alice@example.com", "secret")
    far_future = time.time() + (MAX_AGE_DAYS + 1) * 86400
    with patch("core.admin.unsubscribe_token.time.time", return_value=far_future):
        assert verify_unsubscribe_token(token, "secret") is None


# ----------------------------------------------------------------------------
# List-Unsubscribe headers — RFC 8058 shape
# ----------------------------------------------------------------------------


def test_list_unsubscribe_headers_shape() -> None:
    """URL form only by default; -Post asserts one-click; no mailto default."""
    settings = Settings()
    settings.auth.jwt_secret = "shh"
    settings.web.public_origin = "https://app.example.com"
    settings.resend.unsubscribe_address = ""
    headers = list_unsubscribe_headers("alice@example.com", settings)
    assert "List-Unsubscribe" in headers
    assert "List-Unsubscribe-Post" in headers
    assert "<https://app.example.com/api/unsubscribe?t=" in headers["List-Unsubscribe"]
    assert "mailto:" not in headers["List-Unsubscribe"]
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_list_unsubscribe_headers_adds_configured_mailto() -> None:
    """A configured unsubscribe mailbox adds the mailto form."""
    settings = Settings()
    settings.auth.jwt_secret = "shh"
    settings.web.public_origin = "https://app.example.com"
    settings.resend.unsubscribe_address = "unsubscribe@example.com"
    headers = list_unsubscribe_headers("alice@example.com", settings)
    assert "<mailto:unsubscribe@example.com" in headers["List-Unsubscribe"]


# ----------------------------------------------------------------------------
# html_to_text — preserves CTA URLs in plain mirror (MT-168)
# ----------------------------------------------------------------------------


def test_html_to_text_preserves_cta_url() -> None:
    """Anchor hrefs land in the text mirror so text-only clients have the CTA."""
    html = (
        "<html><body><h1>Hello</h1>"
        "<a href='https://app.example.com/onboarding'>Open the dashboard</a>"
        "</body></html>"
    )
    out = html_to_text(html)
    assert "https://app.example.com/onboarding" in out
    assert "Open the dashboard" in out


def test_html_to_text_strips_style_blocks() -> None:
    """``<style>`` and ``<script>`` payloads are dropped."""
    html = "<html><head><style>body{color:red}</style></head><body>Hi</body></html>"
    out = html_to_text(html)
    assert "color:red" not in out
    assert out.strip().startswith("Hi")


# ----------------------------------------------------------------------------
# Mail defaults — no shipped sender, Reply-To or footer address
# ----------------------------------------------------------------------------


def test_resend_settings_ship_no_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    """From / Reply-To / support / unsubscribe addresses default to empty."""
    for name in (
        "RESEND_FROM",
        "HIREEX_RESEND__FROM_ADDRESS",
        "HIREEX_RESEND__REPLY_TO",
        "HIREEX_RESEND__SUPPORT_ADDRESS",
        "HIREEX_RESEND__UNSUBSCRIBE_ADDRESS",
    ):
        monkeypatch.delenv(name, raising=False)
    cfg = Settings().resend
    assert cfg.from_address == ""
    assert cfg.reply_to == ""
    assert cfg.support_address == ""
    assert cfg.unsubscribe_address == ""


def test_payload_omits_reply_to_when_unset() -> None:
    """No Reply-To header is sent unless the caller or operator sets one."""
    from core.admin.email_client import _build_payload

    settings = Settings()
    settings.auth.jwt_secret = "shh"
    settings.resend.from_address = "HireEx <no-reply@example.com>"
    settings.resend.reply_to = ""
    payload = _build_payload(
        settings,
        to="alice@example.com",
        subject="s",
        html="<p>x</p>",
        text_body="x",
        reply_to=None,
    )
    assert "reply_to" not in payload
    settings.resend.reply_to = "help@example.com"
    payload = _build_payload(
        settings,
        to="alice@example.com",
        subject="s",
        html="<p>x</p>",
        text_body="x",
        reply_to=None,
    )
    assert payload["reply_to"] == "help@example.com"


def test_branded_footer_support_line_is_optional() -> None:
    """The "Questions?" footer line appears only with a support address."""
    from core.admin.email_client import render_branded_email

    bare = render_branded_email(
        eyebrow="e",
        headline="h",
        body="b",
        support_address="",
    )
    assert "Questions?" not in bare
    assert "mailto:" not in bare
    with_support = render_branded_email(
        eyebrow="e",
        headline="h",
        body="b",
        support_address="help@example.com",
    )
    assert 'href="mailto:help@example.com"' in with_support


async def test_post_resend_refuses_without_sender() -> None:
    """An unset ``RESEND_FROM`` blocks the send instead of guessing a sender."""
    from core.admin.email_client import post_resend

    settings = Settings()
    settings.resend.api_key = "test-key"
    settings.resend.from_address = ""
    result = await post_resend(
        settings,
        to="alice@example.com",
        subject="s",
        html="<p>x</p>",
        text_body="x",
    )
    assert result.ok is False
    assert result.retryable is False
    assert result.error == "from_address_missing"


@pytest.mark.parametrize(
    ("api_key", "from_address", "expected_error"),
    [
        ("", "noreply@example.com", "api_key_missing"),
        ("test-key", "", "from_address_missing"),
    ],
)
async def test_post_resend_skip_logs_do_not_carry_raw_recipient(
    caplog: pytest.LogCaptureFixture,
    api_key: str,
    from_address: str,
    expected_error: str,
) -> None:
    """A skipped send logs correlation hashes without the domain or address."""
    from core.admin.email_client import post_resend
    from core.llm.safe_log import hash_email

    recipient = "first.last@example.com"
    settings = Settings()
    settings.resend.api_key = api_key
    settings.resend.from_address = from_address
    with caplog.at_level("DEBUG", logger="core.admin.email_client"):
        result = await post_resend(
            settings,
            to=recipient,
            subject="s",
            html="<p>x</p>",
            text_body="x",
        )
    assert result.error == expected_error
    records = [r for r in caplog.records if r.name == "core.admin.email_client"]
    assert records, "expected a skip warning"
    for record in records:
        rendered = record.getMessage()
        assert recipient not in rendered
        assert "first.last" not in rendered
        assert all(recipient not in str(arg) for arg in record.args or ())
    rendered_all = " ".join(r.getMessage() for r in records)
    assert "example.com" not in rendered_all.lower()
    assert f"to_domain_h={hash_email('example.com')}" in rendered_all
    assert f"to_h={hash_email(recipient)}" in rendered_all


# ----------------------------------------------------------------------------
# email_outbox worker — retry on 5xx, drain on 200, dead-letter on 4xx
# ----------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _resend_sender(monkeypatch: pytest.MonkeyPatch) -> None:
    """Outbox tests need a sender; no default ships (``RESEND_FROM``)."""
    monkeypatch.setenv("HIREEX_RESEND__FROM_ADDRESS", "HireEx <no-reply@example.com>")


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """In-memory sqlite with a minimal email_outbox + suppressions schema."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        # The migration's CREATE INDEX is idempotent — only the columns
        # the worker reads/writes are needed for the unit suite.
        await conn.execute(
            text(
                """
                CREATE TABLE email_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    to_email TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    body_text TEXT NOT NULL,
                    body_html TEXT NOT NULL,
                    reply_to TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    next_retry TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    sent_at TIMESTAMP,
                    dead_lettered_at TIMESTAMP,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    body_hash TEXT NOT NULL DEFAULT '',
                    delivered_at TIMESTAMP,
                    suppressed_at TIMESTAMP
                )
                """,
            ),
        )
        await conn.execute(
            text(
                """
                CREATE TABLE email_suppressions (
                    email TEXT PRIMARY KEY,
                    reason TEXT NOT NULL DEFAULT 'unsubscribe',
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    source_token TEXT
                )
                """,
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _enqueue(session: AsyncSession, *, email: str, subject: str = "Hi") -> None:
    await session.execute(
        text(
            """
            INSERT INTO email_outbox
                (to_email, subject, body_text, body_html, body_hash)
            VALUES (:e, :subject, 'plain', '<p>plain</p>', :hash)
            """,
        ),
        {"e": email, "subject": subject, "hash": email + subject},
    )
    await session.commit()


@respx.mock
async def test_outbox_retries_on_5xx(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Transient Resend 5xx bumps attempts; row stays pending."""
    monkeypatch.setenv("HIREEX_RESEND__API_KEY", "test-key")
    # Force settings reload so the api_key is visible to the worker.
    from core import config as cfg

    cfg._clear_user_caches()  # type: ignore[attr-defined]

    respx.post("https://api.resend.com/emails").mock(
        return_value=httpx.Response(503, json={"err": "down"}),
    )

    await _enqueue(session, email="alice@example.com")
    stats = await run_email_outbox(session)
    await session.commit()

    assert stats.rows_touched == 1
    assert stats.retried == 1
    assert stats.sent == 0
    row = (
        await session.execute(
            text("SELECT attempts, sent_at, last_error FROM email_outbox"),
        )
    ).first()
    assert row is not None
    assert row[0] == 1  # attempts bumped
    assert row[1] is None  # sent_at still NULL
    assert row[2] is not None  # error captured

    cfg._clear_user_caches()  # type: ignore[attr-defined]


@respx.mock
async def test_outbox_drains_on_2xx(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Successful 200 stamps sent_at and removes the row from selection."""
    monkeypatch.setenv("HIREEX_RESEND__API_KEY", "test-key")
    from core import config as cfg

    cfg._clear_user_caches()  # type: ignore[attr-defined]

    respx.post("https://api.resend.com/emails").mock(
        return_value=httpx.Response(200, json={"id": "abc"}),
    )

    await _enqueue(session, email="bob@example.com")
    stats = await run_email_outbox(session)
    await session.commit()

    assert stats.sent == 1
    row = (
        await session.execute(
            text("SELECT sent_at FROM email_outbox WHERE to_email='bob@example.com'"),
        )
    ).first()
    assert row is not None
    assert row[0] is not None

    cfg._clear_user_caches()  # type: ignore[attr-defined]


@respx.mock
async def test_outbox_dead_letters_on_4xx(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Permanent 4xx skips retries and dead-letters immediately."""
    monkeypatch.setenv("HIREEX_RESEND__API_KEY", "test-key")
    from core import config as cfg

    cfg._clear_user_caches()  # type: ignore[attr-defined]

    respx.post("https://api.resend.com/emails").mock(
        return_value=httpx.Response(422, json={"err": "bad email"}),
    )

    await _enqueue(session, email="bad@example")
    stats = await run_email_outbox(session)
    await session.commit()

    assert stats.dead_lettered == 1
    row = (
        await session.execute(
            text(
                "SELECT dead_lettered_at FROM email_outbox WHERE to_email='bad@example'"
            ),
        )
    ).first()
    assert row is not None
    assert row[0] is not None

    cfg._clear_user_caches()  # type: ignore[attr-defined]


async def test_outbox_short_circuits_on_suppression(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A suppressed address never reaches Resend — no HTTP attempt at all."""
    monkeypatch.setenv("HIREEX_RESEND__API_KEY", "test-key")
    from core import config as cfg

    cfg._clear_user_caches()  # type: ignore[attr-defined]

    await session.execute(
        text(
            "INSERT INTO email_suppressions (email) VALUES (:e)",
        ),
        {"e": "stop@example.com"},
    )
    await _enqueue(session, email="stop@example.com")
    await session.commit()

    # No respx mock — any leak to the network would 502 / DNS-fail.
    stats = await run_email_outbox(session)
    await session.commit()

    assert stats.suppressed == 1
    assert stats.sent == 0

    cfg._clear_user_caches()  # type: ignore[attr-defined]


# ----------------------------------------------------------------------------
# is_suppressed degrades cleanly on a missing table
# ----------------------------------------------------------------------------


async def test_is_suppressed_returns_false_on_missing_table() -> None:
    """When the table does not exist the check returns False, not raises."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        assert await is_suppressed(s, "x@example.com") is False
    await engine.dispose()


# ----------------------------------------------------------------------------
# Back-off math — exponential, capped
# ----------------------------------------------------------------------------


def test_backoff_grows_exponentially() -> None:
    """Each attempt doubles the delay, capped at one hour."""
    from core.maintenance.email_outbox_worker import _next_retry_at

    deltas = [
        (_next_retry_at(n) - _next_retry_at(0)).total_seconds()
        for n in (0, 1, 2, 3, 4, 5, 6, 7)
    ]
    # First few grow geometrically.
    assert deltas[1] - deltas[0] > 0
    assert (deltas[2] - deltas[0]) >= BACKOFF_BASE_SECS * 3
    # Cap kicks in at the high end (3600 s).
    assert max(deltas) <= 3600.0


def test_send_result_retry_semantics() -> None:
    """``SendResult`` carries the retry hint expected by the worker."""
    transient = SendResult(ok=False, status_code=0, retryable=True, error="x")
    permanent = SendResult(ok=False, status_code=422, retryable=False, error="y")
    success = SendResult(ok=True, status_code=200, retryable=False)
    assert transient.retryable
    assert not permanent.retryable
    assert success.ok
    assert success.status_code == 200


def test_max_attempts_default_is_eight() -> None:
    """The MAX_ATTEMPTS constant matches the runbook contract."""
    assert MAX_ATTEMPTS == 8


# ----------------------------------------------------------------------------
# post_resend — short-circuit on missing API key
# ----------------------------------------------------------------------------


async def test_post_resend_short_circuits_without_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No api_key → SendResult(ok=False, retryable=False, error=…)."""
    monkeypatch.delenv("HIREEX_RESEND__API_KEY", raising=False)
    from core import config as cfg

    cfg._clear_user_caches()  # type: ignore[attr-defined]
    settings = cfg.get_settings()
    result = await post_resend(
        settings,
        to="x@example.com",
        subject="Hi",
        html="<p>Hi</p>",
        text_body="Hi",
    )
    assert result.ok is False
    assert result.retryable is False
    assert result.error == "api_key_missing"
    cfg._clear_user_caches()  # type: ignore[attr-defined]
