"""LS-adapter parity tests — adapter is a true wrapping of the legacy code.

The legacy module exposes signature verification, event parsing, and
hosted-checkout via free functions reading from ``BillingSettings``
(env). The adapter pulls credentials from ``config_jsonb`` instead but
must produce IDENTICAL outputs for the same inputs.

These tests assert four parity properties:

1. **Signature acceptance**: a body the legacy ``verify_webhook``
   accepts is also accepted by ``LemonSqueezyAdapter.verify_webhook``
   when the same secret is in ``config_jsonb``.
2. **Signature rejection**: a tampered body fails BOTH paths.
3. **Event translation**: a known LS event payload yields a
   :class:`NormalisedEvent` whose ``kind`` matches the documented
   ``_EVENT_KIND_MAP`` entry.
4. **Empty body / unknown event**: the adapter returns ``None`` from
   ``parse_event`` for non-actionable payloads, mirroring the legacy
   ``process_event`` "ignored" branch.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import hashlib
import hmac
import json

import pytest

from core.billing import lemonsqueezy as legacy
from core.billing.processors.adapters.lemonsqueezy import (
    _EVENT_KIND_MAP,
    LemonSqueezyAdapter,
    _hireex_to_legacy_token,
    _legacy_token_to_hireex,
)
from core.billing.processors.base import NormalisedEvent
from core.config import _clear_user_caches

_SECRET = "test-webhook-secret-min-32-bytes-please"


@pytest.fixture(autouse=True)
def _patch_legacy_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wire LS env so the legacy ``verify_webhook`` runs offline."""
    monkeypatch.setenv("LEMONSQUEEZY_API_KEY", "test-api-key")
    monkeypatch.setenv("LEMONSQUEEZY_WEBHOOK_SECRET", _SECRET)
    monkeypatch.setenv("LEMONSQUEEZY_STORE_ID", "test-store-1")
    _clear_user_caches()
    yield
    _clear_user_caches()


def _sign(body: bytes, secret: str = _SECRET) -> str:
    """Hex digest matching what LS sends in ``X-Signature``."""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _adapter() -> LemonSqueezyAdapter:
    """Build an adapter against the same secret the legacy module uses."""
    return LemonSqueezyAdapter(
        config={
            "api_key": "test-api-key",
            "webhook_secret": _SECRET,
            "store_id": "test-store-1",
            "catalog": {
                "plan_plus": "1001",
                "plan_pro": "1002",
                "topup_5usd": "2005",
            },
        },
    )


# ---------------------------------------------------------------------------
# 1. Signature acceptance — adapter agrees with legacy on a valid body.
# ---------------------------------------------------------------------------


def test_signature_valid_unknown_event_passes_both() -> None:
    """Legacy + adapter both accept a well-signed unknown-event body."""
    body = b'{"meta":{"event_name":"subscription.test_event"}}'
    sig = _sign(body)

    legacy_ok = legacy.verify_webhook(body, sig)
    adapter = _adapter()
    adapter_ok = asyncio.run(
        adapter.verify_webhook(
            headers={"x-signature": sig},
            raw_body=body,
        ),
    )
    assert legacy_ok is True
    assert adapter_ok is True


def test_signature_fresh_known_event_passes_both() -> None:
    """A fresh ``order_created`` body verifies on both code paths."""
    fresh_stamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    body = (
        b'{"meta":{"event_name":"order_created"},'
        b'"data":{"attributes":{"created_at":"' + fresh_stamp.encode() + b'"}}}'
    )
    sig = _sign(body)

    legacy_ok = legacy.verify_webhook(body, sig)
    adapter = _adapter()
    adapter_ok = asyncio.run(
        adapter.verify_webhook(
            headers={"x-signature": sig},
            raw_body=body,
        ),
    )
    assert legacy_ok is True
    assert adapter_ok is True


# ---------------------------------------------------------------------------
# 2. Signature rejection — both paths reject tamper / wrong secret.
# ---------------------------------------------------------------------------


def test_signature_tampered_body_rejected_both() -> None:
    """One byte off → digest mismatch → both reject."""
    body = b'{"meta":{"event_name":"subscription.test_event"}}'
    sig = _sign(body)
    tampered = body + b" "

    legacy_ok = legacy.verify_webhook(tampered, sig)
    adapter = _adapter()
    adapter_ok = asyncio.run(
        adapter.verify_webhook(
            headers={"x-signature": sig},
            raw_body=tampered,
        ),
    )
    assert legacy_ok is False
    assert adapter_ok is False


