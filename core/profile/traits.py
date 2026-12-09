"""Psychological and health traits are never kept in a candidate profile.

The product does not collect them. Older profiles may still carry a
``[psych_traits]`` section or keys such as ``adhd`` or
``stress_tolerance``; this module is the one sanitiser that removes them.
Every path that writes a profile file, and every path that turns a
profile into model input, calls it:

- :func:`strip_excluded_profile_traits` cleans a parsed profile mapping
  (typed models call it from their ``before`` validators);
- :func:`sanitize_profile_toml` cleans raw TOML text (the raw editor,
  backups, prompt builders and migration scripts).

This module imports nothing from the rest of the project so that
``core.config`` and the profile schema can both depend on it.
"""

from __future__ import annotations

import tomllib
from typing import Any

#: Top-level profile sections that hold only psychological or health
#: traits. The whole section is dropped (its ``languages`` list, a plain
#: profile fact, is first lifted to the top-level ``languages`` key).
EXCLUDED_PROFILE_SECTIONS: frozenset[str] = frozenset(
    {
        "psych_traits",
        "psychological_traits",
        "mental_health",
        "health",
        "neurodivergence",
    }
)

#: Trait keys dropped wherever they appear in a profile, at any depth
#: (for example ``personality.stress_tolerance`` or a top-level ``adhd``).
EXCLUDED_PROFILE_KEYS: frozenset[str] = frozenset(
    {
        "adhd",
        "autism",
        "neurodivergent",
        "stress_sensitivity",
        "stress_tolerance",
        "overwhelmed_by",
        "triggers",
        "mental_health",
        "health_conditions",
        "medical_conditions",
        "diagnoses",
        "medications",
    }
)


def _strip_keys(value: Any) -> Any:
    """Drop :data:`EXCLUDED_PROFILE_KEYS` from nested dicts and lists."""
    if isinstance(value, dict):
        return {
            k: _strip_keys(v)
            for k, v in value.items()
            if not (isinstance(k, str) and k.lower() in EXCLUDED_PROFILE_KEYS)
        }
    if isinstance(value, list):
        return [_strip_keys(item) for item in value]
    return value


def strip_excluded_profile_traits(data: Any) -> Any:
    """Return ``data`` without psychological or health trait fields.

    A ``languages`` list inside a legacy ``[psych_traits]`` section is
    lifted to the top-level ``languages`` key when that key is empty;
    every other entry of an excluded section is dropped, and so is every
    excluded key at any depth. The input is not mutated. Non-dict input
    is returned unchanged.
    """
    if not isinstance(data, dict):
        return data
    cleaned = dict(data)
    for section in sorted(EXCLUDED_PROFILE_SECTIONS):
        legacy = cleaned.pop(section, None)
        if (
            isinstance(legacy, dict)
            and legacy.get("languages")
            and not cleaned.get("languages")
        ):
            cleaned["languages"] = legacy["languages"]
    return _strip_keys(cleaned)


def has_excluded_profile_traits(data: Any) -> bool:
    """Return ``True`` when ``data`` carries any excluded section or key."""
    return strip_excluded_profile_traits(data) != data


def sanitize_profile_toml(text: str, *, preserve_layout: bool = True) -> str:
    """Return profile TOML ``text`` without trait sections or keys.

    Args:
        text: Raw TOML text of a candidate profile.
        preserve_layout: When ``True`` and ``text`` carries no trait
            field, ``text`` is returned byte-for-byte so comments and
            ordering survive a save. When ``False`` the result is always
            re-serialised from the parsed data (comments dropped); use
            this for model input.

    Raises:
        tomllib.TOMLDecodeError: ``text`` is not valid TOML. Callers must
            not fall back to the raw text on a path that feeds a model.
    """
    data = tomllib.loads(text)
    cleaned = strip_excluded_profile_traits(data)
    if preserve_layout and cleaned == data:
        return text
    import tomli_w

    return tomli_w.dumps(cleaned)


__all__ = (
    "EXCLUDED_PROFILE_KEYS",
    "EXCLUDED_PROFILE_SECTIONS",
    "has_excluded_profile_traits",
    "sanitize_profile_toml",
    "strip_excluded_profile_traits",
)
