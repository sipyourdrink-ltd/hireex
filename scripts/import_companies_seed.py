"""Idempotent import of the techmap dataset into ``companies_seed`` (MT-360).

Reads every ``<cp_number>.json`` under ``--source`` and upserts a row
into ``companies_seed`` keyed on ``cp_number``. Running this on a
weekly cadence keeps the table in sync with the upstream
``mluggy/techmap`` re-pull (the upstream project syncs against
``ica.justice.gov.il`` itself).

Usage::

    uv run python -m scripts.import_companies_seed \
        --source "$HOME/IdeaProjects/cloned/techmap/companies"

The script intentionally lives outside the migration so the deploy
artefact stays decoupled from the operator's local dataset clone.
See ``dev/runbooks/data-sources.md`` for the schema mapping and the
re-pull cadence.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path
import sys
from typing import Any

from sqlalchemy import text

from core.db.engine import get_session

logger = logging.getLogger("import_companies_seed")


# Column → upstream JSON key. Ordered so the SQL parameter list stays
# stable across runs (no churn on diff). ``cp_number`` is derived from
# the filename, not the JSON body.
_FIELD_MAP: tuple[tuple[str, str], ...] = (
    ("name", "name"),
    ("description", "description"),
    ("category_id", "categoryId"),
    ("size_band", "size"),
    ("website_url", "websiteUrl"),
    ("careers_url", "careersUrl"),
    ("linkedin_id", "linkedinId"),
    ("linkedin_num", "linkedinNum"),
    ("crunchbase_id", "crunchbaseId"),
    ("ivc_id", "ivcId"),
    ("finder_id", "finderId"),
    ("x_id", "xId"),
    ("facebook_id", "facebookId"),
    ("breezy_id", "breezyId"),
    ("comeet_id", "comeetId"),
    ("greenhouse_id", "greenhouseId"),
    ("lever_id", "leverId"),
)


_UPSERT_SQL = text(
    """
    INSERT INTO companies_seed (
        cp_number, name, description, category_id, size_band,
        website_url, careers_url, linkedin_id, linkedin_num,
        crunchbase_id, ivc_id, finder_id, x_id, facebook_id,
        breezy_id, comeet_id, greenhouse_id, lever_id,
        addresses, is_multinational, is_active, updated_at
    ) VALUES (
        :cp_number, :name, :description, :category_id, :size_band,
        :website_url, :careers_url, :linkedin_id, :linkedin_num,
        :crunchbase_id, :ivc_id, :finder_id, :x_id, :facebook_id,
        :breezy_id, :comeet_id, :greenhouse_id, :lever_id,
        CAST(:addresses AS JSONB), :is_multinational, :is_active, now()
    )
    ON CONFLICT (cp_number) DO UPDATE SET
        name             = EXCLUDED.name,
        description      = EXCLUDED.description,
        category_id      = EXCLUDED.category_id,
        size_band        = EXCLUDED.size_band,
        website_url      = EXCLUDED.website_url,
        careers_url      = EXCLUDED.careers_url,
        linkedin_id      = EXCLUDED.linkedin_id,
        linkedin_num     = EXCLUDED.linkedin_num,
        crunchbase_id    = EXCLUDED.crunchbase_id,
        ivc_id           = EXCLUDED.ivc_id,
        finder_id        = EXCLUDED.finder_id,
        x_id             = EXCLUDED.x_id,
        facebook_id      = EXCLUDED.facebook_id,
        breezy_id        = EXCLUDED.breezy_id,
        comeet_id        = EXCLUDED.comeet_id,
        greenhouse_id    = EXCLUDED.greenhouse_id,
        lever_id         = EXCLUDED.lever_id,
        addresses        = EXCLUDED.addresses,
        is_multinational = EXCLUDED.is_multinational,
        is_active        = EXCLUDED.is_active,
        updated_at       = now()
    """,
)


def _row_from_json(cp_number: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Project an upstream JSON object onto the SQL parameter dict.

    All ATS handle / id columns may be ``None``; the upsert tolerates
    NULLs and only the ``cp_number`` + ``name`` are required. The
    ``addresses`` column is serialised to a JSON string so the JSONB
    cast in the SQL above is the single normalisation point.
    """
    out: dict[str, Any] = {"cp_number": cp_number}
    for col, key in _FIELD_MAP:
        out[col] = payload.get(key)
    addresses = payload.get("addresses")
    out["addresses"] = (
        json.dumps(addresses, ensure_ascii=False) if addresses is not None else None
    )
    out["is_multinational"] = bool(payload.get("isMultinational", False))
    out["is_active"] = bool(payload.get("isActive", True))
    return out


