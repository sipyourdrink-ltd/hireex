"""Demo-mode safety: blocked surfaces and the synthetic seed import.

Demo mode is an in-app enforcement layer on top of the deployment-level
refusal in ``scripts/deploy_hireex.py`` (which rejects provider/billing/mail
credentials in the demo env file). Nothing here reads the process
environment: every decision is keyed on the validated ``Settings`` value
``demo_mode``, which defaults to ``False``. When it is off, every helper in
this module is a no-op and the application behaves exactly as before.

In demo mode the following are disabled because they would configure a
provider, make a remote model/source/billing call, change or delete user
account data, or perform a destructive administrative operation:

* provider/model configuration and tests (``/api/llm`` writes, model tests
  and recommendations, scoring, CV/profile extraction that calls a model);
* remote source fetching (discovery execution, ingest, agent collection);
* billing (checkout, portal, top-up, referral redemption, webhooks, and
  admin plan configuration);
* account and data destruction (privacy deletion, admin user state changes
  and purges, session revocation, maintenance purges);
* passwordless remote login (magic-link request/consume, invitation
  acceptance) and profile/CV writes that would install real user data.

Read-only demo surfaces keep working: public postings list/detail/facets,
stats, settings and profile reads, billing status/pricing reads, health
and setup status. The only write the demo performs on its own is the
explicit synthetic seed import (:func:`import_seed_postings`), which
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

# Exact path + method pairs that are always disabled in demo mode, whatever
# the caller asks for. Reads that stay allowed are deliberately absent.
# The middleware in ``app.main`` rejects these before any handler runs, so
# the check cannot be bypassed by a route forgetting its own guard.
_BLOCKED: frozenset[tuple[str, str]] = frozenset(
    {
        # Provider / model configuration and remote model calls. The
        # ``POST /api/jobs/{job_id}/posting-fields`` route is also blocked
        # at the handler level: a configured model may enrich posting
        # fields even though the deterministic extraction is local.
        ("PUT", "/api/llm/settings"),
        ("POST", "/api/llm/test"),
        ("GET", "/api/llm/recommend"),
        ("POST", "/api/llm/local/pull"),
        ("POST", "/api/jobs/score"),
        ("POST", "/api/jobs/{job_id}/score"),
        ("POST", "/api/jobs/{job_id}/posting-fields"),
        ("PUT", "/api/jobs/{job_id}/posting-fields/overrides"),
        ("DELETE", "/api/jobs/{job_id}/posting-fields/overrides"),
        ("POST", "/api/profile/import/extract"),
        ("POST", "/api/onboarding/extract"),
        # Source collection / remote fetching (discovery execution + ingest).
        # Pausing/stopping a run is not blocked: it only ever reduces work.
        ("POST", "/api/discovery/runs"),
        ("POST", "/api/discovery/runs/{run_id}/execute"),
        ("POST", "/api/discovery/runs/{run_id}/resume"),
        ("DELETE", "/api/discovery/schedule"),
        ("PUT", "/api/discovery/schedule"),
        ("POST", "/api/ingest/run"),
        ("POST", "/api/ingest/airtable-csv"),
        # Agent-triggered remote collection / model calls.
        ("POST", "/api/agent/signals/collect"),
        ("POST", "/api/agent/signals/consume"),
        ("POST", "/api/agent/queries"),
        ("POST", "/api/agent/queries/{query_id}/fire"),
        ("POST", "/api/agent/probes/resolve"),
        ("POST", "/api/agent/hunts"),
        ("POST", "/api/agent/hunts/{run_id}/results"),
        ("POST", "/api/agent/companies"),
        ("DELETE", "/api/agent/companies/{company_id}"),
        # Billing writes and plan configuration.
        ("POST", "/api/billing/checkout"),
        ("POST", "/api/billing/portal"),
        ("POST", "/api/billing/topup"),
        ("POST", "/api/billing/referrals/redeem"),
        ("POST", "/api/billing/webhook"),
        ("PUT", "/api/admin/billing/plans"),
        ("POST", "/api/admin/billing/plans"),
        # Account / data destruction and destructive admin operations.
        ("DELETE", "/api/privacy/account"),
        ("POST", "/api/admin/users/{user_id}/purge"),
        ("POST", "/api/admin/users/{user_id}/state"),
        ("POST", "/api/admin/sessions/{session_id}/revoke"),
        ("POST", "/api/admin/users/{user_id}/sessions/revoke"),
        ("POST", "/api/admin/invitations"),
        ("POST", "/api/admin/discovery/runs/{run_id}/stop"),
        ("POST", "/api/operator/maintenance/run"),
        # Passwordless remote login (no mail transport in the demo).
        ("POST", "/api/auth/magic-link/request"),
        ("POST", "/api/auth/magic-link/consume"),
        ("POST", "/api/auth/invitations/accept"),
        # Real profile / CV writes (no real CV in the demo). Notification
        # email preferences are also disabled: the demo configures no mail.
        ("PUT", "/api/settings/profile"),
        ("POST", "/api/settings/profile/import"),
        ("POST", "/api/profile"),
        ("POST", "/api/profile/import/commit"),
        ("POST", "/api/onboarding/commit"),
        ("POST", "/api/onboarding/reset"),
        ("DELETE", "/api/settings/profile/backup"),
        ("PUT", "/api/settings/profile/backup"),
        ("PUT", "/api/notifications/settings"),
        # Discovery runs and posting-field overrides in the Settings write
        # surface: enabling a source or the auto pipeline would trigger
        # remote collection, so the whole settings write is read-only.
        ("PUT", "/api/settings"),
    }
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


def _path_matches(template: str, path: str) -> bool:
    """Match a request path against a route template with ``{id}`` segments."""

    if template == path:
        return True
    template_parts = template.strip("/").split("/")
    path_parts = path.strip("/").split("/")
    if len(template_parts) != len(path_parts):
        return False
    for template_part, path_part in zip(template_parts, path_parts, strict=True):
        if template_part.startswith("{") and template_part.endswith("}"):
            if not path_part:
                return False
        elif template_part != path_part:
            return False
    return True


def blocked_reason(method: str, path: str) -> str | None:
    """Return the refusal detail when ``method path`` is blocked in demo mode."""

    for blocked_method, template in _BLOCKED:
        if blocked_method == method and _path_matches(template, path):
            return DEMO_DISABLED_DETAIL
    return None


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
    creates no user, profile, billing, or settings row.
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
