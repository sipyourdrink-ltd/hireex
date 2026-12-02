"""Backfill legacy single-user scores from ``job_listings`` into ``job_scores``.

MT-01 helper. Cherry-picked from the local ``multiuser`` branch design,
implemented as a standalone, idempotent Python script (deliberately
**not** an Alembic data migration) so MT-01 can ship in isolation
before the ``users`` table arrives in MT-02.

What it does
------------
Copies every scored row from ``job_listings`` (``unified_score IS NOT
NULL``) into ``job_scores`` under a single owner identifier. The owner
defaults to ``admin@example.com`` — the legacy single-user
data owner — but can be overridden via ``--owner-email``. The insert
uses ``ON CONFLICT (user_id, job_id) DO NOTHING`` so re-running is
free.

What it does *not* do
---------------------
* No deletes, no truncates, no drops on ``job_listings`` or anywhere
  else: the legacy score columns on ``job_listings`` stay in place
  until MT-04 flips writes onto ``job_scores`` and drops them.
* Does not touch the ``users`` table (does not yet exist on ``main``;
  MT-02 ships it). When MT-02 introduces the FK, the operator should
  re-run this script — ``user_id`` rewriting (email → uuid) is MT-02's
  responsibility and lands in that ticket's migration body.

Operator usage
--------------
::

    uv run python scripts/backfill_legacy_scores_to_job_scores.py \\
        --owner-email admin@example.com --dry-run

    uv run python scripts/backfill_legacy_scores_to_job_scores.py \\
        --owner-email admin@example.com

The script logs (via ``structlog``) the number of source rows scanned
and the number of new rows inserted (already-present rows are skipped
silently by the ``ON CONFLICT`` clause).
"""

from __future__ import annotations

import asyncio

# Bootstrap the package path so ``core.*`` imports work when invoked
# directly from the repo root via ``python scripts/...``.
import os
import sys
from typing import Annotated

from sqlalchemy import bindparam, text
import structlog
import typer

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from core.db.engine import get_session  # noqa: E402

logger = structlog.get_logger(__name__)
app = typer.Typer(add_completion=False)


_BACKFILL_SQL = text(
    """
    INSERT INTO job_scores (
        user_id, job_id,
        match_score, penalty_score, risk_score,
        friction_score, unified_score,
        role_fit, stack_match, ai_depth, salary_potential, growth,
        ai_model_reasoning, score_origin, created_at, updated_at
    )
    SELECT
        :owner_email, jl.id,
        jl.match_score, jl.penalty_score, jl.risk_score,
        jl.friction_score, jl.unified_score,
        jl.role_fit, jl.stack_match, jl.ai_depth,
        jl.salary_potential, jl.growth,
        jl.ai_model_reasoning, 'backfill_mt01',
        COALESCE(jl.updated_at, NOW()),
        COALESCE(jl.updated_at, NOW())
    FROM job_listings jl
    WHERE jl.unified_score IS NOT NULL
    ON CONFLICT (user_id, job_id) DO NOTHING
    """,
).bindparams(bindparam("owner_email"))


_COUNT_SOURCE_SQL = text(
    "SELECT COUNT(*) FROM job_listings WHERE unified_score IS NOT NULL",
)


_COUNT_DEST_SQL = text(
    "SELECT COUNT(*) FROM job_scores "
    "WHERE user_id = :owner_email AND score_origin = 'backfill_mt01'",
).bindparams(bindparam("owner_email"))


_USERS_TABLE_EXISTS_SQL = text(
    """
    SELECT EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = 'users'
    )
    """,
)


async def _check_users_table_present() -> bool:
    """Return ``True`` iff the ``users`` table exists in the public schema."""
    async with get_session() as session:
        row = (await session.execute(_USERS_TABLE_EXISTS_SQL)).scalar_one()
        return bool(row)


async def _resolve_user_id(owner_email: str) -> str:
    """Resolve ``owner_email`` to the value to store in ``job_scores.user_id``.

    Args:
        owner_email: Operator-supplied owner email.

    Returns:
        The ``user_id`` value to insert. When the ``users`` table exists
        and a row matches ``owner_email``, the row's ``id`` (cast to
        text) is returned. Otherwise ``owner_email`` is returned and a
        warning is logged: MT-02 is expected to add the FK and rewrite
        these rows.
    """
    if not await _check_users_table_present():
        logger.warning(
            "users_table_missing_using_email_literal",
            owner_email=owner_email,
            note="MT-02 will add users + FK; re-run after MT-02 ships.",
        )
        return owner_email

    async with get_session() as session:
        row = (
            await session.execute(
                text("SELECT id FROM users WHERE email = :email LIMIT 1"),
                {"email": owner_email},
            )
        ).first()
        if row is None:
            logger.warning(
                "users_row_missing_using_email_literal",
                owner_email=owner_email,
                note=(
                    "users table exists but no row matches the owner "
                    "email; insert one and re-run."
                ),
            )
            return owner_email
        return str(row[0])


async def _run(owner_email: str, dry_run: bool) -> None:
    """Execute the backfill."""
    user_id = await _resolve_user_id(owner_email)

    async with get_session() as session:
        source_count = (await session.execute(_COUNT_SOURCE_SQL)).scalar_one()
        existing = (
            await session.execute(_COUNT_DEST_SQL, {"owner_email": user_id})
        ).scalar_one()

    logger.info(
        "backfill_pre_check",
        source_rows=int(source_count),
        existing_backfilled=int(existing),
        owner_email=owner_email,
        resolved_user_id=user_id,
        dry_run=dry_run,
    )

    if dry_run:
        logger.info("backfill_dry_run_complete_no_writes")
        return

    async with get_session() as session:
        result = await session.execute(_BACKFILL_SQL, {"owner_email": user_id})
        await session.commit()
        inserted = result.rowcount or 0

    async with get_session() as session:
        new_total = (
            await session.execute(_COUNT_DEST_SQL, {"owner_email": user_id})
        ).scalar_one()

    logger.info(
        "backfill_complete",
        inserted=int(inserted),
        backfilled_total=int(new_total),
        skipped_due_to_conflict=int(int(source_count) - int(new_total)),
    )


@app.command()
def main(
    owner_email: Annotated[
        str,
        typer.Option(
            "--owner-email",
            "--user-email",
            help=(
                "User identifier to write into job_scores.user_id. "
                "Defaults to the legacy single-user data owner. "
                "MT-20 calls this script with ``--user-email`` so the "
                "seeded operator user owns the 6,589 backfilled rows."
            ),
        ),
    ] = "admin@example.com",
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run/--no-dry-run",
            help="Skip the INSERT; only log source/destination counts.",
        ),
    ] = False,
) -> None:
    """Idempotent backfill of legacy scores into ``job_scores``."""
    asyncio.run(_run(owner_email=owner_email, dry_run=dry_run))


if __name__ == "__main__":
    app()
