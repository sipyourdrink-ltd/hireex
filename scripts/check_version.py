#!/usr/bin/env python3
"""Check the application version against the release numbering rule.

The rule is in docs/versioning.md. A release number is ``0.`` followed by zero
or more nines and one digit from 1 to 9, so the sequence runs
0.1 .. 0.9, 0.91 .. 0.99, 0.991 .. and never reaches 1. The technical version
adds a patch segment (``0.91.0``) and a git tag adds ``v`` (``v0.91.0``).

Usage:
    python3 scripts/check_version.py
    python3 scripts/check_version.py --tag v0.91.0
    git tag --list | python3 scripts/check_version.py --tag v0.91.0 --existing-tags -

Without arguments it checks that pyproject.toml and web/package.json hold the
same release and that it follows the rule. ``--tag`` also checks a git tag
against them. ``--existing-tags`` reads tag names (``-`` for stdin) and checks
that the tag is the next step after the highest one that follows the rule.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

_NUMBER = r"0\.(?P<minor>9*[1-9])\.(?P<patch>0|[1-9][0-9]*)"
_FORMS = {
    # PEP 440 normal form, as written in pyproject.toml.
    "python": re.compile(rf"{_NUMBER}(?:rc(?P<rc>[1-9][0-9]*))?"),
    # Semantic Versioning form, as written in web/package.json.
    "npm": re.compile(rf"{_NUMBER}(?:-rc\.(?P<rc>[1-9][0-9]*))?"),
    # Git tag, image tag and HIREEX_VERSION.
    "tag": re.compile(rf"v{_NUMBER}(?:-rc\.(?P<rc>[1-9][0-9]*))?"),
}
_EXAMPLES = {"python": "0.91.0", "npm": "0.91.0", "tag": "v0.91.0"}


@dataclass(frozen=True)
class Release:
    """One release: its number, patch segment and optional candidate number."""

    minor: str
    patch: int
    candidate: int | None = None

    @property
    def number(self) -> str:
        """The release number as written in release notes, for example ``0.91``."""
        return f"0.{self.minor}"

    @property
    def position(self) -> int:
        """Place of the release number in the sequence: 0.1 is 1, 0.91 is 10."""
        return 9 * (len(self.minor) - 1) + int(self.minor[-1])

    @property
    def sort_key(self) -> tuple[int, int, int, int]:
        final = 1 if self.candidate is None else 0
        return (self.position, self.patch, final, self.candidate or 0)

    def __str__(self) -> str:
        suffix = "" if self.candidate is None else f"-rc.{self.candidate}"
        return f"{self.number}.{self.patch}{suffix}"


def parse(text: str, form: str) -> Release:
    """Parse ``text`` written in one of the three forms; raise ValueError otherwise."""
    match = _FORMS[form].fullmatch(text)
    if match is None:
        raise ValueError(
            f"{text!r} does not follow the release numbering rule "
            f"(expected a value like {_EXAMPLES[form]}; see docs/versioning.md)"
        )
    candidate = match.group("rc")
    return Release(
        minor=match.group("minor"),
        patch=int(match.group("patch")),
        candidate=int(candidate) if candidate else None,
    )


def next_minor(minor: str) -> str:
    """The digits of the release number that follows ``0.<minor>``."""
    last = int(minor[-1])
    return minor + "1" if last == 9 else minor[:-1] + str(last + 1)


def step_error(previous: Release, new: Release) -> str | None:
    """Return why ``new`` may not follow ``previous``, or None when it may."""
    if new.sort_key <= previous.sort_key:
        return f"{new} is not after {previous}"
    if new.minor == previous.minor:
        if new.patch in (previous.patch, previous.patch + 1):
            return None
        return f"{new} skips a patch after {previous}"
    if new.minor == next_minor(previous.minor) and new.patch == 0:
        return None
    return (
        f"{new} is not the next step after {previous}: "
        f"expected {previous.number}.{previous.patch + 1} or 0.{next_minor(previous.minor)}.0"
    )


def highest(tags: list[str], exclude: str) -> Release | None:
    """The highest tag that follows the rule, ignoring ``exclude`` and other names."""
    found: list[Release] = []
    for name in tags:
        if name == exclude:
            continue
        try:
            found.append(parse(name, "tag"))
        except ValueError:
            continue
    return max(found, key=lambda release: release.sort_key, default=None)


def file_versions(root: Path) -> dict[str, tuple[str, str]]:
    """Version strings from the project files, keyed by path, with their form."""
    with (root / "pyproject.toml").open("rb") as handle:
        python_version = str(tomllib.load(handle)["project"]["version"])
    package = json.loads((root / "web" / "package.json").read_text(encoding="utf-8"))
    return {
        "pyproject.toml": (python_version, "python"),
        "web/package.json": (str(package["version"]), "npm"),
    }


def check(root: Path, tag: str | None = None, existing_tags: list[str] | None = None) -> list[str]:
    """Return every violation found; an empty list means the version is consistent."""
    errors: list[str] = []
    releases: dict[str, Release] = {}
    for path, (text, form) in file_versions(root).items():
        try:
            releases[path] = parse(text, form)
        except ValueError as error:
            errors.append(f"{path}: {error}")
    if tag is not None:
        try:
            releases["tag"] = parse(tag, "tag")
        except ValueError as error:
            errors.append(f"tag: {error}")
    distinct = set(releases.values())
    if len(distinct) > 1:
        seen = ", ".join(f"{path} = {release}" for path, release in releases.items())
        errors.append(f"versions name different releases: {seen}")
    if existing_tags is not None and "tag" in releases and tag is not None:
        previous = highest(existing_tags, exclude=tag)
        if previous is not None:
            problem = step_error(previous, releases["tag"])
            if problem is not None:
                errors.append(f"tag: {problem}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT, help="repository root")
    parser.add_argument("--tag", help="git tag to check against the project files")
    parser.add_argument(
        "--existing-tags",
        metavar="FILE",
        help="file with one existing tag per line, or - for stdin; requires --tag",
    )
    args = parser.parse_args(argv)
    if args.existing_tags is not None and args.tag is None:
        parser.error("--existing-tags requires --tag")

    existing: list[str] | None = None
    if args.existing_tags is not None:
        source = (
            sys.stdin.read()
            if args.existing_tags == "-"
            else Path(args.existing_tags).read_text(encoding="utf-8")
        )
        existing = source.split()

    errors = check(args.root, tag=args.tag, existing_tags=existing)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1
    version, form = file_versions(args.root)["pyproject.toml"]
    release = parse(version, form)
    print(f"version {release} follows the rule: release number {release.number}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
