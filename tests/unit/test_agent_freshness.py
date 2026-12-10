"""Unit tests for :mod:`core.agents.freshness` (A-06).

Pure-function coverage: no DB involvement. ``fresh_stream`` is exercised
by the integration test because it needs a real pgvector-aware
``AsyncSession``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.agents.freshness import (
    CLOSURE_PHRASES,
    FRESH_FLOOR,
    freshness_score,
    status_on_verify,
    verify_cadence,
)
from core.agents.models import AgentJobPosting, JobPostingStatus


def _job(
    *,
    first_seen_ts: datetime,
    status: JobPostingStatus = JobPostingStatus.LIVE,
) -> AgentJobPosting:
    return AgentJobPosting(
        company_id=1,
        external_id="x",
        source_channel="greenhouse",
        role_title="Engineer",
        apply_url="https://example.com/apply",
        first_seen_ts=first_seen_ts,
        status=status,
    )


# ---------------------------------------------------------------------------
# freshness_score — exponential decay (blueprint §6.2).
# ---------------------------------------------------------------------------


def test_freshness_score_zero_age_is_one() -> None:
    """Brand-new posting → 1.0."""
    now = datetime(2026, 4, 23, tzinfo=UTC)
    job = _job(first_seen_ts=now)
    assert freshness_score(job, now=now) == pytest.approx(1.0, abs=1e-9)


def test_freshness_score_half_life_is_half() -> None:
    """At exactly the half-life, score is 0.5."""
    now = datetime(2026, 4, 23, tzinfo=UTC)
    first_seen = now - timedelta(days=30)
    job = _job(first_seen_ts=first_seen)
    assert freshness_score(job, now=now) == pytest.approx(0.5, abs=0.01)


def test_freshness_score_three_half_lives_is_eighth() -> None:
    """90 days = 3 half-lives → 1/8 = 0.125."""
    now = datetime(2026, 4, 23, tzinfo=UTC)
    first_seen = now - timedelta(days=90)
    job = _job(first_seen_ts=first_seen)
    assert freshness_score(job, now=now) == pytest.approx(0.125, abs=0.01)


def test_freshness_score_custom_half_life() -> None:
    """Half-life is overridable per call."""
    now = datetime(2026, 4, 23, tzinfo=UTC)
    first_seen = now - timedelta(days=7)
    job = _job(first_seen_ts=first_seen)
    # 7 / 7 = 1 half-life → 0.5.
    assert freshness_score(job, now=now, half_life_days=7) == pytest.approx(
        0.5,
        abs=0.01,
    )


def test_freshness_score_closed_is_zero() -> None:
    """Closed rows return 0.0 regardless of age."""
    now = datetime(2026, 4, 23, tzinfo=UTC)
    job = _job(first_seen_ts=now, status=JobPostingStatus.CLOSED)
    assert freshness_score(job, now=now) == 0.0


def test_freshness_score_404_is_zero() -> None:
    """404 rows return 0.0 regardless of age."""
    now = datetime(2026, 4, 23, tzinfo=UTC)
    job = _job(first_seen_ts=now, status=JobPostingStatus.NOT_FOUND)
    assert freshness_score(job, now=now) == 0.0


def test_freshness_score_future_first_seen_does_not_exceed_one() -> None:
    """Clock skew: ``first_seen > now`` clamps age at 0 so score stays 1."""
    now = datetime(2026, 4, 23, tzinfo=UTC)
    first_seen = now + timedelta(minutes=5)
    job = _job(first_seen_ts=first_seen)
    assert freshness_score(job, now=now) == pytest.approx(1.0, abs=1e-9)


def test_freshness_score_default_now_uses_utc() -> None:
    """Omitting ``now`` falls back to UTC — same-day posting is ~1."""
    now = datetime.now(tz=UTC)
    job = _job(first_seen_ts=now)
    # Decay from call overhead is negligible.
    assert freshness_score(job) == pytest.approx(1.0, abs=0.001)


# ---------------------------------------------------------------------------
# verify_cadence — step function on age_days.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("age_days", "expected"),
    [
        (0.0, timedelta(days=1)),
        (6.9, timedelta(days=1)),
        (7.0, timedelta(days=7)),
        (7.1, timedelta(days=7)),
        (29.0, timedelta(days=7)),
        (29.99, timedelta(days=7)),
        (30.0, timedelta(days=30)),
        (31.0, timedelta(days=30)),
        (365.0, timedelta(days=30)),
    ],
)
def test_verify_cadence_steps(age_days: float, expected: timedelta) -> None:
    """Daily < 7 d, weekly < 30 d, monthly ≥ 30 d."""
    assert verify_cadence(age_days) == expected


# ---------------------------------------------------------------------------
# status_on_verify — HTTP code + body excerpt → status enum.
# ---------------------------------------------------------------------------


def test_status_on_verify_404_without_body_returns_404() -> None:
    """HTTP 404 → ``"404"`` regardless of body."""
    assert status_on_verify(404, None) == "404"


def test_status_on_verify_non_200_returns_stale() -> None:
    """Any non-200/non-404 HTTP code → ``"stale"``."""
    assert status_on_verify(503, None) == "stale"
    assert status_on_verify(302, None) == "stale"


def test_status_on_verify_200_with_closure_phrase_returns_closed() -> None:
    """2xx body containing a closure phrase → ``"closed"``."""
    body = "Thanks for your interest. This position has been closed."
    assert status_on_verify(200, body) == "closed"


def test_status_on_verify_200_closure_is_case_insensitive() -> None:
    """Closure phrases match case-insensitively."""
    assert status_on_verify(200, "POSITION FILLED — see our other roles.") == "closed"


def test_status_on_verify_200_without_closure_returns_live() -> None:
    """2xx body without a closure phrase → ``"live"``."""
    assert status_on_verify(200, "Active role — apply now.") == "live"


def test_status_on_verify_200_empty_body_returns_live() -> None:
    """2xx with ``None`` body is still live (no negative evidence)."""
    assert status_on_verify(200, None) == "live"


def test_status_on_verify_custom_phrases_override_defaults() -> None:
    """Caller-supplied closure phrases replace the module defaults."""
    custom = ("poste pourvu",)  # French — not in the default list.
    got = status_on_verify(
        200,
        "Ce poste pourvu n'est plus ouvert",
        closure_phrases=custom,
    )
    assert got == "closed"
    # Default closure phrase no longer matches under the override.
    got = status_on_verify(
        200,
        "position has been closed",
        closure_phrases=custom,
    )
    assert got == "live"


def test_closure_phrases_default_has_blueprint_entries() -> None:
    """Five blueprint-mandated phrases survive as the module default."""
    assert "no longer accepting" in CLOSURE_PHRASES
    assert "position filled" in CLOSURE_PHRASES
    assert "this role has been closed" in CLOSURE_PHRASES
    assert "job has been filled" in CLOSURE_PHRASES
    assert "position has been closed" in CLOSURE_PHRASES


def test_fresh_floor_default_is_tenth() -> None:
    """§6.2: the fresh stream floor is 0.1 by default."""
    assert pytest.approx(0.1) == FRESH_FLOOR
