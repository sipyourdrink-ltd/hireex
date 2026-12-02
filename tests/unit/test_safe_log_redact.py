"""MT-185: redaction guarantees for log + exception messages.

The :func:`core.llm.safe_log.redact` helper is the project's
defence-in-depth substrate. Any path that interpolates an upstream
response body (OpenRouter, Resend, GoTrue) must run through it before
the string lands in a log line — otherwise a 4xx-with-key envelope
from OR (observed during the 2026-04-25 free-pool incident) writes a
working ``sk-or-v1-…`` token straight into ``agent.log``.
"""

from __future__ import annotations

import pytest

from core.llm.safe_log import redact


@pytest.mark.parametrize(
    ("raw", "leaked_secret"),
    [
        # OR error envelope with embedded freshly-minted key inside JSON.
        # The JSON ``"key":"…"`` pattern fires first (more specific shape),
        # so the secret is redacted under ``<redacted:KEY>``; either tag
        # is acceptable as long as the literal token is gone.
        (
            "OR keys.create failed: 400 "
            '{"data":{"key":"sk-or-v1-FORGED-FULL-KEY-1234567890ABCD","hash":"h"}}',
            "sk-or-v1-FORGED-FULL-KEY-1234567890ABCD",
        ),
        # Bare OR key outside JSON (e.g. concatenated into an exception
        # message) — the standalone pattern catches it.
        (
            "OR keys.create failed: 400 sk-or-v1-FORGED-BARE-KEY-1234567890",
            "sk-or-v1-FORGED-BARE-KEY-1234567890",
        ),
        (
            "Authorization: Bearer ya29.abcdEFGHijklMNOP1234567",
            "ya29.abcdEFGHijklMNOP1234567",
        ),
        # Bare Resend key outside a JSON envelope.
        (
            "resend api error err=re_AbCdEfGhIjKlMnOp transient",
            "re_AbCdEfGhIjKlMnOp",
        ),
        ("password=hunter2 still here", "hunter2"),
    ],
)
def test_redact_strips_known_token_shapes(
    raw: str,
    leaked_secret: str,
) -> None:
    """The literal secret must NOT survive redaction (any tag is fine)."""
    out = redact(raw)
    assert leaked_secret not in out, f"redact() leaked {leaked_secret!r}"
    assert "<redacted:" in out


def test_redact_passthrough_safe_strings() -> None:
    """Non-secret strings are returned unchanged."""
    assert redact("auth.callback gotrue_verify_failed status=401") == (
        "auth.callback gotrue_verify_failed status=401"
    )
    assert redact("") == ""
    assert redact(None) == ""
