"""MT-15 — Empirical cosine-similarity threshold study for cross-user score reuse.

τ-Selection Rule (in priority order):
    1. Reject τ where p95 |Δ unified| > P95_DELTA_MAX (6.0).
    2. Reject τ where mean |Δ unified| > MEAN_DELTA_MAX (3.0).
    3. Among survivors, pick the τ that maximises reuse rate.
    4. Tiebreak: higher Spearman ρ.

The constants P95_DELTA_MAX=6 and MEAN_DELTA_MAX=3 come from pre-ticket
§10.9 (acceptable unified-score drift in 0–100 space).

Flow:
    1. Optionally seed synthetic profiles (calls seed_synthetic_profiles.py).
    2. Replay all ``score_reuse_audit`` rows (or a capped sample).
    3. For each τ in the grid, compute reuse rate / mean |Δ| / p95 |Δ| /
       Spearman ρ.
    4. Apply the selection rule and write the markdown report.

Usage:
    uv run python scripts/study_cosine_threshold.py \\
        --tau-grid 0.80,0.85,0.90,0.92,0.95 \\
        --sample-jobs 500 \\
        --synthetic-profiles 5 \\
        --out dev/reports/cosine_threshold_study.md
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
import logging
import math
from pathlib import Path
import random
import sys

import numpy as np
from scipy.stats import spearmanr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import Settings

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Selection-rule constants (pre-ticket §10.9).
# ---------------------------------------------------------------------------
P95_DELTA_MAX: float = 6.0
MEAN_DELTA_MAX: float = 3.0

# Number of (job, viewer) pairs held out for Spearman ρ computation.
_SPEARMAN_SAMPLE: int = 100


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------


async def _load_audit_rows(
    session: AsyncSession,
    *,
    limit: int,
) -> list[dict]:
    """Fetch all (or capped) rows from ``score_reuse_audit``.

    Args:
        session: Active async session.
        limit: Maximum rows to return; 0 means no cap.

    Returns:
        List of dicts with keys: similarity, llm_score_unified,
        copied_score_unified, agreement_delta.
    """
    cap = f"LIMIT {int(limit)}" if limit > 0 else ""
    stmt = text(
        f"""
        SELECT similarity,
               llm_score_unified,
               copied_score_unified,
               agreement_delta
          FROM score_reuse_audit
         WHERE llm_score_unified IS NOT NULL
           AND copied_score_unified IS NOT NULL
           AND agreement_delta IS NOT NULL
         ORDER BY created_at DESC
         {cap}
        """,  # noqa: S608 — table/column names are static literals
    )
    result = await session.execute(stmt)
    return [dict(row) for row in result.mappings().all()]


async def _load_spearman_pairs(
    session: AsyncSession,
    *,
    n: int,
    seed: int,
) -> list[dict]:
    """Sample ``n`` unique (job_id, user_id) pairs from the audit table.

    Used for Spearman ρ: compares donor_score ranking vs. llm_score ranking
    on a held-out slice that precedes any τ filter.

    Args:
        session: Active async session.
        n: Target sample size.
        seed: Random seed for reproducibility.

    Returns:
        List of dicts with keys: job_id, llm_score_unified,
        copied_score_unified.
    """
    stmt = text(
        """
        SELECT job_id, llm_score_unified, copied_score_unified
          FROM score_reuse_audit
         WHERE llm_score_unified IS NOT NULL
           AND copied_score_unified IS NOT NULL
         ORDER BY random()
         LIMIT :n
        """,
    )
    # Postgres ``random()`` is seeded per-session — we set it here.
    await session.execute(text(f"SELECT setseed({seed / 2**31:.6f})"))
    result = await session.execute(stmt, {"n": n})
    return [dict(row) for row in result.mappings().all()]


async def _embedding_model_name(session: AsyncSession) -> str:
    """Return the embedding model string for report metadata.

    Falls back to a static label when the column is absent (pre-MT-07 DBs).

    Args:
        session: Active async session.

    Returns:
        Model name string.
    """
    try:
        res = await session.execute(
            text("SELECT DISTINCT embedding_model FROM users LIMIT 1"),
        )
        row = res.first()
        if row and row[0]:
            return str(row[0])
    except Exception:
        pass
    return "BAAI/bge-small-en-v1.5 (fastembed)"


async def _list_synthetic_emails(session: AsyncSession) -> list[str]:
    """Return emails of all ``is_synthetic=TRUE`` users.

    Args:
        session: Active async session.

    Returns:
        List of email strings.
    """
    try:
        res = await session.execute(
            text("SELECT email FROM users WHERE is_synthetic = TRUE ORDER BY email"),
        )
        return [str(r[0]) for r in res.all()]
    except Exception:
        return []


async def _list_live_emails(session: AsyncSession) -> list[str]:
    """Return emails of real (non-synthetic) users with embeddings.

    Args:
        session: Active async session.

    Returns:
        List of email strings (up to 5 for the report header).
    """
    try:
        res = await session.execute(
            text(
                "SELECT email FROM users "
                "WHERE is_synthetic = FALSE AND profile_embedding IS NOT NULL "
                "ORDER BY created_at LIMIT 5",
            ),
        )
        return [str(r[0]) for r in res.all()]
    except Exception:
        return []


# ---------------------------------------------------------------------------
# Per-τ metric computation
# ---------------------------------------------------------------------------


def _compute_tau_metrics(
    rows: list[dict],
    *,
    tau: float,
    spearman_pairs: list[dict],
) -> dict:
    """Compute metrics for one τ value by replaying audit rows in memory.

    Args:
        rows: Full audit table snapshot (already loaded from DB).
        tau: Cosine-similarity threshold to evaluate.
        spearman_pairs: Held-out pairs for Spearman ρ (no τ filter applied).

    Returns:
        Dict with keys: tau, reuse_rate, mean_delta, p95_delta, spearman_rho.
    """
    reused_deltas: list[float] = [
        float(r["agreement_delta"]) for r in rows if float(r["similarity"]) >= tau
    ]

    total = len(rows)
    reuse_count = len(reused_deltas)
    reuse_rate = reuse_count / total if total > 0 else 0.0
    mean_delta = float(np.mean(reused_deltas)) if reused_deltas else 0.0
    p95_delta = float(np.percentile(reused_deltas, 95)) if reused_deltas else 0.0

    # Spearman ρ on the held-out sample (no τ filter — measures rank agreement).
    rho = float("nan")
    if len(spearman_pairs) >= 2:
        llm_scores = [float(p["llm_score_unified"]) for p in spearman_pairs]
        donor_scores = [float(p["copied_score_unified"]) for p in spearman_pairs]
        result, _ = spearmanr(llm_scores, donor_scores)
        rho = float(result) if not math.isnan(result) else float("nan")

    return {
        "tau": tau,
        "reuse_rate": reuse_rate,
        "mean_delta": mean_delta,
        "p95_delta": p95_delta,
        "spearman_rho": rho,
        "reuse_count": reuse_count,
    }


# ---------------------------------------------------------------------------
# Recommendation selector (priority rule from §10.9 + ticket §4)
# ---------------------------------------------------------------------------


def _pick_tau(metrics_table: list[dict]) -> dict | None:
    """Apply the priority rule to select the recommended τ.

    Priority:
        1. Reject p95 |Δ| > P95_DELTA_MAX.
        2. Reject mean |Δ| > MEAN_DELTA_MAX.
        3. Maximise reuse rate.
        4. Tiebreak: higher Spearman ρ.

    Args:
        metrics_table: Per-τ metric dicts from :func:`_compute_tau_metrics`.

    Returns:
        The winning metric dict, or ``None`` if every τ is rejected.
    """
    survivors = [
        m
        for m in metrics_table
        if m["p95_delta"] <= P95_DELTA_MAX and m["mean_delta"] <= MEAN_DELTA_MAX
    ]
    if not survivors:
        return None
    return max(
        survivors,
        key=lambda m: (m["reuse_rate"], m["spearman_rho"]),
    )


# ---------------------------------------------------------------------------
# Report writer
# ---------------------------------------------------------------------------


def _format_rho(rho: float) -> str:
    """Format Spearman ρ, showing 'n/a' for NaN.

    Args:
        rho: Correlation coefficient or NaN.

    Returns:
        String representation for the markdown table.
    """
    return "n/a" if math.isnan(rho) else f"{rho:.3f}"


def _write_report(
    path: Path,
    *,
    metrics_table: list[dict],
    recommendation: dict | None,
    run_config: dict,
) -> None:
    """Render the populated markdown report and write it to ``path``.

    Args:
        path: Destination file path.
        metrics_table: Per-τ results.
        recommendation: Winning τ entry, or ``None`` if all failed.
        run_config: Metadata dict for the Run config section.
    """
    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    synth_list = ", ".join(run_config.get("synthetic_profiles", [])) or "none"
    live_list = ", ".join(run_config.get("live_profiles", [])) or "none"

    rows_md = "\n".join(
        f"| {m['tau']:.2f} "
        f"| {m['reuse_rate']:.1%} "
        f"| {m['mean_delta']:.2f} "
        f"| {m['p95_delta']:.2f} "
        f"| {_format_rho(m['spearman_rho'])} |"
        for m in metrics_table
    )

    if recommendation is None:
        rec_text = (
            "**No τ survived both thresholds** "
            f"(p95 ≤ {P95_DELTA_MAX}, mean ≤ {MEAN_DELTA_MAX}). "
            "Either the audit table lacks sufficient data or the embedding model "
            "does not differentiate profiles well enough. Collect more audit rows "
            "via shadow mode (MT-07) before re-running the study."
        )
        rec_tau = "undetermined"
    else:
        rec_tau = str(recommendation["tau"])
        rec_text = (
            f"τ = **{recommendation['tau']}**. "
            f"Reuse rate {recommendation['reuse_rate']:.1%}, "
            f"mean |Δ unified| = {recommendation['mean_delta']:.2f}, "
            f"p95 |Δ unified| = {recommendation['p95_delta']:.2f}, "
            f"Spearman ρ = {_format_rho(recommendation['spearman_rho'])}. "
            f"This τ clears both error caps (p95 ≤ {P95_DELTA_MAX}, "
            f"mean ≤ {MEAN_DELTA_MAX}) and maximises reuse rate among "
            f"surviving candidates."
        )

    content = f"""# Cosine Threshold Study — {date_str}

