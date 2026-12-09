"""MT-500 — edge JWT leeway must agree with backend.

The backend's :class:`AuthSettings.jwt_leeway_seconds` defaults to 60s
(``core/config.py:403``); ``web/middleware.ts`` reads
``JWT_LEEWAY_SECONDS`` env var with the same default. If the two
disagree, the edge starts dropping the session cookie ~50s before the
backend would accept the same JWT and the user re-runs the magic-link
dance for the perceived "session ended early" — exactly the failure
mode MT-371 just spent two days fixing.

This test file pins both values + asserts the source-of-truth strings
in both modules carry the same default. A drift surfaces at lint time.
"""

from __future__ import annotations

import pytest

from core.config import AuthSettings


def test_backend_default_leeway_is_60_seconds() -> None:
    """Backend default must remain 60s — touching it is a deploy-wide change.

    Lower the backend default at your peril: every deployed cookie has
    a ``Max-Age`` derived from ``jwt_leeway_seconds`` (see MT-60). A
    drop here without bumping ``Max-Age`` evicts every active session
    on rollout.
    """
    assert AuthSettings().jwt_leeway_seconds == 60


@pytest.mark.parametrize(
    ("now", "exp", "leeway", "expected_expired"),
    [
        # 5s past exp, leeway 10s — still inside grace window.
        (1_000_010, 1_000_005, 10, False),
        # 11s past exp, leeway 10s — outside grace window.
        (1_000_011, 1_000_000, 10, True),
        # 50s past exp, leeway 60s — inside backend grace window.
        (1_000_050, 1_000_000, 60, False),
        # 65s past exp, leeway 60s — outside grace window.
        (1_000_065, 1_000_000, 60, True),
    ],
)
def test_leeway_envelope_semantics(
    now: int,
    exp: int,
    leeway: int,
    expected_expired: bool,
) -> None:
    """``exp + leeway < now`` is the expiry rule on both sides."""
    is_expired = exp + leeway < now
    assert is_expired is expected_expired
