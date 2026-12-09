"""MT-902 — ``audit_email_send`` shapes the admin audit row consistently.

The admin send paths now share a tri-state outcome
(:class:`core.admin.email_client.GotrueSendResult`); this helper
folds the ``GotrueSendResult`` → audit-payload mapping into one place
so every caller writes the same JSON keys.
"""

from __future__ import annotations

from typing import Any

import pytest

from core.admin.audit import audit_email_send


class _RecordingSession:
    """Stub AsyncSession that captures the exact SQL + params written.

    ``write_audit`` runs an INSERT against ``admin_audit``; we capture
    the bound params so the test can assert on the JSON payload shape.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.bind = None

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> Any:
        params = stmt.compile().params if hasattr(stmt, "compile") else {}
        self.calls.append(dict(params))

        class _R:
            def scalar_one_or_none(self) -> None:
                return None

        return _R()


@pytest.mark.asyncio
async def test_audit_email_send_writes_canonical_payload() -> None:
    """Standard ok-path captures sent / reason / via / attempts."""
    sess = _RecordingSession()
    await audit_email_send(
        sess,  # type: ignore[arg-type]
        actor_user_id="00000000-0000-0000-0000-000000000aaa",
        actor_email="ops@example.com",
        target_email="user@example.com",
        sent=True,
        reason="ok",
        via="admin_invite",
        attempts=1,
    )
    assert len(sess.calls) == 1
    row = sess.calls[0]
    assert row["action"] == "send_invite"
    assert row["target"] == "user@example.com"
    assert row["actor_email"] == "ops@example.com"
    payload_json = row["payload"]
    assert isinstance(payload_json, str)
    import json as _json

    payload = _json.loads(payload_json)
    assert payload["sent"] is True
    assert payload["reason"] == "ok"
    assert payload["via"] == "admin_invite"
    assert payload["attempts"] == 1
    # No retry_after_s key on the ok path.
    assert "retry_after_s" not in payload


@pytest.mark.asyncio
async def test_audit_email_send_records_retry_after_on_rate_limit() -> None:
    """A rate-limited send carries ``retry_after_s`` for replay."""
    sess = _RecordingSession()
    await audit_email_send(
        sess,  # type: ignore[arg-type]
        actor_user_id=None,
        actor_email="ops@example.com",
        target_email="user@example.com",
        sent=False,
        reason="rate_limited",
        via="admin_bulk_invite",
        retry_after_s=120,
        attempts=1,
        extra={"bulk": True},
    )
    import json as _json

    payload = _json.loads(sess.calls[0]["payload"])
    assert payload["sent"] is False
    assert payload["reason"] == "rate_limited"
    assert payload["retry_after_s"] == 120
    # Caller-supplied extras land on the row.
    assert payload["bulk"] is True


@pytest.mark.asyncio
async def test_audit_email_send_records_suppression() -> None:
    """A suppressed send is auditable as ``sent=False, reason=suppressed``."""
    sess = _RecordingSession()
    await audit_email_send(
        sess,  # type: ignore[arg-type]
        actor_user_id="00000000-0000-0000-0000-000000000aaa",
        actor_email="ops@example.com",
        target_email="off@list.com",
        sent=False,
        reason="suppressed",
        via="admin_invite",
        attempts=0,
    )
    import json as _json

    payload = _json.loads(sess.calls[0]["payload"])
    assert payload["sent"] is False
    assert payload["reason"] == "suppressed"
    assert payload["attempts"] == 0
