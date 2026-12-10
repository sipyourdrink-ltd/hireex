"""HMAC-signed unsubscribe tokens (MT-160).

RFC 8058 one-click unsubscribe needs a tamper-proof token in the link
that lets the recipient flip their suppression bit without an active
session. We sign ``email + issued_at`` with an HMAC-SHA256 keyed off
``settings.auth.jwt_secret`` (already a secret in env, no new key
material to rotate); the verifier accepts tokens up to
``MAX_AGE_DAYS`` old. Replay is fine — re-flipping a suppression row
is idempotent — but we still scope the lifetime so a leaked archive
cannot be replayed years later.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time
from typing import Final

# Tokens older than this are rejected. 30 days covers a "saved-for-later"
# inbox scenario without granting a forever-replayable URL.
MAX_AGE_DAYS: Final[int] = 30
_MAX_AGE_SECS: Final[int] = MAX_AGE_DAYS * 24 * 3600


def _b64url_encode(raw: bytes) -> str:
    """URL-safe base64 without padding (`=`) — keeps the link short."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    """Inverse of :func:`_b64url_encode`; pads back to a multiple of 4."""
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def sign_unsubscribe_token(email: str, secret: str) -> str:
    """Return an opaque token binding ``email`` to a timestamp.

    Args:
        email: lower-cased recipient address.
        secret: HMAC key — typically ``settings.auth.jwt_secret``.

    Returns:
        ``"<b64email>.<issued_unix>.<b64sig>"``. Safe to embed in a URL
        (only ``-_.0-9A-Za-z``). The verifier reverses the split.
    """
    email_norm = (email or "").strip().lower()
    issued = str(int(time.time()))
    payload = f"{email_norm}|{issued}".encode()
    sig = hmac.new(
        (secret or "").encode("utf-8"),
        payload,
        hashlib.sha256,
    ).digest()
    return ".".join(
        (
            _b64url_encode(email_norm.encode("utf-8")),
            issued,
            _b64url_encode(sig),
        ),
    )


def verify_unsubscribe_token(
    token: str,
    secret: str,
    *,
    max_age_secs: int = _MAX_AGE_SECS,
) -> str | None:
    """Return the email iff ``token`` is well-formed, signed, and fresh.

    Args:
        token: opaque string produced by :func:`sign_unsubscribe_token`.
        secret: same HMAC key the signer used.
        max_age_secs: reject tokens older than this many seconds.

    Returns:
        The lower-cased email or ``None`` on any verification failure.
        Constant-time HMAC comparison keeps timing-side-channel risk low.
    """
    if not token or not secret:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    email_b64, issued_str, sig_b64 = parts
    try:
        email = _b64url_decode(email_b64).decode("utf-8")
        issued = int(issued_str)
        sig = _b64url_decode(sig_b64)
    except (UnicodeDecodeError, ValueError):
        return None
    if int(time.time()) - issued > max_age_secs:
        return None
    expected = hmac.new(
        secret.encode("utf-8"),
        f"{email}|{issued}".encode(),
        hashlib.sha256,
    ).digest()
    if not hmac.compare_digest(sig, expected):
        return None
    return email


__all__ = (
    "MAX_AGE_DAYS",
    "sign_unsubscribe_token",
    "verify_unsubscribe_token",
)
