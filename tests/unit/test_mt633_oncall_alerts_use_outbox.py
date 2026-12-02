"""MT-633 — on-call alerts must enqueue via the email outbox.

Three sites used to POST direct to ``api.resend.com/emails`` and on a
transient 5xx the alarm silently dropped:

* :func:`core.observability.auth_alarms._send_oncall_email`
* :func:`core.admin.monitoring._maybe_alert_keys_ratio`
* :func:`core.maintenance.alert_dispatcher._send_email`

After the fix every call goes through
:func:`core.admin.email_client.send_email`, which:

* enqueues onto ``email_outbox`` (worker drains with back-off on 5xx);
* short-circuits on ``email_suppressions`` rows;
* attaches RFC 8058 ``List-Unsubscribe`` headers via
  :func:`list_unsubscribe_headers`;
* derives a ``text`` mirror via :func:`html_to_text` so the multipart
  payload always carries both parts (Spamassassin's MIME_HTML_ONLY).

These tests assert the behavioural contract — they DO NOT touch the
network and they DO NOT assert the precise HTML body shape (that
belongs to ``test_email_deliverability``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _Settings:
    """Minimal Settings stub the alarms read."""

    class _Resend:
        api_key = "sk-resend-fake"
        api_base = "https://api.resend.com"
        from_address = "HireEx <no-reply@example.com>"
        reply_to = "hello@example.com"

    class _Observability:
        oncall_email = "oncall@example.com"

    resend = _Resend()
    observability = _Observability()


@pytest.fixture
def patch_settings(monkeypatch: pytest.MonkeyPatch) -> _Settings:
    """Stub ``get_settings`` to return the fake."""
    fake = _Settings()
    monkeypatch.setattr(
        "core.config.get_settings",
        lambda: fake,
    )
    return fake


# ---------------------------------------------------------------------------
# auth_alarms._send_oncall_email — already converted before this commit;
# the test locks in the contract so a future revert can not regress.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_alarms_send_oncall_email_routes_through_send_email(
    monkeypatch: pytest.MonkeyPatch,
    patch_settings: _Settings,
) -> None:
    """Auth alarm enqueues via ``send_email``, never via raw httpx."""
    from core.observability import auth_alarms

    enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr("core.admin.email_client.send_email", enqueue)
    # ``html_to_text`` is invoked for the text mirror — keep the real one.

    ok = await auth_alarms._send_oncall_email(
        "fail_rate",
        "[HireEx alarm] fail_rate breach",
        "<h2>fail_rate</h2><p>20%</p>",
    )
    assert ok is True
    enqueue.assert_awaited_once()
    kwargs = enqueue.await_args.kwargs
    assert kwargs["to"] == patch_settings.observability.oncall_email
    assert kwargs["subject"].startswith("[HireEx alarm]")
    # text mirror MUST be derived from html, not the raw HTML markup.
    assert "<h2>" not in kwargs["body"]
    assert "fail_rate" in kwargs["body"]
    assert kwargs["html"].startswith("<h2>")
    assert kwargs["session"] is None


@pytest.mark.asyncio
async def test_auth_alarms_skip_when_oncall_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No enqueue when ``oncall_email`` is missing — no silent burn."""
    from core.observability import auth_alarms

    fake = _Settings()
    fake.observability = type("Obs", (), {"oncall_email": ""})()
    monkeypatch.setattr("core.config.get_settings", lambda: fake)
    enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr("core.admin.email_client.send_email", enqueue)

    ok = await auth_alarms._send_oncall_email(
        "fail_rate",
        "subj",
        "<p>html</p>",
    )
    assert ok is False
    enqueue.assert_not_awaited()


# ---------------------------------------------------------------------------
# monitoring._maybe_alert_keys_ratio — converted in this commit.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_monitoring_keys_ratio_alert_routes_through_send_email(
    monkeypatch: pytest.MonkeyPatch,
    patch_settings: _Settings,
) -> None:
    """OR-leak alert enqueues via the outbox + uses ``format_oncall_alert``."""
    from core.admin import monitoring

    # Reset the in-process throttle so the alert actually fires.
    monitoring._OR_LAST_RATIO_ALERT_TS["openrouter_keys_ratio"] = 0.0

    enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr("core.admin.email_client.send_email", enqueue)

    await monitoring._maybe_alert_keys_ratio(
        ratio=2.0,
        keys_count=50,
        users_count=25,
    )
    enqueue.assert_awaited_once()
    kwargs = enqueue.await_args.kwargs
    assert kwargs["to"] == patch_settings.observability.oncall_email
    assert "OpenRouter" in kwargs["subject"]
    assert "ratio=2.00" in kwargs["subject"]
    # Body must be plain text (no HTML markup leaking into the text part).
    assert "<" not in kwargs["body"]
    # HTML must come from the shared ``format_oncall_alert`` helper —
    # it always opens with <h2>.
    assert kwargs["html"].startswith("<h2>")
    assert kwargs["session"] is None