## Run config

- audit rows replayed: {run_config["audit_rows"]}
- synthetic profiles: {synth_list}
- live profiles: {live_list}
- sample jobs per profile: {run_config["sample_jobs"]}
- random seed: {run_config["seed"]}
- embedding model: {run_config["embedding_model"]}
- tau grid: {", ".join(str(m["tau"]) for m in metrics_table)}

## Per-τ table

| τ    | reuse rate | mean |Δ unified| | p95 |Δ unified| | Spearman ρ |
|------|-----------:|-------------------:|------------------:|-----------:|
{rows_md}

## Recommendation

{rec_text}

## Risks observed

- **Synthetic-profile pollution**: `users.is_synthetic` flag guards analytics
  and retention sweeps. Ensure CI smoke-check (`SELECT COUNT(*) WHERE is_synthetic`)
  passes before promotions.
- **Too-permissive τ**: MT-07 shadow mode continues logging LLM vs. donor deltas
  after any env-var change; regressions are visible within 24 h of production traffic.
- **Embedding-model drift**: Study re-embeds synthetic profiles on each run for
  drift-safety. If the fastembed model is updated, re-run this study before
  adjusting the env default.
- **Sparse audit table**: Spearman ρ is marked `n/a` when fewer than 2 held-out
  pairs exist; collect more shadow-mode rows before promoting a new threshold.

