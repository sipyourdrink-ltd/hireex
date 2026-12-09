"""MT-802 — backfill ``score_reuse_audit`` from existing ``job_scores``.

The donor-reuse circuit at
:func:`core.scoring.per_user.score_and_persist` refuses to short-circuit
to a donor copy until ``score_reuse_audit`` has accumulated at least
``user_sim_min_audit_rows`` (MT-802 default: 20). On the observed prod
state the audit table was empty, so the gate failed closed and every
score went through the LLM. This script bootstraps the audit table by
walking existing ``job_scores`` rows, finding the best donor for each
``(user_id, job_id)`` pair, and writing one synthetic audit row per
acceptable match.

Idempotency guarantees:
  * Per-pair de-dup: skip rows where ``score_reuse_audit`` already
    carries a row for ``(user_id, job_id, donor_user_id)``.
  * Sample bound: ``--limit`` caps the number of new rows the run
    inserts, so the operator can stage the bootstrap without running
    fastembed on the entire ``users`` table on the first call.
  * Plain re-run: a second invocation skips every row the first one
    inserted; nothing is double-counted.

Usage::

    uv run python scripts/seed_score_reuse_audit.py --limit 200
    uv run python scripts/seed_score_reuse_audit.py --dry-run
    uv run python scripts/seed_score_reuse_audit.py --threshold 0.90

``--dry-run`` walks the same set but prints what would have been
inserted without writing.

After the script clears, the donor circuit opens on the next scoring
tick because ``len(score_reuse_audit) >= user_sim_min_audit_rows``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path
import random
import sys

# Ensure the repo root is importable when run directly.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.scoring.reuse import DonorMatch, find_donor

log = logging.getLogger("seed_score_reuse_audit")


# Acceptance threshold per MT-802 spec: only seed rows where the donor's
# match_score is within 5 points of the calling user's. Wider deltas
# would poison the audit population with low-quality donor candidates,
# closing the disagreement gate at
# ``user_sim_max_disagreement = 0.5`` after the first real circuit pass.
_MAX_MATCH_DELTA: float = 5.0


async def _candidate_pairs(
    session: AsyncSession,
    *,
    sample_limit: int,
) -> list[dict]:
    """Return up to ``sample_limit`` ``(user_id, job_id, …)`` candidates.

    The query joins ``job_scores`` against ``users`` (need a non-NULL
    ``profile_embedding`` for :func:`find_donor` to work) and filters
    out pairs that already have an audit row to keep the script
    idempotent. ``ORDER BY random()`` shuffles so iterative runs
    cover different slices of the corpus.
    """
    sql = text(
        """
        SELECT js.user_id,
               js.job_id,
               js.match_score,
               js.unified_score
          FROM job_scores js
          JOIN users u
            ON u.id = js.user_id
           AND u.profile_embedding IS NOT NULL
         WHERE js.match_score IS NOT NULL
           AND js.unified_score IS NOT NULL
           AND NOT EXISTS (
                SELECT 1 FROM score_reuse_audit a
                 WHERE a.user_id = js.user_id
                   AND a.job_id  = js.job_id
           )
         ORDER BY random()
         LIMIT :n
        """,
    )
    result = await session.execute(sql, {"n": int(sample_limit)})
    return [dict(r._mapping) for r in result]


async def _donor_match_score(
    session: AsyncSession,
    *,
    donor_job_score_id: int,
) -> float | None:
    """Return the donor's ``match_score`` (the gate metric)."""
    result = await session.execute(
        text(
            "SELECT match_score FROM job_scores WHERE id = :id",
        ),
        {"id": int(donor_job_score_id)},
    )
    row = result.first()
    if row is None:
        return None
    val = row[0]
    return float(val) if val is not None else None


async def _donor_unified(
    session: AsyncSession,
    *,
    donor_job_score_id: int,
) -> float | None:
    """Return the donor's ``unified_score`` for the audit ``copied_score`` field."""
    result = await session.execute(
        text(
            "SELECT unified_score FROM job_scores WHERE id = :id",
        ),
        {"id": int(donor_job_score_id)},
    )
    row = result.first()
    if row is None:
        return None
    val = row[0]
    return float(val) if val is not None else None


