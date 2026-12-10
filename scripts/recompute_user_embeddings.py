"""One-shot rebuild of ``users.profile_embedding`` for MT-07.

The commit-profile hook (``POST /settings/commit_profile``) keeps every
active user's embedding fresh in normal operation. This script exists
for the two cases the hook does not cover:

* **Initial deploy.** The migration adds the column NULL across the
  board; running this script populates the embedding for every user
  whose profile already exists on disk so the donor lookup has data
  to work with on day one.
* **Embedder swap / serialization change.** Bumping the contract in
  :func:`core.scoring.reuse.build_profile_text` or pointing
  ``HIREEX_EMBEDDER`` at a different model invalidates every existing
  embedding. Re-run with ``--force`` to overwrite all rows; without
  ``--force`` only NULL embeddings get filled.

Idempotent and safe to re-run. ``--dry-run`` prints what would change
without writing.

Usage::

    uv run python scripts/recompute_user_embeddings.py [--dry-run]
        [--user-id UUID] [--force]
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import sys
from typing import Annotated
from uuid import UUID

from sqlalchemy import text
import typer

# Bootstrap so ``core.*`` works when invoked from the repo root.
_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from core.config import get_candidate_profile_for_user  # noqa: E402
from core.db.engine import get_session  # noqa: E402
from core.scoring.reuse import recompute_user_embedding  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("recompute_user_embeddings")

app = typer.Typer(add_completion=False, no_args_is_help=False)


async def _list_targets(
    *,
    force: bool,
    only_user: UUID | None,
) -> list[tuple[UUID, str]]:
    """Return ``[(user_id, email)]`` rows that need embedding."""
    if only_user is not None:
        sql = text("SELECT id, email FROM users WHERE id = :uid")
        params: dict[str, object] = {"uid": str(only_user)}
    elif force:
        sql = text("SELECT id, email FROM users ORDER BY created_at ASC")
        params = {}
    else:
        sql = text(
            "SELECT id, email FROM users "
            "WHERE profile_embedding IS NULL "
            "ORDER BY created_at ASC",
        )
        params = {}
    async with get_session() as session:
        rows = (await session.execute(sql, params)).all()
    return [(UUID(str(r.id)), str(r.email)) for r in rows]


async def _process_one(
    user_id: UUID,
    email: str,
    *,
    dry_run: bool,
) -> tuple[bool, str]:
    """Recompute the embedding for one user; return (ok, note)."""
    try:
        profile = get_candidate_profile_for_user(email)
    except FileNotFoundError as exc:  # strict-mode misses
        return False, f"no profile on disk: {exc}"
    except Exception as exc:
        return False, f"profile load failed: {exc.__class__.__name__}: {exc}"

    if dry_run:
        return True, "dry-run"

    try:
        async with get_session() as session:
            await recompute_user_embedding(
                session,
                user_id=user_id,
                profile=profile,
            )
            await session.commit()
    except Exception as exc:
        return False, f"embedding write failed: {exc.__class__.__name__}: {exc}"
    return True, "written"


async def _run(
    *,
    dry_run: bool,
    force: bool,
    only_user: UUID | None,
) -> None:
    targets = await _list_targets(force=force, only_user=only_user)
    if not targets:
        log.info("no users to process")
        return
    log.info(
        "processing %d user(s) (dry_run=%s force=%s)", len(targets), dry_run, force
    )

    ok_count = 0
    fail_count = 0
    for uid, email in targets:
        ok, note = await _process_one(uid, email, dry_run=dry_run)
        if ok:
            ok_count += 1
            log.info("user_id=%s email=%s -> %s", uid, email, note)
        else:
            fail_count += 1
            log.warning("user_id=%s email=%s -> %s", uid, email, note)
    log.info("done: ok=%d failed=%d", ok_count, fail_count)


@app.command()
def main(
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Print plans, do not write."),
    ] = False,
    force: Annotated[
        bool,
        typer.Option(
            "--force",
            help="Overwrite existing embeddings (default: only NULL rows).",
        ),
    ] = False,
    user_id: Annotated[
        str | None,
        typer.Option(
            "--user-id",
            help="Process exactly one user by UUID.",
        ),
    ] = None,
) -> None:
    """Recompute ``users.profile_embedding`` for one or all users."""
    only_user: UUID | None = None
    if user_id:
        try:
            only_user = UUID(user_id)
        except ValueError as exc:
            raise typer.BadParameter(f"invalid UUID: {user_id}") from exc
    asyncio.run(_run(dry_run=dry_run, force=force, only_user=only_user))


if __name__ == "__main__":
    app()