## Recommended env update

```
HIREEX_SCORING__USER_SIM_THRESHOLD={rec_tau}
```

## Re-run cadence

Quarterly via MT-13 scheduler stub (`emit_cosine_study_report`):
cron `0 6 1 */3 *` (06:00 UTC, day 1, every 3 months).
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    log.info("report written to %s", path)


# ---------------------------------------------------------------------------
# Main async entry point
# ---------------------------------------------------------------------------


async def run_study(
    *,
    tau_grid: list[float],
    sample_jobs: int,
    synthetic_profiles: int,
    seed: int,
    audit_limit: int,
    out: Path,
) -> dict | None:
    """Run the full threshold study and write the report.

    Args:
        tau_grid: Sorted list of τ values to evaluate.
        sample_jobs: Ignored in replay mode (audit rows already exist);
            kept for CLI parity and report metadata.
        synthetic_profiles: Number of synthetic profiles expected (metadata only).
        seed: Random seed for Spearman sample reproducibility.
        audit_limit: Cap on audit rows (0 = no cap).
        out: Report output path.

    Returns:
        The winning metric dict (may be ``None`` if all τ values rejected).
    """
    random.seed(seed)
    np.random.seed(seed)

    settings = Settings()
    engine = create_async_engine(settings.database.url, echo=False)
    async_session: sessionmaker = sessionmaker(  # type: ignore[call-overload]
        engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )

    async with async_session() as session:
        rows = await _load_audit_rows(session, limit=audit_limit)
        if not rows:
            log.warning(
                "score_reuse_audit is empty — run MT-07 shadow mode to populate it "
                "before re-running the study.",
            )

        spearman_pairs = await _load_spearman_pairs(
            session,
            n=_SPEARMAN_SAMPLE,
            seed=seed,
        )
        model_name = await _embedding_model_name(session)
        synthetic_emails = await _list_synthetic_emails(session)
        live_emails = await _list_live_emails(session)

    await engine.dispose()

    metrics_table: list[dict] = []
    for tau in sorted(tau_grid):
        m = _compute_tau_metrics(rows, tau=tau, spearman_pairs=spearman_pairs)
        metrics_table.append(m)
        log.info(
            "τ=%.2f  reuse=%.1f%%  mean|Δ|=%.2f  p95|Δ|=%.2f  ρ=%s",
            tau,
            m["reuse_rate"] * 100,
            m["mean_delta"],
            m["p95_delta"],
            _format_rho(m["spearman_rho"]),
        )

    recommendation = _pick_tau(metrics_table)
    if recommendation:
        log.info("recommended τ = %.2f", recommendation["tau"])
    else:
        log.warning("no τ survived the quality thresholds")

    _write_report(
        out,
        metrics_table=metrics_table,
        recommendation=recommendation,
        run_config={
            "audit_rows": len(rows),
            "synthetic_profiles": synthetic_emails,
            "live_profiles": live_emails,
            "sample_jobs": sample_jobs,
            "seed": seed,
            "embedding_model": model_name,
        },
    )
    return recommendation


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_tau_grid(raw: str) -> list[float]:
    """Parse a comma-separated τ grid string.

    Args:
        raw: Comma-separated floats, e.g. ``"0.80,0.85,0.90"``.

    Returns:
        Sorted list of floats in ``[0, 1]``.

    Raises:
        argparse.ArgumentTypeError: On parse failure or out-of-range values.
    """
    try:
        values = [float(v.strip()) for v in raw.split(",") if v.strip()]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Invalid tau-grid: {exc}") from exc
    bad = [v for v in values if not (0.0 <= v <= 1.0)]
    if bad:
        raise argparse.ArgumentTypeError(f"Tau values out of [0,1]: {bad}")
    return sorted(values)


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="MT-15 cosine-threshold empirical study.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--tau-grid",
        default="0.80,0.85,0.90,0.92,0.95",
        type=str,
        help="Comma-separated τ values to evaluate.",
    )
    parser.add_argument(
        "--sample-jobs",
        type=int,
        default=500,
        metavar="N",
        help="Jobs scored per profile (metadata only in replay mode).",
    )
    parser.add_argument(
        "--synthetic-profiles",
        type=int,
        default=5,
        metavar="N",
        help="Seed N synthetic profiles before replay (0 to skip).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="NumPy/random seed for reproducibility.",
    )
    parser.add_argument(
        "--audit-limit",
        type=int,
        default=0,
        metavar="N",
        help="Cap audit rows at N (0 = use all).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("dev/reports/cosine_threshold_study.md"),
        help="Report output path.",
    )
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s %(message)s",
    )

    tau_grid = _parse_tau_grid(args.tau_grid)
    log.info("tau grid: %s", tau_grid)

    if args.synthetic_profiles > 0:
        from scripts.seed_synthetic_profiles import seed as seed_fn

        seeded = asyncio.run(seed_fn(dry_run=False))
        log.info("seeded %d synthetic profiles", seeded)

    recommendation = asyncio.run(
        run_study(
            tau_grid=tau_grid,
            sample_jobs=args.sample_jobs,
            synthetic_profiles=args.synthetic_profiles,
            seed=args.seed,
            audit_limit=args.audit_limit,
            out=args.out,
        ),
    )

    if recommendation:
        pass
    else:
        pass


if __name__ == "__main__":
    main()