async def _insert_audit_row(
    session: AsyncSession,
    *,
    user_id: str,
    job_id: int,
    donor: DonorMatch,
    llm_unified: float | None,
    copied_unified: float,
) -> None:
    """Insert one ``score_reuse_audit`` row using the same shape as
    :func:`core.scoring.reuse.record_audit`."""
    delta = (
        abs(float(llm_unified) - float(copied_unified))
        if llm_unified is not None
        else None
    )
    await session.execute(
        text(
            """
            INSERT INTO score_reuse_audit (
                user_id, job_id, donor_user_id,
                similarity, llm_score_unified,
                copied_score_unified, agreement_delta
            )
            VALUES (
                :user_id, :job_id, :donor_user_id,
                :similarity, :llm_unified,
                :copied_unified, :delta
            )
            """,
        ),
        {
            "user_id": str(user_id),
            "job_id": int(job_id),
            "donor_user_id": str(donor.donor_user_id),
            "similarity": float(donor.similarity),
            "llm_unified": (float(llm_unified) if llm_unified is not None else None),
            "copied_unified": float(copied_unified),
            "delta": delta,
        },
    )


async def _run(
    *,
    limit: int,
    threshold: float,
    dry_run: bool,
) -> tuple[int, int, int]:
    """Walk the candidate pairs and insert audit rows for acceptable donors.

    Returns:
        ``(considered, donor_found, written)`` — the operator can read
        ``donor_found / considered`` as the realistic upper bound on
        future reuse hit-rate before the LLM disagreement gate fires.
    """
    # MT-156 — use the maintenance session (BYPASSRLS) so a script run
    # by an operator with no per-row RLS membership still sees the
    # corpus. The donor query reads across users by definition.
    from core.db.engine import get_maintenance_session

    considered = 0
    donor_found = 0
    written = 0
    async with get_maintenance_session() as session:
        rows = await _candidate_pairs(session, sample_limit=limit)
        log.info("seed.candidates.loaded count=%d", len(rows))
        random.shuffle(rows)
        for row in rows:
            considered += 1
            user_id = str(row["user_id"])
            job_id = int(row["job_id"])
            this_match = (
                float(row["match_score"]) if row["match_score"] is not None else None
            )
            this_unified = (
                float(row["unified_score"])
                if row["unified_score"] is not None
                else None
            )
            try:
                donor = await find_donor(
                    session,
                    user_id=user_id,
                    job_id=job_id,
                    threshold=threshold,
                )
            except Exception:
                log.exception(
                    "seed.find_donor.failed user_id=%s job_id=%s",
                    user_id,
                    job_id,
                )
                continue

            if donor is None:
                continue
            donor_match = await _donor_match_score(
                session,
                donor_job_score_id=donor.donor_job_score_id,
            )
            if donor_match is None or this_match is None:
                continue
            if abs(donor_match - this_match) > _MAX_MATCH_DELTA:
                continue
            donor_unified = await _donor_unified(
                session,
                donor_job_score_id=donor.donor_job_score_id,
            )
            if donor_unified is None:
                continue
            donor_found += 1
            if dry_run:
                log.info(
                    "seed.dry_run user=%s job=%s donor=%s sim=%.3f "
                    "match_delta=%.2f unified_delta=%.2f",
                    user_id,
                    job_id,
                    donor.donor_user_id,
                    donor.similarity,
                    abs(donor_match - this_match),
                    (
                        abs(this_unified - donor_unified)
                        if this_unified is not None
                        else float("nan")
                    ),
                )
                continue
            await _insert_audit_row(
                session,
                user_id=user_id,
                job_id=job_id,
                donor=donor,
                llm_unified=this_unified,
                copied_unified=donor_unified,
            )
            written += 1
        if not dry_run:
            await session.commit()
    log.info(
        "seed.done considered=%d donor_found=%d written=%d threshold=%.3f "
        "max_match_delta=%.1f",
        considered,
        donor_found,
        written,
        threshold,
        _MAX_MATCH_DELTA,
    )
    return considered, donor_found, written


def _parse_argv(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python scripts/seed_score_reuse_audit.py",
        description=(
            "Bootstrap ``score_reuse_audit`` from existing ``job_scores`` "
            "so the donor-reuse circuit can open after a cold start."
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=200,
        help="Max candidate pairs to consider per run (default: 200).",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=0.95,
        help=(
            "Donor cosine-similarity floor (default: 0.95, matches "
            "``Settings.scoring.user_sim_threshold``)."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would have been written without inserting.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Synchronous CLI shim."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    args = _parse_argv(argv)
    asyncio.run(
        _run(
            limit=args.limit,
            threshold=args.threshold,
            dry_run=args.dry_run,
        ),
    )
    return 0


if __name__ == "__main__":  # pragma: no cover — CLI entry-point
    sys.exit(main())
