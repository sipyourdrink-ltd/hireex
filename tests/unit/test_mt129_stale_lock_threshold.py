"""MT-129 / MT-912 — stale-claim sweeper threshold.

A 5-minute window unlocked another tenant's healthy in-flight rows
because the realistic LLM wall-clock — primary x 2 tenacity x 30s wait
+ fallback x 2 x 30s + body latency — sat at 8-12 minutes. The sweep
would unlock User A's claim while User A's worker was still scoring,
producing duplicate paid LLM calls on the second user's tick.

Post-MT-556 the inline CTE moves out-of-band into
:mod:`core.maintenance.score_locks`; the threshold contract carries
forward unchanged so realistic LLM tail latency still leaves the
healthy claim alone.

MT-912 lowered the default to 5 minutes: with retries the realistic
ceiling of one scoring call is ~4-5 minutes, and the 15-minute window
left zombie claims stuck for up to 20 minutes after a worker was
killed. ``HIREEX_SCORE_LOCK_STALE_MINUTES`` raises it for incidents.
"""

from __future__ import annotations

from datetime import timedelta
import inspect

import pytest

from core.maintenance import score_locks


def test_stale_claim_sweeper_uses_5_minute_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without an override the stale threshold is ``timedelta(minutes=5)``."""
    monkeypatch.delenv("HIREEX_SCORE_LOCK_STALE_MINUTES", raising=False)
    assert score_locks._stale_threshold() == timedelta(minutes=5), (
        "MT-912: default stale-claim threshold is 5 minutes (one scoring "
        "call with retries tops out at ~4-5 minutes)"
    )


def test_stale_claim_sweeper_module_carries_mt129_marker() -> None:
    """The MT-129 comment trail must remain in the sweeper module."""
    src = inspect.getsource(score_locks)
    assert "MT-129" in src, "MT-129 comment marker missing from the score_locks sweeper"
