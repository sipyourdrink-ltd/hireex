"""Scoring-prompt layering for T-506.

Three layers:

1. ``prompts/filter_job_base.md`` — ships with the app, shared across
   archetypes.
2. ``prompts/archetypes/<slug>.md`` — one per archetype; authored by
   hand, ≤ 2500 tokens each.
3. ``prompts/user/overrides.md`` — user-editable; written from Settings.

:func:`build_scoring_prompt` returns a single string with layer-specific
section headers (``## Archetype focus``, ``## User overrides``).

Critical back-compat invariant (T-506 acceptance):
    If ``archetype is None`` and ``user_overrides`` is ``None`` **or**
    empty after stripping whitespace, the resolver returns the
    **legacy** ``prompts/filter_job.md`` *verbatim* (no layering). This
    keeps every pre-wizard scoring call identical to what it was before
    the ticket landed.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from typing import Final, Literal

log = logging.getLogger(__name__)

# Archetype slugs available for selection in the wizard + settings.
# "custom" in the wizard UI maps to ``None`` on the backend — it means
# "no archetype focus layer".
ArchetypeSlug = Literal[
    "ai_engineer",
    "devops",
    "backend",
    "sysadmin",
    "data_engineer",
    "frontend",
]

ARCHETYPES: Final[tuple[ArchetypeSlug, ...]] = (
    "ai_engineer",
    "devops",
    "backend",
    "sysadmin",
    "data_engineer",
    "frontend",
)

# Repo root: ``core/prompts/resolver.py`` → parents[2].
_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_PROMPTS_DIR: Final[Path] = _REPO_ROOT / "prompts"

# Legacy (back-compat) + new base paths.
_LEGACY_FILTER_JOB: Final[Path] = _PROMPTS_DIR / "filter_job.md"
_FILTER_BASE: Final[Path] = _PROMPTS_DIR / "filter_job_base.md"
_FILTER_EXAMPLE: Final[Path] = _PROMPTS_DIR / "filter_job.example.md"

# User overrides live outside the shipped prompts so they can be edited
# freely without colliding with git-tracked content.
_USER_OVERRIDES: Final[Path] = _PROMPTS_DIR / "user" / "overrides.md"


def _read_if_exists(path: Path) -> str:
    """Return the file content or an empty string if the file is absent."""
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")


def _valid_archetype(archetype: str | None) -> ArchetypeSlug | None:
    """Return the slug if it is a known archetype, else ``None``.

    Anything the caller passes that is not in :data:`ARCHETYPES` is
    treated as "no archetype" (logged at debug) so that a typo in the
    settings file or a renamed archetype in a future release never
    blocks scoring.
    """
    if archetype is None:
        return None
    for slug in ARCHETYPES:
        if slug == archetype:
            return slug
    log.debug("unknown_archetype_slug slug=%s — falling back to none", archetype)
    return None


def _load_base_prompt() -> str:
    """Load the base filter prompt, preferring the new layered file.

    Resolution order:
    1. ``prompts/filter_job_base.md`` — ships with app (T-506).
    2. ``prompts/filter_job.md``      — user-local legacy file.
    3. ``prompts/filter_job.example.md`` — committed example fallback.
    """
    for candidate in (_FILTER_BASE, _LEGACY_FILTER_JOB, _FILTER_EXAMPLE):
        text = _read_if_exists(candidate)
        if text:
            return text
    raise FileNotFoundError(
        "no filter prompt found; expected one of "
        "prompts/filter_job_base.md, prompts/filter_job.md, "
        "prompts/filter_job.example.md",
    )


def build_scoring_prompt(
    archetype: str | None,
    user_overrides: str | None,
) -> str:
    """Compose the final scoring prompt from the three layers.

    Back-compat: if ``archetype`` is ``None`` (or unknown) **and**
    ``user_overrides`` is ``None`` or blank, return the legacy monolithic
    ``prompts/filter_job.md`` verbatim. Falls back to ``filter_job_base.md``
    (then ``.example.md``) if the legacy file is absent. The golden test
    ``tests/unit/test_prompt_resolver.py::test_legacy_verbatim`` locks
    this contract in place.

    Args:
        archetype: Archetype slug (see :data:`ARCHETYPES`) or ``None``.
        user_overrides: User-authored override text, or ``None``.

    Returns:
        The final scoring-prompt string, ready to pass to the LLM.
    """
    slug = _valid_archetype(archetype)
    overrides = (user_overrides or "").strip()

    # Back-compat path: prefer the legacy filter_job.md verbatim so the
    # author's pre-wizard scoring behaviour is byte-identical.
    if slug is None and not overrides:
        legacy = _read_if_exists(_LEGACY_FILTER_JOB)
        if legacy:
            return legacy
        # Legacy file absent (fresh install) — fall back to the shipped
        # base so scoring still has a valid prompt.
        return _load_base_prompt()

    base = _load_base_prompt()
    sections: list[str] = [base]

    if slug is not None:
        archetype_path = _PROMPTS_DIR / "archetypes" / f"{slug}.md"
        archetype_text = _read_if_exists(archetype_path).strip()
        if archetype_text:
            sections.append(f"## Archetype focus\n\n{archetype_text}")
        else:
            log.warning(
                "archetype_prompt_missing slug=%s path=%s",
                slug,
                archetype_path,
            )

    if overrides:
        sections.append(f"## User overrides\n\n{overrides}")

    return "\n\n".join(sections)


def load_user_overrides() -> str:
    """Return the contents of ``prompts/user/overrides.md``, or ``''``.

    Used by both the resolver and the ``/settings/overrides`` endpoint;
    keeping the path resolution in one place means a rename lands in a
    single edit.
    """
    return _read_if_exists(_USER_OVERRIDES)


def overrides_hash(overrides: str | None) -> str:
    """Return a short stable hash for reproducibility / probe logging.

    Used by the scorer to record *which* overrides were active for a
    given run without logging the overrides themselves (privacy +
    log-size). An empty / absent override string always hashes to
    ``"none"`` so the probe reader can tell "no overrides" from "some
    overrides" at a glance.
    """
    if not overrides or not overrides.strip():
        return "none"
    digest = hashlib.sha256(overrides.strip().encode("utf-8")).hexdigest()
    return digest[:16]
