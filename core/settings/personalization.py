"""Personalization status for the five per-user config + prompt files (T-508).

Single source of truth behind ``GET /settings/personalization``. Walks
each of the five per-user files against its shipped ``.example``
counterpart and returns a per-file classification plus a summary
status the pill, strip, and onboarding gate all read.

The rule is deliberately file-state only — no separate flag. Any
``user_settings.json.onboarded`` field from a pre-T-508 install is
ignored; the on-disk files are the truth.

MT-91: live files are per-user (under ``users/{user_id}/...``); shipped
``.example`` files stay shared under the repo root. UserA's commit can
no longer overwrite UserB's profile because each user gets their own
disk slot.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import logging
from pathlib import Path
import tomllib
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)

# Discriminator for the five per-user files. Order is load-bearing: the
# pill, strip, and wizard expect the list in this exact sequence.
FileKey = Literal[
    "candidate_profile",
    "score_prompt",
    "filter_prompt",
    "search_queries",
    "ats_companies",
]

FILE_KEYS: Final[tuple[FileKey, ...]] = (
    "candidate_profile",
    "score_prompt",
    "filter_prompt",
    "search_queries",
    "ats_companies",
)

FileStatusLiteral = Literal["personalized", "stub", "missing"]
SummaryStatus = Literal["personalized", "partial", "default"]


@dataclass(frozen=True)
class _FileSpec:
    """Static metadata for one tracked file."""

    key: FileKey
    label: str
    rel_path: str
    rel_example_path: str


# Source of truth for file paths; keeps the classification pure against
# a repo-root argument (easy to unit-test with a tmp_path).
_SPECS: Final[tuple[_FileSpec, ...]] = (
    _FileSpec(
        key="candidate_profile",
        label="Candidate profile",
        rel_path="config/candidate_profile.toml",
        rel_example_path="config/candidate_profile.example.toml",
    ),
    _FileSpec(
        key="score_prompt",
        label="Scoring prompt",
        rel_path="prompts/score_job.md",
        rel_example_path="prompts/score_job.example.md",
    ),
    _FileSpec(
        key="filter_prompt",
        label="Filter prompt",
        rel_path="prompts/filter_job.md",
        rel_example_path="prompts/filter_job.example.md",
    ),
    _FileSpec(
        key="search_queries",
        label="Search queries",
        rel_path="config/search_queries.toml",
        rel_example_path="config/search_queries.example.toml",
    ),
    _FileSpec(
        key="ats_companies",
        label="ATS companies",
        rel_path="config/ats_companies.toml",
        rel_example_path="config/ats_companies.example.toml",
    ),
)


@dataclass(frozen=True)
class FileStatus:
    """Status of one per-user file."""

    key: FileKey
    label: str
    path: Path
    example_path: Path
    status: FileStatusLiteral
    size: int
    example_size: int
    last_modified: datetime | None


class FileStatusModel(BaseModel):
    """Pydantic wire-model for :class:`FileStatus`."""

    key: str = Field(description="Stable file identifier")
    label: str = Field(description="Human-readable label for the UI")
    path: str = Field(description="Absolute path to the live file")
    example_path: str = Field(description="Absolute path to the shipped example")
    status: FileStatusLiteral = Field(
        description="personalized | stub | missing",
    )
    size: int = Field(description="Byte size of the live file (0 if absent)")
    example_size: int = Field(description="Byte size of the .example counterpart")
    last_modified: datetime | None = Field(
        default=None,
        description="mtime of the live file (UTC) or null when absent",
    )


class PersonalizationSummary(BaseModel):
    """Aggregate status over the five files."""

    status: SummaryStatus = Field(
        description="personalized (all 5) | partial (mix) | default (none)",
    )
    personalized_count: int = Field(description="Count of personalized files")
    total: int = Field(default=len(FILE_KEYS), description="Total tracked files")


class PersonalizationResponse(BaseModel):
    """Wire shape returned by ``GET /settings/personalization``."""

    summary: PersonalizationSummary
    files: list[FileStatusModel] = Field(default_factory=list)
    role_headline: str = Field(
        default="—",
        description="Short positioning label derived from candidate_profile.toml",
    )
    generated_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))
    cached: bool = Field(default=False)
    # Explicit user opt-out of the wizard (set by POST /settings/personalization/skip).
    # The gate treats this identically to having personalized files — no redirect.
    skipped_onboarding: bool = Field(default=False)
    # MT-367: parallel-bypass signal. True when the user has materialized
    # data in the DB (≥1 ``job_scores`` row OR a non-NULL
    # ``profile_embedding``) even though the on-disk per-user files are
    # still default. The gate ORs this into its bypass condition so
    # SQL-imported / admin-hydrated / partner-merged accounts don't get
    # punted into the onboarding surface.
    has_user_data: bool = Field(default=False)


def user_files_root(repo_root: Path, user_id: UUID | str) -> Path:
    """Return ``{repo_root}/users/{user_id}`` — the per-user file root.

    MT-91: every live ``candidate_profile.toml`` / ``score_prompt.md`` /
    ``filter_prompt.md`` / ``search_queries.toml`` / ``ats_companies.toml``
    is namespaced under this prefix so userA's commit can never overwrite
    userB's file. The ``.example`` counterparts stay shared under the
    repo root (read-only, identical for every user).
    """
    return repo_root / "users" / str(user_id)


def _read_size(path: Path) -> int:
    """Return file size in bytes, or 0 when the file does not exist."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _read_mtime(path: Path) -> datetime | None:
    """Return the file's last-modified time (UTC) or ``None`` when absent."""
    try:
        stat = path.stat()
    except OSError:
        return None
    return datetime.fromtimestamp(stat.st_mtime, tz=UTC)