async def import_directory(
    source: Path,
    *,
    batch_size: int = 200,
    mark_removed: bool = False,
) -> int:
    """Walk ``source/*.json`` and upsert every row. Returns count.

    Bad / missing JSON files are logged + skipped; we do not fail the
    whole import on one rogue file.

    MT-546: when ``mark_removed=True``, after the upsert flip
    ``is_active=FALSE`` for every row whose ``cp_number`` was NOT
    present in this run. Upstream techmap does not emit delete
    tombstones, so the diff is the only signal that a company has
    shut down.
    """
    files = sorted(source.glob("*.json"))
    if not files:
        logger.warning("import_companies_seed.no_files dir=%s", source)
        return 0

    logger.info(
        "import_companies_seed.start dir=%s files=%d batch=%d mark_removed=%s",
        source,
        len(files),
        batch_size,
        mark_removed,
    )
    total = 0
    batch: list[dict[str, Any]] = []
    seen: set[str] = set()
    async with get_session() as session:
        for path in files:
            cp_number = path.stem
            if not cp_number or not cp_number.isdigit():
                logger.debug("skip non-numeric filename=%s", path.name)
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("skip bad file=%s err=%s", path.name, exc)
                continue
            if not payload.get("name"):
                logger.debug("skip nameless file=%s", path.name)
                continue
            seen.add(cp_number)
            batch.append(_row_from_json(cp_number, payload))
            if len(batch) >= batch_size:
                await session.execute(_UPSERT_SQL, batch)
                await session.commit()
                total += len(batch)
                batch.clear()
        if batch:
            await session.execute(_UPSERT_SQL, batch)
            await session.commit()
            total += len(batch)

        if mark_removed and seen:
            # Flip is_active=FALSE for rows missing from this import. We
            # never DELETE — provenance for any `job_listings` rows that
            # reference these companies must survive a tombstone.
            removed_res = await session.execute(
                text(
                    "UPDATE companies_seed SET is_active = FALSE, "
                    "       updated_at = now() "
                    " WHERE is_active = TRUE "
                    "   AND cp_number NOT IN "
                    "       (SELECT unnest(CAST(:seen AS text[])))",
                ),
                {"seen": list(seen)},
            )
            await session.commit()
            removed = int(removed_res.rowcount or 0)
            logger.info(
                "import_companies_seed.tombstoned removed=%d total_seen=%d",
                removed,
                len(seen),
            )

    logger.info("import_companies_seed.done rows=%d", total)
    return total


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        required=True,
        type=Path,
        help="Directory containing <cp_number>.json files.",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=200,
        help="Rows per upsert batch (default: 200).",
    )
    parser.add_argument(
        "--mark-removed",
        action="store_true",
        help=(
            "MT-546: after the upsert, flip is_active=FALSE for any "
            "cp_number missing from this import. Use on the cron path; "
            "skip on partial / dev-only imports."
        ),
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    if not args.source.is_dir():
        logger.error("source not a directory: %s", args.source)
        return 2

    rows = asyncio.run(
        import_directory(
            args.source,
            batch_size=args.batch_size,
            mark_removed=args.mark_removed,
        ),
    )
    logger.info("imported rows=%d", rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
