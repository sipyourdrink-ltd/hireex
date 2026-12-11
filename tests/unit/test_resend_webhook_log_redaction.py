"""Resend webhook logs never carry a raw recipient address.

Every event branch of ``_handle_event`` logs the recipient; the record
must hold only the shared redacted reference (``to_domain_h=… to_h=…``,
:func:`core.llm.safe_log.recipient_log_ref`). The
failure paths (``delivered_update_skipped`` / ``soft_bump_skipped``)
are exercised with a session whose ``execute`` raises.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import AsyncMock

import pytest

from api.routes import webhooks_resend as wr
from core.llm.safe_log import hash_email, recipient_log_ref

_ADDRESS = "Jane.Roe+alerts@Example.com"
_LOCAL = "jane.roe+alerts"


class _OkSession:
    def __init__(self) -> None:
        self.execute = AsyncMock(return_value=None)
        self.bind = None


class _FailingSession:
    def __init__(self) -> None:
        self.execute = AsyncMock(side_effect=RuntimeError("db down"))
        self.bind = None


def _assert_no_raw_address(records: list[logging.LogRecord]) -> None:
    assert records, "expected at least one log record"
    for rec in records:
        rendered = rec.getMessage().lower()
        assert _ADDRESS.lower() not in rendered, rendered
        assert _LOCAL not in rendered, rendered
        assert "example.com" not in rendered, rendered
        for arg in rec.args or ():
            assert _LOCAL not in str(arg).lower(), rec.args


def test_recipient_log_ref_hashes_domain_and_address() -> None:
    out = recipient_log_ref(_ADDRESS)
    domain_h = hash_email("example.com")
    assert out == f"to_domain_h={domain_h} to_h={hash_email(_ADDRESS)}"
    assert _LOCAL not in out
    # Stable across case / whitespace so the operator can correlate.
    assert recipient_log_ref(f"  {_ADDRESS.upper()} ") == out
    assert recipient_log_ref("") == "to_domain_h=- to_h="
    assert recipient_log_ref(None) == "to_domain_h=- to_h="
    assert "@" not in recipient_log_ref("no-at-sign")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_type", "data"),
    [
        ("email.bounced", {"to": [_ADDRESS], "bounce": {"type": "Permanent"}}),
        ("email.bounced", {"to": [_ADDRESS], "bounce": {"type": "Transient"}}),
        ("email.complained", {"to": _ADDRESS}),
        ("email.delivery_delayed", {"to": [_ADDRESS]}),
        ("email.delivered", {"to": [_ADDRESS]}),
    ],
)
async def test_event_logs_do_not_contain_raw_address(
    caplog: pytest.LogCaptureFixture,
    event_type: str,
    data: dict[str, Any],
) -> None:
    for session in (_OkSession(), _FailingSession()):
        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger=wr.logger.name):
            try:
                await wr._handle_event(
                    session,  # type: ignore[arg-type]
                    event_type=event_type,
                    data=data,
                    event_id="evt_1",
                )
            except RuntimeError:
                # The suppression INSERT propagates DB errors by design;
                # only the log content matters here.
                pass
        records = [r for r in caplog.records if r.name == wr.logger.name]
        if records:
            _assert_no_raw_address(records)


@pytest.mark.asyncio
async def test_bounce_log_carries_redacted_form(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.INFO, logger=wr.logger.name):
        await wr._handle_event(
            _OkSession(),  # type: ignore[arg-type]
            event_type="email.bounced",
            data={"to": [_ADDRESS], "bounce": {"type": "Permanent"}},
            event_id="evt_2",
        )
    messages = [r.getMessage() for r in caplog.records if r.name == wr.logger.name]
    assert any(recipient_log_ref(_ADDRESS) in m for m in messages), messages
    _assert_no_raw_address(
        [r for r in caplog.records if r.name == wr.logger.name],
    )