def _classify_one(path: Path, example: Path) -> FileStatusLiteral:
    """Classify one file against its shipped ``.example`` counterpart.

    Rule (matches the ticket exactly):
        missing            → "missing"
        size == 0          → "stub"
        example missing    → "personalized"  (best-effort; log warning)
        bytes == example   → "stub"
        otherwise          → "personalized"
    """
    if not path.exists():
        return "missing"
    size = _read_size(path)
    if size == 0:
        return "stub"
    if not example.exists():
        log.warning(
            "personalization_example_missing live=%s example=%s — "
            "defaulting to personalized (best-effort)",
            path,
            example,
        )
        return "personalized"
    example_size = _read_size(example)
    if size != example_size:
        return "personalized"
    try:
        live_bytes = path.read_bytes()
        example_bytes = example.read_bytes()
    except OSError as err:
        log.warning(
            "personalization_read_failed live=%s err=%s — assuming personalized",
            path,
            err,
        )
        return "personalized"
    return "stub" if live_bytes == example_bytes else "personalized"


def classify_files(
    repo_root: Path,
    user_id: UUID | str | None = None,
) -> list[FileStatus]:
    """Walk the five tracked files for ``user_id`` and classify each.

    Args:
        repo_root: Filesystem path to the project root; ``.example``
            counterparts are joined against it.
        user_id: When set, live files are read from
            ``{repo_root}/users/{user_id}/...`` (MT-91). ``None`` falls
            back to the legacy global paths — for back-compat with
            tests + pre-MT-91 callers; production routes always pass
            the actor's id.

    Returns:
        List of :class:`FileStatus`, one per tracked key, in the order
        defined by :data:`FILE_KEYS`.
    """
    live_root = (
        user_files_root(repo_root, user_id) if user_id is not None else repo_root
    )
    results: list[FileStatus] = []
    for spec in _SPECS:
        path = live_root / spec.rel_path
        example = repo_root / spec.rel_example_path
        status = _classify_one(path, example)
        results.append(
            FileStatus(
                key=spec.key,
                label=spec.label,
                path=path,
                example_path=example,
                status=status,
                size=_read_size(path),
                example_size=_read_size(example),
                last_modified=_read_mtime(path),
            ),
        )
    return results


def summarise(files: list[FileStatus]) -> PersonalizationSummary:
    """Roll the per-file statuses into a single summary status.

    Rule:
        all personalized       → "personalized"
        all stub|missing       → "default"
        anything mixed         → "partial"
    """
    personalized = sum(1 for f in files if f.status == "personalized")
    total = len(files)
    if personalized == 0:
        return PersonalizationSummary(
            status="default",
            personalized_count=0,
            total=total,
        )
    if personalized == total:
        return PersonalizationSummary(
            status="personalized",
            personalized_count=total,
            total=total,
        )
    return PersonalizationSummary(
        status="partial",
        personalized_count=personalized,
        total=total,
    )


