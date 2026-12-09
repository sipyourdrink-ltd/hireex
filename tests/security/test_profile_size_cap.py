"""MT-187 — the CandidateProfile model enforces a 64 KB serialised cap."""

from __future__ import annotations

from pydantic import ValidationError
import pytest

from core.profile import CandidateProfile
from core.profile.schema import CandidateProfileSection


def test_normal_profile_accepted() -> None:
    """A normally-sized profile passes the size validator."""
    profile = CandidateProfile(
        candidateProfile=CandidateProfileSection(
            identity="Senior MLE based in Berlin",
            summary="3-5 sentence summary " * 30,
            total_years=8,
            target_roles=["Senior ML Engineer", "Staff Eng"],
        ),
    )
    # Round-trip works.
    assert profile.candidateProfile.identity.startswith("Senior")


def test_oversized_headline_rejected() -> None:
    """A megabyte-long summary trips the 64 KiB ceiling."""
    with pytest.raises(ValidationError) as exc_info:
        CandidateProfile(
            candidateProfile=CandidateProfileSection(
                identity="x" * 100,
                summary="X" * (5 * 1024 * 1024),  # 5 MiB
                total_years=1,
            ),
        )
    # The error message names the byte count so operators can debug.
    assert "profile too large" in str(exc_info.value)
