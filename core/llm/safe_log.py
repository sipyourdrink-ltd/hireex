"""Defence-in-depth secret redaction for log + exception messages (MT-185).

Many provider responses (OpenRouter, Resend, GoTrue) embed long-lived
credentials directly in the body — sometimes in error envelopes that
also carry a freshly-minted secret. Logging ``resp.text[:N]`` therefore
risks committing the secret to ``agent.log`` and downstream forwarders.

:func:`redact` strips known token shapes BEFORE the string lands in any
log line or exception message. It is intentionally over-eager: a false
positive on a non-secret string (rare; the patterns are tight) is far
cheaper than a false negative on a real key.

Token shapes covered:

* ``sk-or-v1-…``               — OpenRouter API keys.
* ``re_<hex>``                 — Resend API keys.
* ``Bearer <token>``           — generic Authorization header value.
* ``"key":"…"`` / ``"hash":…`` — JSON shapes inside provider response
  bodies (OR ``POST /api/v1/keys`` returns the key inside the data
  envelope; the top-level ``hash`` is public but ``key`` is the secret).
* ``password=…`` / ``apikey=…`` — query-string credentials.
"""

from __future__ import annotations

import re
from typing import Final

# Order matters: more specific patterns first so the generic Bearer
# fallback does not over-redact a substring already replaced upstream.
_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (
        re.compile(r"sk-or-v1-[A-Za-z0-9_-]{20,}"),
        "<redacted:OR_API_KEY>",
    ),
    (
        re.compile(r"\bre_[A-Za-z0-9]{16,}\b"),
        "<redacted:RESEND_API_KEY>",
    ),
    (
        re.compile(r"Bearer\s+[A-Za-z0-9._\-]{16,}", re.IGNORECASE),
        "Bearer <redacted:TOKEN>",
    ),
    (
        # JSON ``"key":"…"`` shape inside provider response bodies.
        # Tight to ``"key"`` to avoid over-redacting unrelated keys.
        re.compile(r'"key"\s*:\s*"[^"]+"'),
        '"key":"<redacted:KEY>"',
    ),
    (
        re.compile(r"(password|apikey|api_key|secret)\s*[:=]\s*\S+", re.IGNORECASE),
        r"\1=<redacted:CREDENTIAL>",
    ),
)


def redact(text: str | None) -> str:
    """Return ``text`` with every known secret pattern replaced.

    Args:
        text: Raw string that may carry an upstream response body, an
            exception message, or a header value.

    Returns:
        A copy of ``text`` with each match replaced by a tagged
        placeholder. ``None`` is mapped to the empty string so callers
        can interpolate the result without a guard.
    """
    if not text:
        return ""
    out = text
    for pattern, replacement in _PATTERNS:
        out = pattern.sub(replacement, out)
    return out


def hash_email(email: str | None) -> str:
    """Return a 12-char SHA-256 prefix of ``email`` for safe-to-log audit IDs.

    MT-194: log call sites that need to identify the user without
    leaking PII into ``docker logs`` / log forwarders / backups should
    log ``email_h=<hash_email(email)>`` instead of the raw address. The
    operator can reproduce the hash from the ``users.email`` column to
    correlate without storing the email anywhere observability-side.

    Args:
        email: Raw email address. Whitespace + case is normalised so a
            single user always hashes to the same value.

    Returns:
        First 12 hex chars of the SHA-256 of the lowercased, stripped
        email. Empty string when ``email`` is falsy — the caller can
        interpolate without a guard.
    """
    if not email:
        return ""
    from hashlib import sha256  # local — keeps the module import-light

    return sha256(email.strip().lower().encode("utf-8")).hexdigest()[:12]


def recipient_log_ref(address: str | None) -> str:
    """Return a log-safe reference to an email recipient.

    Only the domain and a short SHA-256 prefix of the whole address (see
    :func:`hash_email`) are logged, never the raw address:
    ``to_domain=example.com to_h=<12 hex>``. The operator can recompute
    the hash from ``users.email`` to correlate a log line with a user.

    Args:
        address: Raw recipient address; whitespace and case are normalised.

    Returns:
        The reference string; ``to_domain=-`` when there is no domain.
    """
    _, sep, domain = (address or "").strip().lower().rpartition("@")
    # Only emit a bounded, single-line domain. This is a log format,
    # not a validation policy for addresses accepted by the mail service.
    label = re.fullmatch(r"[a-z0-9.-]{1,253}", domain) if sep else None
    return f"to_domain={label.group() if label else '-'} to_h={hash_email(address)}"


__all__ = ["hash_email", "recipient_log_ref", "redact"]
