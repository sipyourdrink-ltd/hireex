"""MT-904 — boot-time Resend account-binding self-check.

The HireEx deploy has TWO Resend identities (GoTrue SMTP creds +
``RESEND_API_KEY``); they MUST point at the same Resend account or
polite-decline / preflight emails silently land on an unmonitored
dashboard. ``verify_resend_account`` probes ``GET /domains`` +
``GET /api-keys`` at boot and surfaces the outcome through
``ResendHealth`` so the admin banner can render actionable copy.

Tests cover:

* No ``RESEND_API_KEY`` → ``reason="skipped"`` + ``ok=True``; the
  CI / dev-without-secrets boot stays green.
* Verified domain → ``reason="ok"`` + ``account_id`` resolved.
* Domain not verified → ``reason="domain_not_verified"`` + the
  banner ``details`` sentence names the env var to fix.
* ``smtp_account_id`` pin mismatched → ``reason="account_mismatch"``.
* Transport error / 401 on ``GET /domains`` →
  ``reason="probe_failed"``.
* Bare-domain ``from_address`` (no display name) is parsed correctly.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from core.admin.email_client import (
    ResendHealth,
    _extract_from_domain,
    verify_resend_account,
)
from core.config import Settings


def _settings(*, api_key: str = "re_xxx", smtp_account_id: str = "") -> Settings:
    """Build a Settings stub for the probe.

    ``from_address`` is the prod default (display name + bracketed
    address) so the parser exercises both the display-name strip path
    and the domain-extract.
    """
    s = Settings()
    s.resend.api_key = api_key
    s.resend.api_base = "https://api.resend.test"
    s.resend.from_address = "HireEx <no-reply@example.com>"
    s.resend.smtp_account_id = smtp_account_id
    return s


# ---------------------------------------------------------------------------
# from_address parser — quick unit guards
# ---------------------------------------------------------------------------


def test_extract_domain_handles_display_name() -> None:
    """``"Brand <user@host>"`` → ``"host"``."""
    assert _extract_from_domain("HireEx <no-reply@example.com>") == "example.com"


def test_extract_domain_handles_bare_email() -> None:
    """``"user@host"`` → ``"host"``."""
    assert _extract_from_domain("no-reply@example.com") == "example.com"


def test_extract_domain_returns_none_on_unparseable() -> None:
    """Garbage input returns ``None`` so the caller surfaces a probe-fail."""
    assert _extract_from_domain("not an address") is None
    assert _extract_from_domain("") is None


# ---------------------------------------------------------------------------
# Probe — happy path + skip
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_probe_skipped_when_no_key() -> None:
    """Empty API key → ``reason="skipped"``; CI boot stays green."""
    s = _settings(api_key="")
    health = await verify_resend_account(s)
    assert isinstance(health, ResendHealth)
    assert health.ok is True
    assert health.reason == "skipped"


@pytest.mark.asyncio
async def test_probe_ok_with_verified_domain() -> None:
    """Verified domain + account_id resolved → ``reason="ok"``."""
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://api.resend.test/domains").mock(
            return_value=httpx.Response(
                200,
                json={
                    "data": [
                        {"name": "example.com", "status": "verified"},
                        {"name": "other.example", "status": "verified"},
                    ],
                },
            ),
        )
        mock.get("https://api.resend.test/api-keys").mock(
            return_value=httpx.Response(
                200,
                json={"data": [{"id": "re_key_aaa"}]},
            ),
        )
        health = await verify_resend_account(s)
    assert health.ok is True
    assert health.reason == "ok"
    assert health.from_domain == "example.com"
    assert health.domain_verified is True
    assert health.account_id == "re_key_aaa"


# ---------------------------------------------------------------------------
# Probe — failure modes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_probe_domain_not_verified_surfaces_actionable_copy() -> None:
    """An un-verified domain returns ``domain_not_verified`` + a fix sentence."""
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://api.resend.test/domains").mock(
            return_value=httpx.Response(
                200,
                json={"data": [{"name": "example.com", "status": "pending"}]},
            ),
        )
        mock.get("https://api.resend.test/api-keys").mock(
            return_value=httpx.Response(200, json={"data": []}),
        )
        health = await verify_resend_account(s)
    assert health.ok is False
    assert health.reason == "domain_not_verified"
    assert "RESEND_API_KEY" in health.details
    assert health.from_domain == "example.com"


@pytest.mark.asyncio
async def test_probe_account_mismatch_when_smtp_pin_set() -> None:
    """When ``smtp_account_id`` is pinned and differs, surface ``account_mismatch``."""
    s = _settings(smtp_account_id="re_smtp_BBB")
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://api.resend.test/domains").mock(
            return_value=httpx.Response(
                200,
                json={"data": [{"name": "example.com", "status": "verified"}]},
            ),
        )
        mock.get("https://api.resend.test/api-keys").mock(
            return_value=httpx.Response(
                200,
                json={"data": [{"id": "re_rest_AAA"}]},
            ),
        )
        health = await verify_resend_account(s)
    assert health.ok is False
    assert health.reason == "account_mismatch"
    assert "RESEND_SMTP_PASS_HIREEX" in health.details


@pytest.mark.asyncio
async def test_probe_handles_transport_error() -> None:
    """Network failure → ``probe_failed`` with the error sentence."""
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://api.resend.test/domains").mock(
            side_effect=httpx.ConnectError("name resolution failed"),
        )
        # ``api-keys`` is never reached because the gather failed first.
        health = await verify_resend_account(s)
    assert health.ok is False
    assert health.reason == "probe_failed"
    assert "Resend API unreachable" in health.details


@pytest.mark.asyncio
async def test_probe_handles_401_on_domains() -> None:
    """A 401 on ``GET /domains`` (bad key) maps to ``probe_failed``."""
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://api.resend.test/domains").mock(
            return_value=httpx.Response(401, text="unauthorized"),
        )
        mock.get("https://api.resend.test/api-keys").mock(
            return_value=httpx.Response(200, json={"data": []}),
        )
        health = await verify_resend_account(s)
    assert health.ok is False
    assert health.reason == "probe_failed"
    assert "401" in health.details


@pytest.mark.asyncio
async def test_probe_handles_unparseable_from_address() -> None:
    """A malformed ``from_address`` short-circuits the probe."""
    s = _settings()
    s.resend.from_address = "no-at-sign-here"
    health = await verify_resend_account(s)
    assert health.ok is False
    assert health.reason == "probe_failed"
    assert health.from_domain is None
    assert "RESEND_FROM" in health.details


@pytest.mark.asyncio
async def test_probe_tolerates_bare_list_domains_payload() -> None:
    """Resend's older shape (bare list) still parses without error."""
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        mock.get("https://api.resend.test/domains").mock(
            return_value=httpx.Response(
                200,
                json=[{"name": "example.com", "status": "verified"}],
            ),
        )
        mock.get("https://api.resend.test/api-keys").mock(
            return_value=httpx.Response(200, json={"data": [{"id": "x"}]}),
        )
        health = await verify_resend_account(s)
    assert health.ok is True
    assert health.reason == "ok"
