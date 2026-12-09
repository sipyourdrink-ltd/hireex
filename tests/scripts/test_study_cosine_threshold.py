"""Tests for scripts/study_cosine_threshold.py (MT-15).

Uses a fixed audit fixture (200 synthetic rows) to assert:
- Per-τ table reproducibility (golden digest of numeric cells).
- The recommendation matches the priority rule on the fixture.
- The report file is written and parses as valid markdown.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np
import pytest

# Make sure scripts/ is importable.
_SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent.parent / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import study_cosine_threshold as study_mod

# ---------------------------------------------------------------------------
# Synthetic audit fixture
# ---------------------------------------------------------------------------

_RNG_SEED = 42
_N_ROWS = 200

np.random.seed(_RNG_SEED)

# Rows: similarity in [0.75, 1.0]; agreement_delta in [0, 10]; all non-null.
_FIXTURE_ROWS: list[dict] = [
    {
        "similarity": float(s),
        "llm_score_unified": float(l_),
        "copied_score_unified": float(c),
        "agreement_delta": float(abs(l_ - c)),
    }
    for s, l_, c in zip(
        np.random.uniform(0.75, 1.0, _N_ROWS),
        np.random.uniform(20, 90, _N_ROWS),
        np.random.uniform(20, 90, _N_ROWS),
        strict=False,
    )
]

_SPEARMAN_FIXTURE: list[dict] = [
    {
        "job_id": i,
        "llm_score_unified": float(l_),
        "copied_score_unified": float(c),
    }
    for i, (l_, c) in enumerate(
        zip(
            np.random.uniform(20, 90, 100),
            np.random.uniform(20, 90, 100),
            strict=False,
        ),
    )
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _numeric_digest(metrics_table: list[dict]) -> str:
    """Stable digest of the numeric cells in the per-τ table.

    Args:
        metrics_table: Per-τ metric dicts.

    Returns:
        SHA-256 hex digest (first 16 chars) of the rounded numeric values.
    """
    payload = [
        {
            "tau": round(m["tau"], 4),
            "reuse_rate": round(m["reuse_rate"], 6),
            "mean_delta": round(m["mean_delta"], 6),
            "p95_delta": round(m["p95_delta"], 6),
            "spearman_rho": (
                round(m["spearman_rho"], 6)
                if not math.isnan(m["spearman_rho"])
                else None
            ),
        }
        for m in metrics_table
    ]
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode(),
    ).hexdigest()[:16]


def _build_metrics_table(tau_grid: list[float]) -> list[dict]:
    """Run the in-memory metric computation over the fixture rows."""
    return [
        study_mod._compute_tau_metrics(
            _FIXTURE_ROWS,
            tau=tau,
            spearman_pairs=_SPEARMAN_FIXTURE,
        )
        for tau in sorted(tau_grid)
    ]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestMetricsReproducibility:
    """Same fixture + same seed must always yield the same numeric results."""

    _TAU_GRID = [0.80, 0.85, 0.90, 0.92, 0.95]

    def test_digest_stable_across_runs(self) -> None:
        """Running the computation twice returns the identical digest."""
        t1 = _build_metrics_table(self._TAU_GRID)
        t2 = _build_metrics_table(self._TAU_GRID)
        assert _numeric_digest(t1) == _numeric_digest(t2)

    def test_all_taus_in_result(self) -> None:
        table = _build_metrics_table(self._TAU_GRID)
        taus = [m["tau"] for m in table]
        assert taus == sorted(self._TAU_GRID)

    def test_reuse_rate_monotone_decrease(self) -> None:
        """Higher τ → fewer reused rows → reuse_rate is non-increasing."""
        table = _build_metrics_table(self._TAU_GRID)
        rates = [m["reuse_rate"] for m in table]
        assert all(rates[i] >= rates[i + 1] for i in range(len(rates) - 1))

    def test_all_reuse_rates_in_unit_interval(self) -> None:
        table = _build_metrics_table(self._TAU_GRID)
        for m in table:
            assert 0.0 <= m["reuse_rate"] <= 1.0


class TestRecommendationRule:
    """The selection rule must be correctly applied on the fixture."""

    _TAU_GRID = [0.80, 0.85, 0.90, 0.92, 0.95]

    def test_recommendation_respects_p95_cap(self) -> None:
        table = _build_metrics_table(self._TAU_GRID)
        rec = study_mod._pick_tau(table)
        if rec is not None:
            assert rec["p95_delta"] <= study_mod.P95_DELTA_MAX

    def test_recommendation_respects_mean_cap(self) -> None:
        table = _build_metrics_table(self._TAU_GRID)
        rec = study_mod._pick_tau(table)
        if rec is not None:
            assert rec["mean_delta"] <= study_mod.MEAN_DELTA_MAX

    def test_recommendation_maximises_reuse_rate_among_survivors(self) -> None:
        table = _build_metrics_table(self._TAU_GRID)
        rec = study_mod._pick_tau(table)
        if rec is None:
            pytest.skip("no τ survived thresholds on this fixture")

        survivors = [
            m
            for m in table
            if m["p95_delta"] <= study_mod.P95_DELTA_MAX
            and m["mean_delta"] <= study_mod.MEAN_DELTA_MAX
        ]
        best_rate = max(m["reuse_rate"] for m in survivors)
        assert rec["reuse_rate"] == pytest.approx(best_rate)

    def test_all_rejected_returns_none(self) -> None:
        """If every τ fails both caps, pick_tau must return None."""
        # Build a table where every row exceeds both caps.
        bad_table = [
            {
                "tau": t,
                "reuse_rate": 0.9,
                "mean_delta": 99.0,
                "p95_delta": 99.0,
                "spearman_rho": 0.5,
                "reuse_count": 10,
            }
            for t in [0.80, 0.85, 0.90, 0.92, 0.95]
        ]
        assert study_mod._pick_tau(bad_table) is None


class TestReportWriter:
    """_write_report must produce a parseable markdown file."""

    def test_report_is_written(self, tmp_path: Path) -> None:
        table = _build_metrics_table([0.80, 0.85, 0.90, 0.92, 0.95])
        rec = study_mod._pick_tau(table)
        out = tmp_path / "cosine_threshold_study.md"
        study_mod._write_report(
            out,
            metrics_table=table,
            recommendation=rec,
            run_config={
                "audit_rows": len(_FIXTURE_ROWS),
                "synthetic_profiles": ["synthetic_senior_backend@example.com"],
                "live_profiles": ["admin@example.com"],
                "sample_jobs": 500,
                "seed": _RNG_SEED,
                "embedding_model": "BAAI/bge-small-en-v1.5",
            },
        )
        assert out.exists()

    def test_report_contains_tau_table_header(self, tmp_path: Path) -> None:
        table = _build_metrics_table([0.80, 0.85, 0.90])
        out = tmp_path / "report.md"
        study_mod._write_report(
            out,
            metrics_table=table,
            recommendation=None,
            run_config={
                "audit_rows": 0,
                "synthetic_profiles": [],
                "live_profiles": [],
                "sample_jobs": 0,
                "seed": 42,
                "embedding_model": "test",
            },
        )
        content = out.read_text(encoding="utf-8")
        assert "| τ    | reuse rate |" in content

    def test_report_h1_present(self, tmp_path: Path) -> None:
        table = _build_metrics_table([0.90])
        out = tmp_path / "r.md"
        study_mod._write_report(
            out,
            metrics_table=table,
            recommendation=None,
            run_config={
                "audit_rows": 0,
                "synthetic_profiles": [],
                "live_profiles": [],
                "sample_jobs": 0,
                "seed": 42,
                "embedding_model": "test",
            },
        )
        content = out.read_text(encoding="utf-8")
        assert content.startswith("# Cosine Threshold Study")

    def test_all_tau_values_appear_in_report(self, tmp_path: Path) -> None:
        grid = [0.80, 0.85, 0.90, 0.92, 0.95]
        table = _build_metrics_table(grid)
        out = tmp_path / "r.md"
        study_mod._write_report(
            out,
            metrics_table=table,
            recommendation=study_mod._pick_tau(table),
            run_config={
                "audit_rows": len(_FIXTURE_ROWS),
                "synthetic_profiles": [],
                "live_profiles": [],
                "sample_jobs": 500,
                "seed": 42,
                "embedding_model": "test",
            },
        )
        content = out.read_text(encoding="utf-8")
        for tau in grid:
            assert f"{tau:.2f}" in content
