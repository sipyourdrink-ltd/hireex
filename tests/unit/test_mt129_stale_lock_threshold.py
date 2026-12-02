"""MT-129 — stale-claim sweeper preserves the 15-minute threshold.

A 5-minute window unlocked another tenant's healthy in-flight rows
because the realistic LLM wall-clock — primary x 2 tenacity x 30s wait
+ fallback x 2 x 30s + body latency — sat at 8-12 minutes. The sweep
would unlock User A's claim while User A's worker was still scoring,
producing duplicate paid LLM calls on the second user's tick.

Post-MT-556 the inline CTE moves out-of-band into
:mod:`core.maintenance.score_locks`; the threshold contract carries
forward unchanged so realistic LLM tail latency still leaves the
healthy claim alone.
"""

from __future__ import annotations

from datetime import timedelta
import inspect

from core.maintenance import score_locks


def test_stale_claim_sweeper_uses_15_minute_threshold() -> None:
    """The sweeper's stale threshold must be ``timedelta(minutes=15)``."""
    assert timedelta(minutes=15) == score_locks._STALE_THRESHOLD, (
        "MT-129: stale-claim threshold must remain 15 minutes (matches "
        "realistic LLM wall-clock under load)"
    )


def test_stale_claim_sweeper_module_carries_mt129_marker() -> None:
    """The MT-129 comment trail must remain in the sweeper module."""
    src = inspect.getsource(score_locks)
    assert "MT-129" in src, "MT-129 comment marker missing from the score_locks sweeper"