def role_headline(files: list[FileStatus]) -> str:
    """Build a short positioning label from ``candidate_profile.toml``.

    The label is the first non-empty ``role_titles`` entry (falling back
    to ``target_roles`` for back-compat with the existing schema),
    optionally appended with `` · <seniority>`` when the profile
    carries a scalar ``seniority`` field.

    Returns ``"—"`` on any parse failure, missing file, or empty titles.
    Errors are logged; callers must NOT propagate the exception so the
    endpoint still returns 200.
    """
    candidate = next(
        (f for f in files if f.key == "candidate_profile"),
        None,
    )
    if candidate is None or candidate.status != "personalized":
        return "—"
    try:
        data = tomllib.loads(candidate.path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as err:
        log.warning(
            "role_headline_parse_failed path=%s err=%s",
            candidate.path,
            err,
        )
        return "—"

    # Schema places role titles under ``[candidateProfile]`` — prefer
    # ``role_titles`` (T-508 spec) then fall back to ``target_roles``
    # for the existing CandidateProfile shape.
    section = data.get("candidateProfile") or data.get("candidate_profile") or {}
    titles = (
        section.get("role_titles")
        or section.get("target_roles")
        or data.get("role_titles")
        or data.get("target_roles")
        or []
    )
    title = _first_non_empty_str(titles)
    if not title:
        return "—"

    seniority = section.get("seniority") or data.get("seniority") or ""
    if isinstance(seniority, str) and seniority.strip():
        return f"{title} · {seniority.strip()}"
    return title


def _first_non_empty_str(values: object) -> str:
    """Return the first non-blank string in ``values``, or an empty string."""
    if not isinstance(values, list):
        return ""
    for entry in values:
        if isinstance(entry, str) and entry.strip():
            return entry.strip()
    return ""


def build_response(
    repo_root: Path,
    *,
    user_id: UUID | str | None = None,
    skipped_onboarding: bool = False,
    has_user_data: bool = False,
) -> PersonalizationResponse:
    """Compose the full :class:`PersonalizationResponse` for the endpoint.

    Args:
        repo_root: Filesystem root; ``.example`` counterparts join here.
        user_id: When set, live files are read from
            ``{repo_root}/users/{user_id}/...`` (MT-91). ``None`` keeps
            the legacy global paths for back-compat.
        skipped_onboarding: Whether the user has explicitly dismissed the
            wizard via ``POST /settings/personalization/skip``. Forwarded
            verbatim; the gate treats it identically to having personalized
            files (no redirect).
        has_user_data: MT-367 — true when the user has materialized data
            in the DB (≥1 ``job_scores`` row OR non-NULL ``profile_embedding``)
            even when on-disk files are still default. Lets the gate stand
            down for SQL-imported / admin-hydrated accounts.
    """
    files = classify_files(repo_root, user_id=user_id)
    summary = summarise(files)
    headline = role_headline(files)
    file_models = [
        FileStatusModel(
            key=f.key,
            label=f.label,
            path=str(f.path),
            example_path=str(f.example_path),
            status=f.status,
            size=f.size,
            example_size=f.example_size,
            last_modified=f.last_modified,
        )
        for f in files
    ]
    return PersonalizationResponse(
        summary=summary,
        files=file_models,
        role_headline=headline,
        skipped_onboarding=skipped_onboarding,
        has_user_data=has_user_data,
    )


# Re-exports deliberately not including ``_classify_one``; callers who
# need per-file classification should use :func:`classify_files`.
__all__ = [
    "FILE_KEYS",
    "FileKey",
    "FileStatus",
    "FileStatusLiteral",
    "FileStatusModel",
    "PersonalizationResponse",
    "PersonalizationSummary",
    "SummaryStatus",
    "build_response",
    "classify_files",
    "role_headline",
    "summarise",
    "user_files_root",
]
