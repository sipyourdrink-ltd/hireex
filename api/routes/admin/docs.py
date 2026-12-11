"""Admin docs route — serve operator runbook markdown in-app (MT-48).

Endpoints:

* ``GET /admin/docs``        — flat doc list with title, slug, directory group.
* ``GET /admin/docs/{slug}`` — raw markdown + Russian variant + last_updated.

The slug→path mapping is a static dict. Dynamic path discovery is
explicitly avoided: path traversal via untrusted slugs would leak files
not in the intended set.

Both endpoints inherit ``Depends(require_admin)`` from the admin mount
in :mod:`api.routes.admin`.
"""

from __future__ import annotations

import datetime
from pathlib import Path
import re
from typing import Any

from fastapi import APIRouter, HTTPException, status

# ---------------------------------------------------------------------------
# Static doc registry — slug : relative path from DOCS_ROOT
# ---------------------------------------------------------------------------

# The canonical English docs live under  <repo>/docs/.
# Resolve relative to this file:  api/routes/admin/docs.py → ../../../../docs
_HERE = Path(__file__).resolve().parent
_DOCS_ROOT = (_HERE / ".." / ".." / ".." / "docs").resolve()

# Static allowlist — adding a new doc requires a code change, which is the
# desired security posture (no accidental file exposure).
#
# Root items keep this registry order in the sidebar.
#
# not-available-in-this-version: the operator guide, index, getting-started,
# architecture, configuration, scoring, jobs-and-schedules, agent,
# privacy-and-data, tavily and contributing pages are not in this version;
# they are written at release and get their slugs then.
_SLUG_TO_PATH: dict[str, Path] = {
    "ingestion": _DOCS_ROOT / "ingestion.md",
    "model-keys": _DOCS_ROOT / "model-keys.md",
    "multi-tenancy": _DOCS_ROOT / "multi-tenancy.md",
    "guides/local-db": _DOCS_ROOT / "guides" / "local-db.md",
    "guides/prefilter-usage": _DOCS_ROOT / "guides" / "prefilter-usage.md",
}

# Russian translation root mirrors the English structure under
# ``docs/ru``. The directory tree there is a 1:1 shadow of the slugs in
# :data:`_SLUG_TO_PATH`, so deriving the RU path from each registered
# source path (rather than the requested slug) keeps the two surfaces from
# drifting silently when a new doc lands. Pre-MT-949 this root pointed
# at ``dev/runbooks/ru``, but ``dev/`` is in ``.dockerignore`` so RU
# files never shipped to prod — the admin UI permanently displayed
# "Russian translation not yet available" regardless of what the
# repository carried.
_RU_ROOT = (_HERE / ".." / ".." / ".." / "docs" / "ru").resolve()
_SLUG_TO_RU_PATH: dict[str, Path] = {
    slug: _RU_ROOT / path.relative_to(_DOCS_ROOT)
    for slug, path in _SLUG_TO_PATH.items()
}


def _ru_path(slug: str) -> Path:
    """Return the expected RU translation path for a known *slug*.

    Paths come only from the static document registry, including nested
    entries such as ``guides/local-db``. Callers must
    ``Path.exists()`` the result before reading — slugs without a RU
    sibling are valid; the API surfaces ``content_md_ru = None`` and the
    UI renders the ``translation_pending`` banner.
    """
    return _SLUG_TO_RU_PATH[slug]


def _extract_title(content: str, slug: str) -> str:
    """Pull the first H1 heading from markdown; fall back to the slug."""
    m = re.search(r"^#\s+(.+)$", content, re.MULTILINE)
    if m:
        return m.group(1).strip()
    return slug.replace("-", " ").title()


def _last_updated(path: Path) -> str | None:
    """Return ISO-8601 mtime for *path*, or None when the file is missing."""
    try:
        ts = path.stat().st_mtime
        return datetime.datetime.fromtimestamp(ts, tz=datetime.UTC).isoformat()
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/docs", tags=["admin", "docs"])


def _build_tree() -> list[dict[str, Any]]:
    """Return docs grouped as a flat list with directory metadata.

    Groups: root, operations, guides. Root items keep the registry's
    insertion order; sub-grouped entries (operations/, guides/) sort
    alphabetically within their group.
    """
    groups: dict[str, list[dict[str, Any]]] = {
        "": [],
        "operations": [],
        "guides": [],
    }
    for slug, path in _SLUG_TO_PATH.items():
        if not path.exists():
            continue
        content = path.read_text("utf-8", errors="replace")
        title = _extract_title(content, slug)
        ru_file = _ru_path(slug)
        group = slug.split("/")[0] if "/" in slug else ""
        entry: dict[str, Any] = {
            "slug": slug,
            "title": title,
            "has_ru": ru_file.exists(),
            "group": group,
        }
        groups.setdefault(group, []).append(entry)

    result: list[dict[str, Any]] = []
    for group_key in ("", "operations", "guides"):
        items = groups.get(group_key, [])
        if not items:
            continue
        # Root-level items: preserve registry order.
        # Sub-groups: alphabetical within their bucket for predictability.
        ordered = items if group_key == "" else sorted(items, key=lambda x: x["slug"])
        result.append({"group": group_key, "items": ordered})
    return result


@router.get("")
async def docs_list() -> list[dict[str, Any]]:
    """Return the grouped doc tree.

    Returns:
        List of group objects, each with ``group`` (str) and ``items``
        (list of ``{slug, title, has_ru, group}``).
    """
    return _build_tree()


@router.get("/{slug:path}")
async def docs_get(slug: str) -> dict[str, Any]:
    """Return a single doc's markdown content.

    Args:
        slug: One of the known slugs from the static registry.

    Returns:
        ``{slug, title, content_md, content_md_ru, last_updated}`` where
        ``content_md_ru`` is ``None`` when no Russian translation exists.

    Raises:
        HTTPException: 404 when the slug is not in the allowlist or the
            English source file is missing.
    """
    path = _SLUG_TO_PATH.get(slug)
    if path is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Doc '{slug}' not found.")
    if not path.exists():
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Doc '{slug}' file missing on disk.",
        )

    content = path.read_text("utf-8", errors="replace")
    title = _extract_title(content, slug)

    ru_file = _ru_path(slug)
    content_ru: str | None = None
    if ru_file.exists():
        content_ru = ru_file.read_text("utf-8", errors="replace")

    return {
        "slug": slug,
        "title": title,
        "content_md": content,
        "content_md_ru": content_ru,
        "last_updated": _last_updated(path),
    }
