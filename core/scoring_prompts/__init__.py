"""Layered prompt resolution for the scoring pipeline (T-506).

The resolver stitches three layers — base prompt, archetype focus, and
user overrides — into a single string passed to the scorer. If both
archetype and overrides are absent, the legacy monolithic
``prompts/filter_job.md`` is returned verbatim so existing setups are
unaffected (back-compat contract; see T-506 acceptance).
"""

from __future__ import annotations

from core.scoring_prompts.resolver import (
    ARCHETYPES,
    ArchetypeSlug,
    build_scoring_prompt,
    load_user_overrides,
    overrides_hash,
)

__all__ = [
    "ARCHETYPES",
    "ArchetypeSlug",
    "build_scoring_prompt",
    "load_user_overrides",
    "overrides_hash",
]
