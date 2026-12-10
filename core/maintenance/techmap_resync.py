"""MT-546 — weekly techmap re-pull into ``companies_seed``.

The upstream ``mluggy/techmap`` clone lives on the deploy host and is
rsync'd by the operator. This job re-runs ``import_directory`` on a
fixed cron tick so the table never goes stale, and tombstones removed
companies (``is_active=FALSE``) by computing the cp_number diff.

The job is idempotent: a re-run on the same dataset re-asserts the
same `is_active` flags. ``HIREEX_TECHMAP_SRC_DIR`` overrides the
default `/data/techmap/companies` path.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

_DEFAULT_SRC = Path("/data/techmap/companies")


async def run_techmap_resync(_session: AsyncSession) -> int:
    """Run the techmap re-pull. Returns the upserted row count.

    The session arg is unused — :func:`import_directory` opens its own
    session inside :mod:`scripts.import_companies_seed`. We accept it
    only to match the :class:`JobSpec` body signature.
    """
    src_path = Path(os.environ.get("HIREEX_TECHMAP_SRC_DIR", str(_DEFAULT_SRC)))
    if not src_path.is_dir():
        log.info(
            "techmap_resync.skip reason=missing_src dir=%s",
            src_path,
        )
        return 0
    # Local import — keeps ``scripts/`` off the import path during test
    # collection and avoids a cycle through ``core.db.engine``.
    from scripts.import_companies_seed import (
        import_directory,
    )

    rows = await import_directory(src_path, mark_removed=True)
    log.info("techmap_resync.ok rows=%d dir=%s", rows, src_path)
    return rows
