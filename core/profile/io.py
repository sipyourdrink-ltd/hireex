"""IO helpers for :class:`core.profile.schema.CandidateProfile`.

Three sync entry points, all pure (no global state):

- :func:`load_profile` reads the canonical TOML from disk and validates.
- :func:`dumps` serialises a :class:`CandidateProfile` to TOML / YAML / JSON.
- :func:`loads` parses + validates from text in TOML / YAML / JSON.

Optional dependencies (``tomli_w`` for TOML serialisation, ``PyYAML`` for
YAML) are imported lazily and surfaced as ``HTTPException`` 500s with a
clear install hint so the visual editor can surface actionable errors.
"""

from __future__ import annotations

import json
from pathlib import Path
import tomllib
from typing import Final, Literal

from fastapi import HTTPException

from core.profile.schema import CandidateProfile
from core.profile.traits import strip_excluded_profile_traits

ProfileFormat = Literal["toml", "yaml", "json"]

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
DEFAULT_PROFILE_PATH: Final[Path] = _REPO_ROOT / "config" / "candidate_profile.toml"


def load_profile(path: Path = DEFAULT_PROFILE_PATH) -> CandidateProfile:
    """Read TOML from ``path`` and return a validated :class:`CandidateProfile`.

    Args:
        path: Path to the TOML file. Defaults to
            ``config/candidate_profile.toml`` at the repo root.

    Returns:
        Validated :class:`CandidateProfile`. Missing file yields an empty
        (all-defaults) profile so the visual editor can bootstrap a blank
        config.
    """
    if not path.exists():
        return CandidateProfile()
    with path.open("rb") as fh:
        raw = tomllib.load(fh)
    return CandidateProfile.model_validate(strip_excluded_profile_traits(raw))


def _require_tomli_w() -> ModuleType:  # noqa: F821 - forward ref for mypy
    """Import ``tomli_w`` lazily; raise 500 with install hint if missing."""
    try:
        import tomli_w  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - exercised via dep gate
        raise HTTPException(
            status_code=500,
            detail=(
                "tomli_w is not installed; TOML serialisation is unavailable. "
                "Add 'tomli_w>=1.0.0' to pyproject.toml [project].dependencies "
                "and reinstall."
            ),
        ) from exc
    return tomli_w


def _require_yaml() -> ModuleType:  # noqa: F821 - forward ref for mypy
    """Import ``yaml`` lazily; raise 500 with install hint if missing."""
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - exercised via dep gate
        raise HTTPException(
            status_code=500,
            detail=(
                "PyYAML is not installed; YAML serialisation is unavailable. "
                "Add 'pyyaml>=6.0' to pyproject.toml [project].dependencies "
                "and reinstall."
            ),
        ) from exc
    return yaml


def dumps(profile: CandidateProfile, fmt: ProfileFormat) -> str:
    """Serialise ``profile`` to ``fmt`` text.

    Args:
        profile: The validated profile to serialise.
        fmt: One of ``'toml'``, ``'yaml'``, ``'json'``.

    Returns:
        Serialised profile as a ``str``.

    Raises:
        HTTPException: 400 when ``fmt`` is unsupported, or 500 when the
            optional dependency for the chosen format is not installed.
    """
    # Every typed write (settings editor, import, auto-profile commit,
    # onboarding finalize) serialises through here: strip trait fields
    # even if they reached the model without validation.
    raw_payload = profile.model_dump(mode="json")
    payload = strip_excluded_profile_traits(raw_payload)

    if fmt == "json":
        if payload == raw_payload:
            return profile.model_dump_json(indent=2)
        return json.dumps(payload, indent=2, ensure_ascii=False)

    if fmt == "toml":
        tomli_w = _require_tomli_w()
        return tomli_w.dumps(_strip_none(payload))

    if fmt == "yaml":
        yaml = _require_yaml()
        return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)

    raise HTTPException(status_code=400, detail=f"unsupported format: {fmt!r}")


def loads(text: str, fmt: ProfileFormat) -> CandidateProfile:
    """Parse + validate ``text`` as a :class:`CandidateProfile`.

    Args:
        text: Raw text of the profile in the chosen format.
        fmt: One of ``'toml'``, ``'yaml'``, ``'json'``.

    Returns:
        Validated :class:`CandidateProfile`.

    Raises:
        HTTPException: 400 on parse / validation failure or unsupported
            format, 500 when the optional dependency for the chosen
            format is not installed.
    """
    if fmt == "toml":
        try:
            raw = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"invalid TOML: {exc}") from exc
    elif fmt == "yaml":
        yaml = _require_yaml()
        try:
            raw = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:  # type: ignore[attr-defined]
            raise HTTPException(status_code=400, detail=f"invalid YAML: {exc}") from exc
    elif fmt == "json":
        try:
            raw = json.loads(text) if text.strip() else {}
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"invalid JSON: {exc}") from exc
    else:
        raise HTTPException(status_code=400, detail=f"unsupported format: {fmt!r}")

    try:
        return CandidateProfile.model_validate(strip_excluded_profile_traits(raw))
    except Exception as exc:  # pydantic.ValidationError and friends
        raise HTTPException(status_code=400, detail=f"invalid profile: {exc}") from exc


def _strip_none(value: object) -> object:
    """Drop ``None`` entries recursively.

    ``tomli_w.dumps`` rejects ``None`` (TOML has no null), while
    :meth:`BaseModel.model_dump` happily emits them for ``Optional`` fields.
    We strip them here so TOML round-trips cleanly without forcing every
    optional field to default to a sentinel.
    """
    if isinstance(value, dict):
        return {k: _strip_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_strip_none(item) for item in value if item is not None]
    return value