def test_signature_known_event_no_timestamp_rejected_both() -> None:
    """MT-523: parity on the missing-timestamp + known-event reject path."""
    body = b'{"meta":{"event_name":"subscription_created"}}'
    sig = _sign(body)
    legacy_ok = legacy.verify_webhook(body, sig)
    adapter_ok = asyncio.run(
        _adapter().verify_webhook(
            headers={"x-signature": sig},
            raw_body=body,
        ),
    )
    assert legacy_ok is False
    assert adapter_ok is False


def test_signature_missing_header_rejected() -> None:
    """No ``X-Signature`` header → false (no exception)."""
    body = b'{"x":"y"}'
    adapter_ok = asyncio.run(
        _adapter().verify_webhook(headers={}, raw_body=body),
    )
    assert adapter_ok is False


# ---------------------------------------------------------------------------
# 3. Event translation — every LS event name maps to a known kind.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ls_event_name", "expected_kind"),
    sorted(_EVENT_KIND_MAP.items()),
)
def test_parse_event_kind_mapping(
    ls_event_name: str,
    expected_kind: str,
) -> None:
    """Every LS event name in ``_EVENT_KIND_MAP`` produces the right kind."""
    payload = {
        "meta": {
            "event_name": ls_event_name,
            "webhook_id": "evt-test-1",
            "custom_data": {"plan_or_topup": "plus", "user_id": "abc"},
        },
        "data": {
            "id": "data-id-1",
            "attributes": {
                "customer_id": 42,
                "variant_id": "1001",
                "currency": "USD",
                "total": 1500,
                "created_at": "2026-05-01T00:00:00Z",
            },
        },
    }
    body = json.dumps(payload).encode("utf-8")
    event = _adapter().parse_event(body)
    assert isinstance(event, NormalisedEvent)
    assert event.kind == expected_kind
    assert event.currency == "USD"
    assert event.raw_event_id == "evt-test-1"


def test_parse_event_uses_catalog_for_hireex_slug() -> None:
    """Variant id lookup hits the in-memory catalog for ``hireex_slug``."""
    payload = {
        "meta": {
            "event_name": "order_created",
            "webhook_id": "evt-2",
            "custom_data": {"plan_or_topup": "topup_5"},
        },
        "data": {
            "id": "ord-1",
            "attributes": {
                "customer_id": 7,
                "variant_id": "2005",
                "currency": "USD",
                "total": 500,
                "created_at": "2026-05-01T01:00:00Z",
            },
        },
    }
    body = json.dumps(payload).encode("utf-8")
    event = _adapter().parse_event(body)
    assert event is not None
    assert event.hireex_slug == "topup_5usd"


def test_parse_event_refund_amount_is_negative() -> None:
    """Refunds carry NEGATIVE ``amount_cents`` per the contract."""
    payload = {
        "meta": {"event_name": "order_refunded", "webhook_id": "evt-3"},
        "data": {
            "id": "ord-1",
            "attributes": {
                "customer_id": 7,
                "variant_id": "2005",
                "currency": "USD",
                "total": 500,
                "created_at": "2026-05-01T02:00:00Z",
            },
        },
    }
    body = json.dumps(payload).encode("utf-8")
    event = _adapter().parse_event(body)
    assert event is not None
    assert event.kind == "refund_issued"
    assert event.amount_cents == -500


# ---------------------------------------------------------------------------
# 4. Empty / unknown bodies are no-ops.
# ---------------------------------------------------------------------------


def test_parse_event_unknown_event_returns_none() -> None:
    """Event names outside ``_EVENT_KIND_MAP`` decode to ``None``."""
    payload = {"meta": {"event_name": "store_updated"}, "data": {}}
    body = json.dumps(payload).encode("utf-8")
    assert _adapter().parse_event(body) is None


def test_parse_event_empty_returns_none() -> None:
    """Empty body returns ``None``."""
    assert _adapter().parse_event(b"") is None


def test_parse_event_malformed_returns_none() -> None:
    """Non-JSON body returns ``None``."""
    assert _adapter().parse_event(b"<<<not-json>>>") is None


# ---------------------------------------------------------------------------
# Slug translation helpers
# ---------------------------------------------------------------------------


def test_hireex_to_legacy_token_round_trip() -> None:
    """``plan_plus`` → ``plus`` → ``plan_plus`` round-trips."""
    assert _hireex_to_legacy_token("plan_plus") == "plus"
    assert _legacy_token_to_hireex("plus") == "plan_plus"


def test_hireex_to_legacy_token_unsupported_raises() -> None:
    """An unrecognised hireex slug raises ``ValueError``."""
    with pytest.raises(ValueError, match="Unsupported hireex_slug"):
        _hireex_to_legacy_token("plan_unobtainium")
