"""Demo-mode safety: blocked surfaces and the synthetic seed import.

Demo mode is an in-app enforcement layer on top of the deployment-level
refusal in ``scripts/deploy_hireex.py`` (which rejects provider, payment and
mail credentials in the demo env file). Nothing here reads the process
environment: every decision is keyed on the validated ``Settings`` value
``demo_mode``, which defaults to ``False``. When it is off, every helper in
this module is a no-op and the application behaves exactly as before.

In demo mode every request that is not ``GET``, ``HEAD`` or ``OPTIONS`` is
refused, except starting and ending the demo session and the read-only demo
MCP endpoint. Saved views, job actions, notes, settings, discovery, model
calls, sign-in and account changes are therefore all disabled.

Read-only demo surfaces keep working: public postings list/detail/facets,
stats, settings and profile reads, health and setup status. The only
write the demo performs on its own is the explicit synthetic seed import
(:func:`import_seed_postings`), which
accepts only files whose entries are already validated synthetic postings
(see :func:`parse_seed_document`) and refuses anything that looks like a
real CV, key, invoice, or credential.

This module never touches the legacy ``api/`` / ``core/`` / ``flows/``
trees; it only guards the current ``app/`` application.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from domain.jobs import JobPosting

DEMO_DISABLED_DETAIL = "demo mode: this operation is disabled"
DEMO_SEED_SOURCE = "demo-seed"

_SAFE_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS"})

# The only writes a demo visitor may make. Everything else that is not a safe
# method is refused, so a route added later is denied without being listed.
# The middleware in ``app.main`` applies this before any handler runs.
_ALLOWED_WRITES: frozenset[tuple[str, str]] = frozenset(
    {
        # Start and end the one-hour synthetic session.
        ("POST", "/api/demo/session"),
        ("POST", "/api/auth/logout"),
        # Read-only tools over the synthetic postings (mcp.demo); JSON-RPC
        # needs POST.
        ("POST", "/mcp/demo"),
    }
)

# These reads can invoke a provider or change notification preferences.
_BLOCKED_READS: frozenset[str] = frozenset(
    {"/api/llm/recommend", "/api/notifications/unsubscribe"}
)


def is_demo(settings: Settings | None) -> bool:
    return bool(settings is not None and settings.demo_mode)


def demo_disabled() -> HTTPException:
    """The single safe refusal for every disabled demo surface."""

    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=DEMO_DISABLED_DETAIL,
        headers={"Cache-Control": "no-store"},
    )


def demo_unavailable(detail: str = "demo seed is not available") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=detail,
        headers={"Cache-Control": "no-store"},
    )


def require_not_demo(request: Request) -> None:
    """Raise ``403`` when the app is in demo mode; a no-op otherwise."""

    settings: Settings | None = getattr(request.app.state, "settings", None)
    if is_demo(settings):
        raise demo_disabled()


def blocked_reason(method: str, path: str) -> str | None:
    """Return the refusal detail when ``method path`` is blocked in demo mode."""

    if method in _SAFE_METHODS:
        return DEMO_DISABLED_DETAIL if path in _BLOCKED_READS else None
    if (method, path) in _ALLOWED_WRITES:
        return None
    return DEMO_DISABLED_DETAIL


def is_blocked(method: str, path: str) -> bool:
    return blocked_reason(method, path) is not None


# ---------------------------------------------------------------------------
# Synthetic seed import
# ---------------------------------------------------------------------------

# Keys/needles that mark a seed document as carrying real user material.
# A legitimate synthetic posting carries none of these; the import refuses
# the whole file rather than trying to redact it.
_FORBIDDEN_NEEDLES: tuple[str, ...] = (
    "api_key",
    "apikey",
    "secret",
    "password",
    "invoice",
    "billing",
    "cv",
    "resume",
    "candidate",
    "email",
    "@",
)

_SEED_FILE_NAMES: tuple[str, ...] = ("jobs.json", "postings.json", "seed.json")


def _looks_synthetic(document: Any) -> bool:
    """Accept only an explicitly synthetic seed document.

    The document must be a JSON array (or an object with a ``postings`` or
    ``jobs`` array) whose entries carry ``synthetic: true`` and none of the
    forbidden needles anywhere in the serialized form. Anything else —
    including a bare ``[]`` with no entries — is refused so an operator can
    never seed real data by accident.
    """

    entries: Any = None
    if isinstance(document, list):
        entries = document
    elif isinstance(document, dict):
        for key in ("postings", "jobs"):
            if isinstance(document.get(key), list):
                entries = document[key]
                break
    if not isinstance(entries, list) or not entries:
        return False
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("synthetic") is not True:
            return False
        serialized = json.dumps(entry, ensure_ascii=False, sort_keys=True).casefold()
        if any(needle in serialized for needle in _FORBIDDEN_NEEDLES):
            return False
    return True


def parse_seed_document(text: str) -> list[dict[str, Any]]:
    """Validate one seed file's text and return its posting payloads.

    Raises ``ValueError`` with a safe message (never echoing file content)
    when the text is not valid JSON or is not an explicitly synthetic
    document.
    """

    try:
        document = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        raise ValueError("seed file is not valid JSON") from None
    if not _looks_synthetic(document):
        raise ValueError("seed file is not an explicitly synthetic document")
    if isinstance(document, list):
        entries = document
    else:
        entries = document.get("postings", document.get("jobs"))
    return [dict(entry) for entry in entries if isinstance(entry, dict)]


def _seed_files(seed_dir: Path) -> list[Path]:
    if seed_dir.is_symlink() or not seed_dir.is_dir():
        return []
    files = [seed_dir / name for name in _SEED_FILE_NAMES if (seed_dir / name).is_file()]
    return files


def read_seed_postings(seed_dir: Path | None) -> list[JobPosting]:
    """Read and validate every seed file into synthetic ``JobPosting`` values.

    The seed directory is read, never written. Postings are re-owned by the
    demo source so the demo corpus is always identifiable; the original
    seed payload's source attribution is kept in the description of each
    posting by the caller-facing import path. Raises ``ValueError`` when
    the directory is missing, empty, or carries a non-synthetic document.
    """

    if seed_dir is None or seed_dir.is_symlink() or not seed_dir.is_dir():
        raise ValueError("demo seed directory is not available")
    files = _seed_files(seed_dir)
    if not files:
        raise ValueError("demo seed directory contains no seed file")
    postings: list[JobPosting] = []
    for path in files:
        if path.is_symlink():
            raise ValueError("demo seed file must not be a symlink")
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            raise ValueError("demo seed file is unreadable") from None
        for payload in parse_seed_document(text):
            payload = dict(payload)
            payload.pop("synthetic", None)
            payload["source"] = DEMO_SEED_SOURCE
            # The seed is explicit about provenance; a missing attribution
            # is filled with the demo marker instead of inventing a feed.
            if not payload.get("attribution"):
                payload["attribution"] = "Demo synthetic seed"
            moment = payload.get("collected_at") or datetime.now(UTC).isoformat()
            payload.setdefault("collected_at", moment)
            payload.setdefault("first_seen_at", moment)
            payload.setdefault("last_seen_at", moment)
            postings.append(JobPosting.model_validate(payload))
    if not postings:
        raise ValueError("demo seed contains no postings")
    return postings


async def import_seed_postings(
    session: AsyncSession, seed_dir: Path | None
) -> int:
    """Upsert every synthetic seed posting; return how many were imported.

    The import is idempotent: postings deduplicate on their stable key, so
    running it twice never creates a second copy. It writes only to the
    shared ``job_postings`` corpus through the narrow definer function; it
    creates no user, profile, or settings row.
    """

    from app.tables.jobs import upsert_posting

    postings = read_seed_postings(seed_dir)
    for posting in postings:
        await upsert_posting(session, posting)
    return len(postings)


__all__ = [
    "DEMO_DISABLED_DETAIL",
    "DEMO_SEED_SOURCE",
    "blocked_reason",
    "demo_disabled",
    "demo_unavailable",
    "import_seed_postings",
    "is_blocked",
    "is_demo",
    "parse_seed_document",
    "read_seed_postings",
    "require_not_demo",
]
