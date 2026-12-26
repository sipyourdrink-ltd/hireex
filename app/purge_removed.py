"""Delete stored postings of removed employers: ``python -m app.purge_removed``.

Reads already hide these postings. This command deletes them, together with the
scores, actions, notes, run memberships, evidence, hunt results and match
notifications that point at them, in every workspace. It is safe to repeat.
Copies outside this database (exports, backups, mail) are not reached.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.config import load_settings
from domain.sources.removed import removal_list

# Every table that cascades from a deleted posting, counted before it goes.
_REFERENCES = (
    "user_job_states",
    "user_job_events",
    "job_scores",
    "job_duplicate_links",
    "discovery_run_postings",
    "posting_observations",
    "hunt_results",
    "posting_closures",
)
_BATCH = 500


async def purge(database_url: str) -> dict[str, int]:
    """Delete removed postings as the schema owner; return what was deleted."""

    removed = removal_list()
    counts = {"postings": 0, "notifications": 0, **{table: 0 for table in _REFERENCES}}
    if not removed:
        return counts
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            rows = await connection.stream(
                text("SELECT id, source, company, url FROM job_postings")
            )
            ids = [
                row.id
                async for row in rows
                if removed.posting(row.source, row.company, row.url)
            ]
            for start in range(0, len(ids), _BATCH):
                batch = {"ids": ids[start : start + _BATCH]}
                for table in _REFERENCES:
                    counts[table] += int(
                        await connection.scalar(
                            text(f"SELECT count(*) FROM {table} WHERE posting_id = ANY(:ids)"),
                            batch,
                        )
                        or 0
                    )
                notified = await connection.execute(
                    text("DELETE FROM notifications WHERE dedup_key = ANY(:keys)"),
                    {"keys": [f"good_match:{posting}" for posting in batch["ids"]]},
                )
                counts["notifications"] += notified.rowcount
                deleted = await connection.execute(
                    text("DELETE FROM job_postings WHERE id = ANY(:ids)"), batch
                )
                counts["postings"] += deleted.rowcount
    finally:
        await engine.dispose()
    return counts


def main() -> int:
    try:
        maintenance = os.environ.get("HIREEX_DATABASE__MAINTENANCE_URL")
        url =maintenance or load_settings(os.environ).database_url
        counts = asyncio.run(purge(url))
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    except Exception as error:
        # A database error can carry the connection string or row data.
        print(f"Purge failed ({type(error).__name__}). Nothing was deleted.", file=sys.stderr)
        return 1
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
