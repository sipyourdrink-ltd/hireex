"""Remove trait sections that older profile files still hold on disk (review n1).

Every profile write and prompt read already goes through the shared
sanitiser (:mod:`core.profile.traits`), but a profile file written before
that change keeps its ``[psych_traits]`` section or trait keys until the
user saves again. :func:`strip_trait_sections_on_disk` runs once at API
startup and closes that gap:

- it scans the profile store (the global ``config/candidate_profile*.toml``,
  ``config/profiles/*.toml`` and ``users/*/config/candidate_profile*.toml``,
  backups included);
- it rewrites only files that carry a trait section or key, atomically
  (temporary file in the same directory, then :func:`os.replace`), keeping
  the file mode;
- every other line stays byte-for-byte when the trait lines can be removed
  on their own; otherwise the file is re-serialised from the sanitised
  data (comments are then lost);
- it logs counts only, never paths or contents, and never raises.

Running it again is a no-op: files without trait fields are not touched.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from pathlib import Path
import re
import tempfile
import tomllib
from typing import Final

from core.profile.traits import (
    EXCLUDED_PROFILE_KEYS,
    EXCLUDED_PROFILE_SECTIONS,
    sanitize_profile_toml,
    strip_excluded_profile_traits,
)

logger = logging.getLogger(__name__)

_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]

#: Profile store locations, relative to the repository root.
PROFILE_GLOBS: Final[tuple[str, ...]] = (
    "config/candidate_profile*.toml",
    "config/profiles/*.toml",
    "users/*/config/candidate_profile*.toml",
)

_HEADER = re.compile(r"^\s*\[\[?\s*(?P<path>[^\[\]]+?)\s*\]\]?\s*(?:#.*)?$")
_KEY = re.compile(r"^\s*(?P<path>[A-Za-z0-9_\-\"'. ]+?)\s*=")


@dataclass(frozen=True)
class StripReport:
    """Counts from one scan of the profile store."""

    scanned: int = 0
    rewritten: int = 0
    failed: int = 0


def _parts(dotted: str) -> list[str]:
    return [p.strip().strip("\"'").lower() for p in dotted.split(".")]


def _excluded(parts: list[str], *, top_level: bool) -> bool:
    if top_level and parts and parts[0] in EXCLUDED_PROFILE_SECTIONS:
        return True
    return any(p in EXCLUDED_PROFILE_KEYS for p in parts)


def _value_open(rest: str) -> int:
    """Return how many brackets a key's value leaves open on its first line."""
    value = rest.split("=", 1)[1].strip()
    if value.startswith(('"""', "'''")) and value.count(value[:3]) == 1:
        return -1  # multi-line string, closed by the next triple quote
    return value.count("[") - value.count("]")


def _drop_trait_lines(text: str) -> str:
    """Drop trait tables and trait key lines; keep every other line as is."""
    out: list[str] = []
    in_table: list[str] = []
    skip_table = False
    skip_open = 0  # >0: inside a dropped multi-line array; -1: dropped string
    for line in text.splitlines(keepends=True):
        if skip_open:
            if skip_open == -1:
                if '"""' in line or "'''" in line:
                    skip_open = 0
            else:
                skip_open += line.count("[") - line.count("]")
                skip_open = max(skip_open, 0)
            continue
        header = _HEADER.match(line)
        if header:
            in_table = _parts(header.group("path"))
            skip_table = _excluded(in_table, top_level=True)
            if skip_table:
                continue
            out.append(line)
            continue
        if skip_table:
            continue
        key = _KEY.match(line)
        if key:
            parts = _parts(key.group("path"))
            if _excluded(parts, top_level=not in_table):
                skip_open = _value_open(line)
                continue
        out.append(line)
    return "".join(out)


def strip_profile_text(text: str) -> str | None:
    """Return ``text`` without trait fields, or ``None`` when it has none.

    Raises:
        tomllib.TOMLDecodeError: ``text`` is not valid TOML.
    """
    data = tomllib.loads(text)
    cleaned = strip_excluded_profile_traits(data)
    if cleaned == data:
        return None
    candidate = _drop_trait_lines(text)
    try:
        if tomllib.loads(candidate) == cleaned:
            return candidate
    except tomllib.TOMLDecodeError:
        pass
    return sanitize_profile_toml(text)


def _has_trait_lines(text: str) -> bool:
    return _drop_trait_lines(text) != text


def _atomic_write(path: Path, text: str) -> None:
    mode = path.stat().st_mode & 0o777
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".strip-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        Path(tmp).chmod(mode)
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _profile_files(root: Path) -> list[Path]:
    found: set[Path] = set()
    for pattern in PROFILE_GLOBS:
        found.update(
            p for p in root.glob(pattern) if p.is_file() and not p.is_symlink()
        )
    return sorted(found)


def strip_trait_sections_on_disk(root: Path | None = None) -> StripReport:
    """Rewrite profile files under ``root`` that still carry trait fields.

    A file that is not valid TOML is cleaned line by line when it has a
    trait table or key (it cannot get less valid by losing those lines).
    Symlinks are not followed. Never raises; failures are counted.
    """
    base = root or _REPO_ROOT
    scanned = rewritten = failed = 0
    for path in _profile_files(base):
        scanned += 1
        try:
            text = path.read_text(encoding="utf-8")
            try:
                new = strip_profile_text(text)
            except tomllib.TOMLDecodeError:
                new = _drop_trait_lines(text) if _has_trait_lines(text) else None
            if new is None:
                continue
            _atomic_write(path, new)
            rewritten += 1
        except Exception as exc:
            failed += 1
            logger.warning("profile.trait_strip_failed reason=%s", type(exc).__name__)
    report = StripReport(scanned=scanned, rewritten=rewritten, failed=failed)
    logger.info(
        "profile.trait_strip scanned=%d rewritten=%d failed=%d",
        report.scanned,
        report.rewritten,
        report.failed,
    )
    return report


__all__ = [
    "PROFILE_GLOBS",
    "StripReport",
    "strip_profile_text",
    "strip_trait_sections_on_disk",
]
