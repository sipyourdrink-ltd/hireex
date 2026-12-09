"""Signed one-click stop-email tokens (no sign-in required)."""

from __future__ import annotations

import base64
import hashlib
import hmac
from uuid import UUID

_PURPOSE = "hireex-stop-email-v1"


def mint_stop_email_token(user_id: UUID, secret: str) -> str:
    """Create a URL-safe HMAC-SHA256 token bound to ``user_id``."""
    if not secret:
        raise ValueError("Signing secret is required")
    payload = f"{_PURPOSE}:{user_id}".encode()
    sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    raw = f"{user_id.hex}.".encode() + base64.urlsafe_b64encode(sig)
    return raw.decode("ascii").rstrip("=")


def verify_stop_email_token(token: str, secret: str) -> UUID | None:
    """Validate ``token`` and return the embedded ``user_id`` or ``None``."""
    if not token or not secret or "." not in token:
        return None
    uid_hex, _provided_b64 = token.split(".", 1)
    try:
        uid = UUID(hex=uid_hex)
    except ValueError:
        return None
    expected = mint_stop_email_token(uid, secret)
    if hmac.compare_digest(token, expected):
        return uid
    return None
