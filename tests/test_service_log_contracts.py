"""Regression tests for useful diagnostics without raw service input."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest
from core.admin import audit, email_client
from core.cache import proc_metrics
from core.i18n import messages
from core.llm.safe_log import hash_email, recipient_log_ref

from app.services import discovery


def test_recipient_reference_uses_only_digests():
    address = "Test User@Example.Org"
    domain_h = hash_email("example.org")
    assert recipient_log_ref(address) == f"to_domain_h={domain_h} to_h={hash_email(address)}"
    assert recipient_log_ref("another@EXAMPLE.ORG").startswith(f"to_domain_h={domain_h} ")
    assert "example.org" not in recipient_log_ref(address).lower()
    for suffix in ("private invalid", "private\nvalue", "private\rvalue", "private\u2028value"):
        malformed = "user@" + suffix
        assert recipient_log_ref(malformed) == f"to_domain_h=- to_h={hash_email(malformed)}"


async def test_mail_diagnostics_keep_correlation_but_omit_message_data(caplog):
    settings = SimpleNamespace(resend=SimpleNamespace(api_key=""))
    address = "member@example.org"
    result = await email_client.post_resend(
        settings, to=address, subject="personal subject", html="", text_body="body"
    )
    assert result.error == "api_key_missing"
    assert recipient_log_ref(address) in caplog.text
    assert "example.org" not in caplog.text
    assert "personal subject" not in caplog.text
    assert address not in caplog.text
    outcome = await email_client.enqueue_email_outcome(
        settings, to="private-input", subject="subject", body="body"
    )
    assert outcome == "failed"
    assert "invalid_to" in caplog.text
    assert "private-input" not in caplog.text


async def test_audit_failure_keeps_db_values_out_of_logs_and_still_raises(caplog):
    session = AsyncMock()
    session.execute.side_effect = RuntimeError("private database detail")
    with pytest.raises(RuntimeError, match="private database detail"):
        await audit.write_audit(
            session,
            actor_user_id=None,
            action="send_invite",
            target="member@example.org",
            required=True,
        )
    assert session.execute.await_args.args[0].compile().params["target"] == "member@example.org"
    assert "admin_audit.write_failed" in caplog.text
    assert "required=True" in caplog.text
    assert "member@example.org" not in caplog.text
    assert "private database detail" not in caplog.text


async def test_metrics_error_does_not_log_input_or_service_error(monkeypatch, caplog):
    client = AsyncMock()
    client.delete.side_effect = ValueError("private service detail")
    monkeypatch.setattr(proc_metrics, "_get_client", AsyncMock(return_value=client))
    with caplog.at_level("DEBUG", logger=proc_metrics.logger.name):
        await proc_metrics.reset("private name")
    assert "proc_metrics.reset" in caplog.text
    assert "private" not in caplog.text


def test_format_error_returns_template_without_logging_placeholder(monkeypatch, caplog):
    monkeypatch.setitem(messages._CATALOG["en"], "private-key", "{private-placeholder}")
    assert messages.t("en", "private-key", name="test") == "{private-placeholder}"
    assert "i18n format error" in caplog.text
    assert "private" not in caplog.text


async def test_unowned_discovery_preserves_structured_ids_and_outcome(monkeypatch, caplog):
    user_id = UUID(int=1)
    run_id = UUID(int=2)
    row = SimpleNamespace(status="active")
    domain_run = object()
    service = SimpleNamespace(
        fetch_row=AsyncMock(return_value=row),
        _claimed_executions=set(),
        clock=lambda: None,
    )
    monkeypatch.setattr(discovery, "to_domain", lambda value, **kwargs: domain_run)
    with caplog.at_level("DEBUG", logger=discovery.logger.name):
        outcome = await discovery.DiscoveryService._execute_locked(service, user_id, run_id)
    assert outcome.run is domain_run
    assert outcome.executed is False
    service.fetch_row.assert_awaited_once_with(user_id, run_id)
    record = next(r for r in caplog.records if r.name == discovery.logger.name)
    assert record.user_id == str(user_id)
    assert record.run_id == str(run_id)
    assert record.status == "active"
    assert record.getMessage() == "unowned active run; returning executed=False"


@pytest.mark.parametrize("status,retryable", [(503, True), (400, False), (0, True)])
async def test_resend_failures_preserve_classification_without_raw_details(
    monkeypatch, caplog, status, retryable
):
    settings = SimpleNamespace(
        resend=SimpleNamespace(api_key="test", from_address="sender@example.org", api_base="")
    )
    monkeypatch.setattr(email_client, "_build_payload", lambda *args, **kwargs: {})
    client = AsyncMock()
    client.__aenter__.return_value = client
    if status:
        client.post.return_value = httpx.Response(status, text="private provider detail")
    else:
        client.post.side_effect = httpx.ConnectError("private provider detail")
    monkeypatch.setattr(email_client.httpx, "AsyncClient", lambda **kwargs: client)
    result = await email_client.post_resend(
        settings, to="member@example.org", subject="personal subject", html="", text_body="body"
    )
    assert result.ok is False
    assert result.status_code == status
    assert result.retryable is retryable
    assert "private provider detail" in result.error
    assert hash_email("member@example.org") in caplog.text
    assert "member@example.org" not in caplog.text
    assert "private provider detail" not in caplog.text
    assert "personal subject" not in caplog.text