@pytest.mark.asyncio
async def test_monitoring_alert_below_crit_does_not_enqueue(
    monkeypatch: pytest.MonkeyPatch,
    patch_settings: _Settings,
) -> None:
    """Sub-threshold ratio is silent."""
    from core.admin import monitoring

    monitoring._OR_LAST_RATIO_ALERT_TS["openrouter_keys_ratio"] = 0.0
    enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr("core.admin.email_client.send_email", enqueue)

    await monitoring._maybe_alert_keys_ratio(
        ratio=0.5,
        keys_count=5,
        users_count=10,
    )
    enqueue.assert_not_awaited()


# ---------------------------------------------------------------------------
# alert_dispatcher._send_email — converted in this commit.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_alert_dispatcher_routes_through_send_email(
    monkeypatch: pytest.MonkeyPatch,
    patch_settings: _Settings,
) -> None:
    """Cron-failure alert enqueues via the outbox; runbook in HTML."""
    from core.maintenance import alert_dispatcher
    from core.maintenance.alert_dispatcher import FlowFailure

    # Bind the fake on the module's top-level import.
    monkeypatch.setattr(
        alert_dispatcher,
        "get_settings",
        lambda: patch_settings,
    )
    enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr("core.admin.email_client.send_email", enqueue)

    failure = FlowFailure(
        name="ingest_us_feeds",
        consecutive=4,
        last_error="HTTPError: 503\n  at line 42",
        last_started_at=datetime(2026, 4, 27, 6, 30, tzinfo=UTC),
    )
    ok = await alert_dispatcher._send_email(failure)
    assert ok is True
    enqueue.assert_awaited_once()
    kwargs = enqueue.await_args.kwargs
    assert kwargs["to"] == patch_settings.observability.oncall_email
    assert "ingest_us_feeds" in kwargs["subject"]
    assert "consecutive_fail=4" in kwargs["subject"]
    # The body carries the truncated traceback as plain text.
    assert "HTTPError: 503" in kwargs["body"]
    # HTML carries the format_oncall_alert frame + a <pre> block
    # holding the escaped traceback so the operator sees it inline.
    assert kwargs["html"].startswith("<h2>")
    assert "<pre" in kwargs["html"]
    assert "cron-failure-recovery" in kwargs["html"]
    assert kwargs["session"] is None


@pytest.mark.asyncio
async def test_alert_dispatcher_skip_when_oncall_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No enqueue when on-call inbox is empty."""
    from core.maintenance import alert_dispatcher
    from core.maintenance.alert_dispatcher import FlowFailure

    fake = _Settings()
    fake.observability = type("Obs", (), {"oncall_email": ""})()
    # ``alert_dispatcher`` imports ``get_settings`` at module top, so the
    # patch must target the bound name in that module — patching
    # ``core.config.get_settings`` does NOT rebind the import.
    monkeypatch.setattr(alert_dispatcher, "get_settings", lambda: fake)
    enqueue = AsyncMock(return_value=True)
    monkeypatch.setattr("core.admin.email_client.send_email", enqueue)

    failure = FlowFailure(
        name="x",
        consecutive=1,
        last_error="boom",
        last_started_at=datetime.now(UTC),
    )
    ok = await alert_dispatcher._send_email(failure)
    assert ok is False
    enqueue.assert_not_awaited()


# ---------------------------------------------------------------------------
# format_oncall_alert helper
# ---------------------------------------------------------------------------


def test_format_oncall_alert_escapes_user_supplied_values() -> None:
    """Untrusted ``value`` strings are HTML-escaped."""
    from core.admin.email_client import format_oncall_alert

    html = format_oncall_alert(
        "Test alarm",
        {"Detail": "<script>alert(1)</script>"},
        runbook="dev/runbooks/x.md",
    )
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "<h2>Test alarm</h2>" in html
    assert "<code>dev/runbooks/x.md</code>" in html


def test_format_oncall_alert_no_runbook_block_when_omitted() -> None:
    """``runbook=None`` drops the trailing ``<p>Runbook: …</p>`` block."""
    from core.admin.email_client import format_oncall_alert

    html = format_oncall_alert("name", {"k": "v"})
    assert "Runbook" not in html
