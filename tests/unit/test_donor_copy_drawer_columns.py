"""MT-554 regression: ``_DONOR_COPY_COLUMNS`` must SELECT the drawer
payload + cost-audit columns. Without these, the live-mode bypass
landed a NULL drawer + zeroed cost ledger on every reused row.
"""

from __future__ import annotations

from core.scoring.reuse import _DONOR_COPY_COLUMNS


def test_drawer_columns_present() -> None:
    """MT-311 / MT-317 / MT-318 columns must be in the donor SELECT."""
    drawer = {"reasoning_summary", "match_evidence", "dealbreaker_reason"}
    assert drawer.issubset(set(_DONOR_COPY_COLUMNS))


def test_usage_audit_columns_present() -> None:
    """Model + token usage columns are copied with the donor row."""
    usage = {
        "model_used",
        "prompt_tokens",
        "completion_tokens",
    }
    assert usage.issubset(set(_DONOR_COPY_COLUMNS))
    assert "cost_cents_actual" not in _DONOR_COPY_COLUMNS
    assert "cost_cents_charged" not in _DONOR_COPY_COLUMNS


def test_legacy_score_columns_still_present() -> None:
    """No regression on the original numeric/textual axis set."""
    legacy = {
        "match_score",
        "penalty_score",
        "risk_score",
        "friction_score",
        "unified_score",
        "role_fit",
        "stack_match",
        "ai_depth",
        "salary_potential",
        "growth",
        "ai_model_version",
        "ai_model_reasoning",
        "tailoring_hint",
    }
    assert legacy.issubset(set(_DONOR_COPY_COLUMNS))
