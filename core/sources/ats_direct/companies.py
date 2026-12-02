"""Per-ATS company slug loader.

Reads the curated board-slug list from ``config/ats_companies.toml``
when present, else falls back to the tracked template
``config/ats_companies.example.toml``. The private file is gitignored
so each deployment can maintain its own list without leaking it.

Schema (per ATS section)::

    [greenhouse]
    slugs = ["anthropic", "openai", ...]

A missing file, missing section, or missing ``slugs`` key all resolve
to an empty list — the adapter treats that as "nothing to fetch" and
no-ops gracefully.

MT-541 layered the ``companies_seed`` Postgres table on top of the TOML
list. ``load_companies_with_seed`` merges DB-discovered slugs with the
TOML override (TOML wins on collision so per-deploy overrides remain
authoritative).
"""

from __future__ import annotations

import logging
from pathlib import Path
import tomllib
from typing import Final

from sqlalchemy import select

log = logging.getLogger(__name__)

_CONFIG_DIR: Final[Path] = Path(__file__).resolve().parents[3] / "config"
_PRIVATE_FILE: Final[Path] = _CONFIG_DIR / "ats_companies.toml"
_EXAMPLE_FILE: Final[Path] = _CONFIG_DIR / "ats_companies.example.toml"

# Map of ats_key → CompaniesSeed column name carrying the slug. Kept as
# a module constant so the loader stays cheap to test.
_SEED_COLUMN: Final[dict[str, str]] = {
    "greenhouse": "greenhouse_id",
    "lever": "lever_id",
    "ashby": "breezy_id",  # techmap conflates Ashby/Breezy under breezy_id
    "workable": "comeet_id",  # closest analogue in techmap schema
}


def _resolve_path() -> Path | None:
    """Return private file if it exists, else example, else None."""
    if _PRIVATE_FILE.is_file():
        return _PRIVATE_FILE
    if _EXAMPLE_FILE.is_file():
        return _EXAMPLE_FILE
    return None


async def load_companies_db_seed(ats_key: str) -> list[str]:
    """Pull active slugs for ``ats_key`` from ``companies_seed``.

    Returns an empty list if the column mapping is unknown, the table is
    empty, or any DB error fires (we keep ingest going on a degraded
    config rather than crashing the whole wave — see MT-540).
    """
    column = _SEED_COLUMN.get(ats_key)
    if column is None:
        return []
    try:
        # Local imports keep this module importable in environments
        # without the DB stack (unit tests of the TOML path).
        from core.db.engine import get_session
        from core.db.models import CompaniesSeed
    except ImportError as exc:  # pragma: no cover - defensive
        log.warning("ats_direct seed: db modules unavailable: %s", exc)
        return []

    col_attr = getattr(CompaniesSeed, column, None)
    if col_attr is None:
        return []
    try:
        async with get_session() as session:
            stmt = (
                select(col_attr)
                .where(col_attr.is_not(None))
                .where(CompaniesSeed.is_active.is_(True))
            )
            rows = (await session.execute(stmt)).scalars().all()
    except Exception as exc:
        log.warning(
            "ats_direct seed: query for %s failed: %s",
            ats_key,
            exc,
        )
        return []
    out: list[str] = []
    for r in rows:
        if isinstance(r, str) and r.strip():
            out.append(r.strip())
    return out


async def load_companies_with_seed(ats_key: str) -> list[str]:
    """TOML overrides ∪ DB seed slugs, deduped, TOML order preserved first."""
    toml_slugs = load_companies(ats_key)
    db_slugs = await load_companies_db_seed(ats_key)
    seen: set[str] = set()
    out: list[str] = []
    for s in (*toml_slugs, *db_slugs):
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def load_companies(ats_key: str) -> list[str]:
    """Return the list of board slugs configured for ``ats_key``.

    Args:
        ats_key: ATS identifier — ``greenhouse``, ``lever``, ``ashby``,
            or ``workable``.

    Returns:
        List of slug strings. Empty if no config file, no section, or
        empty ``slugs`` value. Non-string entries are dropped with a
        warning.
    """
    path = _resolve_path()
    if path is None:
        log.debug(
            "ats_direct: no config/ats_companies.toml or .example found; "
            "returning empty slug list for %s",
            ats_key,
        )
        return []

    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        log.warning("ats_direct: failed to parse %s: %s", path, exc)
        return []

    section = data.get(ats_key) or {}
    raw = section.get("slugs") or []
    if not isinstance(raw, list):
        log.warning(
            "ats_direct: %s[%s].slugs is not a list; ignoring",
            path.name,
            ats_key,
        )
        return []

    out: list[str] = []
    for item in raw:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        else:
            log.warning(
                "ats_direct: dropping non-string slug %r in [%s]",
                item,
                ats_key,
            )
    return out
