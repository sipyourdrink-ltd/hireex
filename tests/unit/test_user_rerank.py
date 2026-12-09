"""Batch W (MT-930 / MT-931 / MT-932 / MT-963) — deterministic re-rank tests.

Exercises :mod:`core.scoring.per_user` purely with synthetic dicts so the
tests run without a DB. Each ticket gets one focused suite plus one
integration test that combines the four knobs end-to-end via
:func:`apply_user_rerank`.
"""

from __future__ import annotations

from itertools import pairwise

import pytest

from core.scoring.per_user import (
    GEO_BUCKETS,
    ROLE_CATALOGUE,
    apply_user_rerank,
    matches_geo_buckets,
    passes_min_floor,
    recency_decay,
    role_pref_delta,
)


# ---------------------------------------------------------------------------
# MT-930 — min_unified_score floor
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("score", "floor", "expected"),
    [
        (None, 50, True),  # NULL score = unscored, keep visible
        (50.0, None, True),  # No floor set, every score passes
        (50.0, 50, True),  # Edge case: equal-to-floor passes
        (49.9, 50, False),  # Below floor drops
        (75.0, 50, True),  # Above floor passes
        (75.0, 100, False),  # Floor at 100 only matches perfect
        (None, None, True),  # Both NULL
    ],
)
def test_min_unified_score_floor_predicate(
    score: float | None, floor: int | None, expected: bool,
) -> None:
    """``passes_min_floor`` honours the ``>=`` semantics with NULL fallthrough."""
    assert passes_min_floor(score, floor) is expected


# ---------------------------------------------------------------------------
# MT-931 — recency decay
# ---------------------------------------------------------------------------


def test_recency_decay_fresh_is_one() -> None:
    """A 0-day-old job carries the full multiplier."""
    assert recency_decay(0.0) == pytest.approx(1.0)


def test_recency_decay_at_half_life_is_half() -> None:
    """Default half-life = 7 days → multiplier = 0.5 at age 7."""
    assert recency_decay(7.0) == pytest.approx(0.5)


def test_recency_decay_floors_at_stale_threshold() -> None:
    """Past 14 days the floor clamps to 0.5 (default ``stale_floor``)."""
    assert recency_decay(14.0) == pytest.approx(0.5)
    assert recency_decay(30.0) == pytest.approx(0.5)
    assert recency_decay(365.0) == pytest.approx(0.5)


def test_recency_decay_monotonically_non_increasing() -> None:
    """Every extra day must never raise the multiplier."""
    ages = [0.0, 1.0, 2.0, 3.5, 5.0, 7.0, 9.0, 12.0, 13.9]
    values = [recency_decay(a) for a in ages]
    for prev, curr in pairwise(values):
        assert curr <= prev + 1e-9


def test_recency_decay_unknown_age_is_one() -> None:
    """``None`` age (legacy rows) returns 1.0 — fail-open."""
    assert recency_decay(None) == 1.0


def test_stale_jobs_rank_below_fresh_when_decay_applied() -> None:
    """
    MT-931 acceptance: a stale 90-pt job ranks below a fresh 75-pt job
    once the decay multiplier is applied.
    """
    stale_decayed = 90.0 * recency_decay(20.0)  # 14d+ -> 0.5
    fresh_decayed = 75.0 * recency_decay(0.0)
    assert fresh_decayed > stale_decayed


# ---------------------------------------------------------------------------
# MT-932 — geo bucket multi-select
# ---------------------------------------------------------------------------


def test_matches_geo_buckets_no_prefs_keeps_all() -> None:
    """Missing / None prefs are a pass-through (no filter)."""
    assert (
        matches_geo_buckets(
            is_remote=True,
            job_country="DE",
            user_country="IL",
            job_location="Berlin",
            geo_preferences=None,
        )
        is True
    )


def test_matches_geo_buckets_empty_buckets_drops_everything() -> None:
    """Empty selection is a hard drop — UI shows the empty-state nudge."""
    assert (
        matches_geo_buckets(
            is_remote=True,
            job_country="DE",
            user_country="IL",
            job_location="Berlin",
            geo_preferences={"buckets": []},
        )
        is False
    )


def test_matches_geo_buckets_remote_abroad() -> None:
    """remote_abroad keeps remote jobs in foreign countries."""
    assert (
        matches_geo_buckets(
            is_remote=True,
            job_country="US",
            user_country="IL",
            job_location="Anywhere",
            geo_preferences={"buckets": ["remote_abroad"]},
        )
        is True
    )
    # Same country must NOT match remote_abroad alone.
    assert (
        matches_geo_buckets(
            is_remote=True,
            job_country="IL",
            user_country="IL",
            job_location="Tel Aviv",
            geo_preferences={"buckets": ["remote_abroad"]},
        )
        is False
    )


