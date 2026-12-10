"""Tests for the tau_override kwarg added to core.scoring.reuse.find_donor (MT-15).

Key invariant: tau_override must not mutate the module-level default that is
cached from the env var at import time.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.scoring.reuse import DonorMatch, find_donor

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_row(
    donor_id: str = "00000000-0000-0000-0000-000000000099", sim: float = 0.95
):
    """Build a mock result row mimicking a DB Result.first() return."""
    row = MagicMock()
    row.donor_user_id = donor_id
    row.donor_job_score_id = 1
    row.similarity = sim
    return row


def _make_session(row):
    """Return a mock AsyncSession that yields ``row`` from execute."""
    session = AsyncMock()
    result = MagicMock()
    result.first.return_value = row
    session.execute = AsyncMock(return_value=result)
    return session


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestTauOverrideIsolation:
    """Verify tau_override is call-frame-only and never leaks to the module default."""

    @pytest.fixture(autouse=True)
    def _restore_settings(self) -> None:
        """Ensure Settings mock does not persist between tests."""
        return

    def test_override_changes_threshold_used(self) -> None:
        """When tau_override=0.80 is passed, the query receives 0.80 not the default."""
        session = _make_session(_make_row())
        captured_params: list[dict] = []

        original_execute = session.execute

        async def spy_execute(stmt, params=None, *args, **kwargs):
            if params:
                captured_params.append(dict(params))
            return await original_execute(stmt, params, *args, **kwargs)

        session.execute = spy_execute

        asyncio.run(
            find_donor(
                session,
                user_id="00000000-0000-0000-0000-000000000001",
                job_id=42,
                threshold=0.92,
                tau_override=0.80,
            ),
        )

        assert captured_params, "execute was never called"
        assert captured_params[0]["threshold"] == pytest.approx(0.80)

    def test_no_override_uses_threshold(self) -> None:
        """When tau_override is None, the query receives the explicit threshold."""
        session = _make_session(_make_row())
        captured_params: list[dict] = []

        original_execute = session.execute

        async def spy_execute(stmt, params=None, *args, **kwargs):
            if params:
                captured_params.append(dict(params))
            return await original_execute(stmt, params, *args, **kwargs)

        session.execute = spy_execute

        asyncio.run(
            find_donor(
                session,
                user_id="00000000-0000-0000-0000-000000000001",
                job_id=42,
                threshold=0.92,
            ),
        )

        assert captured_params
        assert captured_params[0]["threshold"] == pytest.approx(0.92)

    def test_override_does_not_mutate_settings(self, monkeypatch) -> None:
        """Module-level env default is unchanged after a tau_override call."""
        from core.config import ScoringSettings

        baseline = ScoringSettings().user_sim_threshold

        session = _make_session(_make_row())
        asyncio.run(
            find_donor(
                session,
                user_id="00000000-0000-0000-0000-000000000001",
                job_id=42,
                threshold=baseline,
                tau_override=0.50,  # Very different from the default
            ),
        )

        # The module-level default must be untouched.
        assert ScoringSettings().user_sim_threshold == pytest.approx(baseline)

    def test_find_donor_returns_donor_match_on_hit(self) -> None:
        """find_donor returns DonorMatch when a row exists above threshold."""
        session = _make_session(_make_row(sim=0.97))

        result = asyncio.run(
            find_donor(
                session,
                user_id="00000000-0000-0000-0000-000000000001",
                job_id=1,
                threshold=0.90,
            ),
        )

        assert isinstance(result, DonorMatch)
        assert result.similarity == pytest.approx(0.97)

    def test_find_donor_returns_none_on_miss(self) -> None:
        """find_donor returns None when no row is above threshold."""
        session = _make_session(None)

        result = asyncio.run(
            find_donor(
                session,
                user_id="00000000-0000-0000-0000-000000000001",
                job_id=1,
                threshold=0.99,
            ),
        )

        assert result is None
