"""Delete stored postings of removed employers and feeds: ``python -m app.purge_removed``.

Reads already hide these postings. This command deletes them, together with the
scores, actions, notes, run memberships, evidence, hunt results and
notifications that point at them, in every workspace. It is safe to repeat.
Copies outside this database (exports, backups, mail) are not reached.

It connects as the schema owner. Forced row security applies to that role too,
so the one transaction lifts FORCE on the tables it reads, under an exclusive
lock, and restores it before committing. No other session sees the tables in
that state, and the application role gains nothing. ``row_security = off`` makes
PostgreSQL raise an error wherever a row would be hidden, so a role that cannot
read everything deletes nothing and reports no counts.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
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
    "jobicy_status",
    "posting_boards",
)
_BATCH = 500
_TABLES = ("job_postings", "notifications", *_REFERENCES)

# A notification points at a posting through its match key, its link, or its
# text. URLs are compared whole, so /jobs/1 does not match /jobs/12.
_NOTICES = text(
    """
    DELETE FROM notifications
    WHERE dedup_key = ANY(:keys)
       OR link = ANY(:urls)
       OR EXISTS (
           SELECT 1 FROM unnest(CAST(:ids AS text[])) AS posting(id)
           WHERE position(posting.id IN coalesce(link, '') || ' ' || body) > 0
       )
       OR EXISTS (
           SELECT 1 FROM unnest(CAST(:urls AS text[])) AS posting(url)
           WHERE position(' ' || posting.url || ' ' IN ' ' || body || ' ') > 0
       )
    """
)


async def _lift_forced_security(connection: AsyncConnection) -> list[str]:
    """Let the owner see every row until this transaction ends."""

    forced = list(
        await connection.scalars(
            text(
                "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace "
                "AND relname = ANY(:tables) AND relforcerowsecurity ORDER BY relname"
            ),
            {"tables": list(_TABLES)},
        )
    )
    await connection.execute(text("SET LOCAL lock_timeout = '30s'"))
    await connection.execute(text("SET LOCAL row_security = off"))
    for table in forced:
        # Only the owner may do this; anyone else fails here.
        await connection.execute(text(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY"))
    return forced


async def purge(database_url: str) -> dict[str, int]:
    """Delete removed postings as the schema owner; return what was deleted."""

    removed = removal_list()
    counts = {"postings": 0, "notifications": 0, **{table: 0 for table in _REFERENCES}}
    if not removed:
        return counts
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            forced = await _lift_forced_security(connection)
            rows = await connection.execute(
                text("SELECT id, source, company, url FROM job_postings")
            )
            pattern = removed.url_pattern()
            # Copies on another board that name the removed board as their original.
            copies = set(
                await connection.scalars(
                    text(
                        "SELECT posting_id FROM posting_observations "
                        "WHERE canonical_url ~* :board"
                    ),
                    {"board": pattern},
                )
                if pattern
                else ()
            )
            copies.update(
                await connection.scalars(
                    text("SELECT posting_id FROM posting_boards WHERE board = ANY(:boards)"),
                    {"boards": [f"{src}:{slug}" for src, slug in removed.entries]},
                )
            )
            gone = [
                row
                for row in rows
                if row.id in copies or removed.posting(row.source, row.company, row.url)
            ]
            for start in range(0, len(gone), _BATCH):
                chunk = gone[start : start + _BATCH]
                batch = {"ids": [row.id for row in chunk]}
                for table in _REFERENCES:
                    counts[table] += int(
                        await connection.scalar(
                            text(f"SELECT count(*) FROM {table} WHERE posting_id = ANY(:ids)"),
                            batch,
                        )
                        or 0
                    )
                notified = await connection.execute(
                    _NOTICES,
                    {
                        "keys": [f"good_match:{row.id}" for row in chunk],
                        "ids": [str(row.id) for row in chunk],
                        "urls": [row.url for row in chunk],
                    },
                )
                counts["notifications"] += notified.rowcount
                deleted = await connection.execute(
                    text("DELETE FROM job_postings WHERE id = ANY(:ids)"), batch
                )
                counts["postings"] += deleted.rowcount
            for table in forced:
                await connection.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
    finally:
        await engine.dispose()
    return counts


def main() -> int:
    try:
        maintenance = os.environ.get("HIREEX_DATABASE__MAINTENANCE_URL")
        url = maintenance or load_settings(os.environ).database_url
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