def test_matches_geo_buckets_remote_local() -> None:
    """remote_local matches only remote jobs in the user's country."""
    assert (
        matches_geo_buckets(
            is_remote=True,
            job_country="IL",
            user_country="IL",
            job_location="Tel Aviv",
            geo_preferences={"buckets": ["remote_local"]},
        )
        is True
    )


def test_matches_geo_buckets_hybrid_local_requires_keyword() -> None:
    """hybrid_local needs both same-country AND 'hybrid' in the location."""
    base = {
        "is_remote": False,
        "job_country": "IL",
        "user_country": "IL",
        "geo_preferences": {"buckets": ["hybrid_local"]},
    }
    assert matches_geo_buckets(job_location="Tel Aviv (hybrid)", **base) is True
    assert matches_geo_buckets(job_location="Tel Aviv office", **base) is False


def test_matches_geo_buckets_onsite_local_excludes_hybrid() -> None:
    """onsite_local is strict on-site — hybrid must be absent."""
    base = {
        "is_remote": False,
        "job_country": "IL",
        "user_country": "IL",
        "geo_preferences": {"buckets": ["onsite_local"]},
    }
    assert matches_geo_buckets(job_location="Tel Aviv office", **base) is True
    assert matches_geo_buckets(job_location="Hybrid in TLV", **base) is False


def test_matches_geo_buckets_unknown_buckets_dropped() -> None:
    """Buckets outside the closed enum are silently filtered out."""
    assert (
        matches_geo_buckets(
            is_remote=True,
            job_country="DE",
            user_country="IL",
            job_location="",
            # The literal string is invalid — should drop and treat as empty.
            geo_preferences={"buckets": ["bogus_bucket"]},
        )
        is False
    )


def test_geo_buckets_constant_is_a_closed_set() -> None:
    """Smoke test the catalogue contract."""
    assert "remote_abroad" in GEO_BUCKETS
    assert "remote_local" in GEO_BUCKETS
    assert "hybrid_local" in GEO_BUCKETS
    assert "onsite_local" in GEO_BUCKETS
    assert len(GEO_BUCKETS) == 4


# ---------------------------------------------------------------------------
# MT-963 — role-archetype boost / penalty
# ---------------------------------------------------------------------------


def test_role_pref_delta_no_prefs() -> None:
    """No prefs → 0 delta."""
    assert role_pref_delta("Senior FDE", None) == 0.0
    assert role_pref_delta("Senior FDE", {}) == 0.0


def test_role_pref_delta_prefer_boost() -> None:
    """Matching ``prefer`` slug yields +15 pt."""
    delta = role_pref_delta(
        "Forward Deployed Engineer at Acme",
        {"prefer": ["fde"], "avoid": []},
    )
    assert delta == 15.0


def test_role_pref_delta_avoid_penalty() -> None:
    """Matching ``avoid`` slug yields -10 pt."""
    delta = role_pref_delta(
        "iOS Mobile Engineer",
        {"prefer": [], "avoid": ["mobile"]},
    )
    assert delta == -10.0


def test_role_pref_delta_no_match_neutral() -> None:
    """Title outside the catalogue returns 0."""
    delta = role_pref_delta(
        "Vice President of Snake Wrangling",
        {"prefer": ["fde"], "avoid": ["mobile"]},
    )
    assert delta == 0.0


def test_role_pref_delta_malformed_blob_is_safe() -> None:
    """Bad-shape blob (not list values) collapses to 0; never raises."""
    bad = {"prefer": "fde", "avoid": None}  # type: ignore[dict-item]
    assert role_pref_delta("Senior FDE", bad) == 0.0


def test_role_catalogue_slug_set_is_consistent() -> None:
    """Each catalogue entry has a slug + label + alias tuple."""
    for entry in ROLE_CATALOGUE:
        assert "slug" in entry
        assert "label" in entry
        assert "aliases" in entry
        assert isinstance(entry["aliases"], tuple)


# ---------------------------------------------------------------------------
# Integration — apply_user_rerank
# ---------------------------------------------------------------------------


def _row(
    *,
    job_id: int,
    unified: float | None,
    title: str = "Generic Engineer",
    age: float | None = 0.0,
    location: str = "Remote",
    is_remote: bool = True,
    country: str | None = None,
) -> dict:
    """Synthetic row factory matching the SELECT projection."""
    return {
        "id": job_id,
        "unified_score": unified,
        "role_title": title,
        "posting_age_days_at_score": age,
        "role_location": location,
        "is_remote": is_remote,
        "country": country,
    }


def test_apply_user_rerank_floor_drops_low_scores() -> None:
    """MT-930: rows under the floor are removed pre-sort."""
    rows = [
        _row(job_id=1, unified=70.0),
        _row(job_id=2, unified=40.0),
        _row(job_id=3, unified=None),  # unscored — keep
    ]
    out = apply_user_rerank(
        rows,
        min_unified_score=50,
        role_preferences=None,
        geo_preferences=None,
        user_country=None,
    )
    out_ids = {r["id"] for r in out}
    assert out_ids == {1, 3}


def test_apply_user_rerank_ranks_fresh_above_stale() -> None:
    """MT-931: a fresh 75 ranks above a stale 90 once decay applies."""
    rows = [
        _row(job_id=1, unified=90.0, age=20.0),
        _row(job_id=2, unified=75.0, age=0.0),
    ]
    out = apply_user_rerank(
        rows,
        min_unified_score=None,
        role_preferences=None,
        geo_preferences=None,
        user_country=None,
    )
    assert out[0]["id"] == 2
    assert out[1]["id"] == 1


def test_apply_user_rerank_geo_filter_drops_wrong_bucket() -> None:
    """MT-932: only the selected bucket survives."""
    rows = [
        _row(job_id=1, unified=80.0, country="DE", is_remote=True),
        _row(job_id=2, unified=80.0, country="IL", is_remote=True),
    ]
    out = apply_user_rerank(
        rows,
        min_unified_score=None,
        role_preferences=None,
        geo_preferences={"buckets": ["remote_local"]},
        user_country="IL",
    )
    assert {r["id"] for r in out} == {2}


def test_apply_user_rerank_role_boost_lifts_preferred_archetype() -> None:
    """MT-963: a preferred role can leapfrog a slightly-higher generic role."""
    rows = [
        _row(
            job_id=1,
            unified=72.0,
            title="Forward Deployed Engineer",
            age=0.0,
        ),
        _row(job_id=2, unified=80.0, title="Backend Engineer", age=0.0),
    ]
    out = apply_user_rerank(
        rows,
        min_unified_score=None,
        role_preferences={"prefer": ["fde"], "avoid": []},
        geo_preferences=None,
        user_country=None,
    )
    # FDE: 72 + 15 = 87  vs  Backend: 80 + 0 = 80
    assert out[0]["id"] == 1


def test_apply_user_rerank_does_not_mutate_input() -> None:
    """The helper must be pure — input list survives unchanged."""
    rows = [_row(job_id=1, unified=80.0)]
    snapshot = [dict(r) for r in rows]
    apply_user_rerank(
        rows,
        min_unified_score=None,
        role_preferences=None,
        geo_preferences=None,
        user_country=None,
    )
    assert rows == snapshot


def test_apply_user_rerank_combines_all_four_knobs() -> None:
    """End-to-end: floor + geo + recency decay + role boost together."""
    rows = [
        # Below the floor — drops out.
        _row(job_id=1, unified=40.0, country="IL", is_remote=True),
        # Wrong bucket (US, want remote_local IL) — drops out.
        _row(job_id=2, unified=85.0, country="US", is_remote=True),
        # Stale; recency decay haircuts the unified score.
        _row(
            job_id=3,
            unified=88.0,
            age=20.0,
            country="IL",
            is_remote=True,
            title="Backend Engineer",
        ),
        # Fresh + preferred role + IL remote → top.
        _row(
            job_id=4,
            unified=70.0,
            age=0.0,
            country="IL",
            is_remote=True,
            title="Forward Deployed Engineer",
        ),
    ]
    out = apply_user_rerank(
        rows,
        min_unified_score=50,
        role_preferences={"prefer": ["fde"], "avoid": []},
        geo_preferences={"buckets": ["remote_local"], "country": "IL"},
        user_country="IL",
    )
    out_ids = [r["id"] for r in out]
    # Job 1 dropped by floor; job 2 dropped by geo; jobs 3 & 4 survive.
    assert set(out_ids) == {3, 4}
    # Job 4 (fresh + boosted FDE) ranks above job 3 (stale + neutral).
    assert out_ids[0] == 4
