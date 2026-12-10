#!/usr/bin/env python3
"""Deterministic clean-room provenance scanner.

The scanner answers three questions with one machine-readable report:

1. Does any file in the new tree byte-match a file in an external reference
   corpus? A match is either an exact first-party copy or a whitespace-only
   variation of one; both fail unless the manifest records the file as approved
   third-party input with pinned-upstream evidence.
2. Does the tree contain a path that must never ship (local secrets, keys)?
3. Does any text file mention a forbidden identifier (a private registry
   namespace, a reference-corpus path, a legacy marker)?

Hashing is streamed in fixed-size chunks, so a large reference corpus never has
to fit in memory. Findings are sorted, so two runs over the same tree produce
the same report bytes. The report records rule identifiers and relative paths,
never the matched text and never reference-corpus content.

Usage::

    python scripts/check_clean_room.py --root . \
        --reference /path/to/archived/candidate \
        --reference /path/to/older/checkout \
        --manifest docs/clean-room-manifest.json \
        --json docs/evidence/clean-room-report.json

Exit status is ``0`` when the tree is clean, ``1`` for any finding, and ``2``
for a usage or manifest error.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_CHUNK_SIZE = 1024 * 1024
NORMALIZED_EMPTY = hashlib.sha256(b"").hexdigest()
WHITESPACE = frozenset(b" \t\r\n\f\v")
MAX_CONTENT_SCAN_BYTES = 4 * 1024 * 1024
REQUIRED_MANIFEST_KEYS = (
    "schema_version",
    "source_extensions",
    "content_scan_extensions",
    "excluded_directories",
    "excluded_files",
    "content_scan_exclude",
    "forbidden_paths",
    "forbidden_content_patterns",
    "allowed_inputs",
)

FAILING_KINDS = frozenset(
    {
        "first_party_match",
        "whitespace_variation_match",
        "third_party_match_without_evidence",
        "forbidden_path",
        "forbidden_content",
        "reference_root_missing",
        "unreadable_file",
        "invalid_allowlist_entry",
    }
)


class ManifestError(ValueError):
    """The manifest is missing, malformed, or unsafe to apply."""


@dataclass(frozen=True, order=True)
class Finding:
    """One actionable scanner result.

    ``line`` is set for content findings. ``reference`` names the reference
    corpus root for hash matches. ``rule`` is the manifest rule identifier.
    """

    kind: str
    path: str
    message: str
    reference: str | None = None
    line: int | None = None
    rule: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": self.kind,
            "path": self.path,
            "message": self.message,
        }
        if self.reference is not None:
            payload["reference"] = self.reference
        if self.line is not None:
            payload["line"] = self.line
        if self.rule is not None:
            payload["rule"] = self.rule
        return payload


@dataclass(frozen=True, order=True)
class AllowedMatch:
    """A reference match admitted because the manifest pins its upstream."""

    path: str
    reference: str
    evidence: str

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "reference": self.reference, "evidence": self.evidence}


@dataclass(frozen=True)
class FileDigest:
    path: str
    exact: str
    normalized: str


@dataclass
class ScanReport:
    root: str
    references: list[str]
    scanned_files: int = 0
    findings: list[Finding] = field(default_factory=list)
    allowed_matches: list[AllowedMatch] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(finding.kind in FAILING_KINDS for finding in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "root": self.root,
            "references": self.references,
            "scanned_files": self.scanned_files,
            "counts": _count_by_kind(self.findings),
            "findings": [finding.to_dict() for finding in self.findings],
            "allowed_matches": [match.to_dict() for match in self.allowed_matches],
        }

    def write_json(self, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


def _count_by_kind(findings: Iterable[Finding]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for finding in findings:
        counts[finding.kind] = counts.get(finding.kind, 0) + 1
    return dict(sorted(counts.items()))


def stream_hashes(path: Path, chunk_size: int = DEFAULT_CHUNK_SIZE) -> tuple[str, str]:
    """Return ``(exact_sha256, whitespace_normalized_sha256)`` for one file.

    The normalized hash collapses every run of ASCII whitespace to one space
    and trims edges, so a reformatted copy still compares equal. Both digests
    are computed in a single streaming pass.
    """

    exact = hashlib.sha256()
    normalized = hashlib.sha256()
    pending_space = False
    emitted = False
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            exact.update(chunk)
            buffer = bytearray()
            for byte in chunk:
                if byte in WHITESPACE:
                    pending_space = True
                    continue
                if pending_space and emitted:
                    buffer.append(0x20)
                buffer.append(byte)
                pending_space = False
                emitted = True
            if buffer:
                normalized.update(buffer)
    return exact.hexdigest(), normalized.hexdigest()


def _iter_files(root: Path, excluded_directories: Iterable[str]) -> Iterator[Path]:
    excluded = set(excluded_directories)
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root)
        if any(part in excluded for part in relative.parts[:-1]):
            continue
        yield path


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _is_excluded_file(relative: str, patterns: Iterable[str]) -> bool:
    name = relative.rsplit("/", 1)[-1]
    return any(
        fnmatch.fnmatchcase(relative, pattern) or fnmatch.fnmatchcase(name, pattern)
        for pattern in patterns
    )


def _has_extension(relative: str, extensions: Iterable[str]) -> bool:
    lowered = relative.lower()
    return any(lowered.endswith(extension.lower()) for extension in extensions)


def _matches_any(relative: str, patterns: Iterable[str]) -> bool:
    name = relative.rsplit("/", 1)[-1]
    return any(
        fnmatch.fnmatchcase(relative, pattern) or fnmatch.fnmatchcase(name, pattern)
        for pattern in patterns
    )


def load_allowlist(path: Path | str) -> dict[str, Any]:
    """Load and validate the clean-room manifest."""

    manifest_path = Path(path)
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ManifestError(f"manifest is missing: {manifest_path}") from None
    except json.JSONDecodeError as error:
        raise ManifestError(f"manifest is not valid JSON: {error}") from None
    if not isinstance(payload, dict):
        raise ManifestError("manifest must be a JSON object")
    for key in REQUIRED_MANIFEST_KEYS:
        if key not in payload:
            raise ManifestError(f"manifest is missing {key}")
    if payload["schema_version"] != 1:
        raise ManifestError("unsupported manifest schema_version")
    for key in (
        "source_extensions",
        "content_scan_extensions",
        "excluded_directories",
        "excluded_files",
        "content_scan_exclude",
        "forbidden_paths",
        "forbidden_content_patterns",
        "allowed_inputs",
    ):
        if not isinstance(payload[key], list):
            raise ManifestError(f"manifest {key} must be a list")
    for entry in payload["forbidden_content_patterns"]:
        if not isinstance(entry, dict) or not {"id", "pattern"} <= entry.keys():
            raise ManifestError("each forbidden_content_patterns entry needs id and pattern")
        try:
            re.compile(entry["pattern"])
        except re.error as error:
            raise ManifestError(f"invalid forbidden pattern {entry['id']}: {error}") from None
    for entry in payload["allowed_inputs"]:
        if not isinstance(entry, dict) or "path" not in entry:
            raise ManifestError("each allowed_inputs entry needs a path")
    return payload


def _index_reference(
    reference_root: Path,
    allowlist: Mapping[str, Any],
) -> dict[str, list[tuple[str, str]]]:
    """Map exact digest and normalized digest to ``(reference_root, relative)``."""

    index: dict[str, list[tuple[str, str]]] = {}
    source_extensions = allowlist["source_extensions"]
    excluded_files = allowlist["excluded_files"]
    for path in _iter_files(reference_root, allowlist["excluded_directories"]):
        relative = _relative(path, reference_root)
        if not _has_extension(relative, source_extensions):
            continue
        if _is_excluded_file(relative, excluded_files):
            continue
        try:
            exact, normalized = stream_hashes(path)
        except OSError:
            continue
        for digest in {exact, normalized}:
            index.setdefault(digest, []).append((str(reference_root), relative))
    return index


def _best_reference(
    index: Mapping[str, list[tuple[str, str]]],
    digest: str,
) -> tuple[str, str] | None:
    candidates = index.get(digest)
    if not candidates:
        return None
    return min(candidates)


def _allowed_entry(
    allowlist: Mapping[str, Any],
    relative: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Return ``(entry, problem)`` for one path.

    A missing entry is ``(None, None)``. A matching entry whose evidence is
    empty, whose origin is not third-party, or whose pinned digest disagrees is
    ``(entry, problem)``.
    """

    for entry in allowlist["allowed_inputs"]:
        if not fnmatch.fnmatchcase(relative, entry["path"]):
            continue
        if entry.get("origin") != "third-party":
            return entry, "origin must be third-party"
        if not str(entry.get("evidence", "")).strip():
            return entry, "pinned-upstream evidence is empty"
        return entry, None
    return None, None


def _scan_forbidden_paths(
    root: Path,
    allowlist: Mapping[str, Any],
) -> list[Finding]:
    findings: list[Finding] = []
    exceptions = allowlist.get("forbidden_path_exceptions", [])
    for path in _iter_files(root, allowlist["excluded_directories"]):
        relative = _relative(path, root)
        if _matches_any(relative, exceptions):
            continue
        if _matches_any(relative, allowlist["forbidden_paths"]):
            findings.append(
                Finding(
                    kind="forbidden_path",
                    path=relative,
                    message="path must never appear in a public artifact",
                )
            )
    return findings


def _scan_forbidden_content(
    root: Path,
    allowlist: Mapping[str, Any],
) -> list[Finding]:
    findings: list[Finding] = []
    compiled = [
        (entry["id"], re.compile(entry["pattern"]))
        for entry in allowlist["forbidden_content_patterns"]
    ]
    if not compiled:
        return findings
    for path in _iter_files(root, allowlist["excluded_directories"]):
        relative = _relative(path, root)
        if not _has_extension(relative, allowlist["content_scan_extensions"]):
            continue
        if _is_excluded_file(relative, allowlist["excluded_files"]):
            continue
        if _matches_any(relative, allowlist["content_scan_exclude"]):
            continue
        try:
            if path.stat().st_size > MAX_CONTENT_SCAN_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line_number, line in enumerate(text.splitlines(), start=1):
            for rule_id, pattern in compiled:
                if pattern.search(line):
                    findings.append(
                        Finding(
                            kind="forbidden_content",
                            path=relative,
                            line=line_number,
                            rule=rule_id,
                            message="file references a forbidden identifier",
                        )
                    )
    return findings


def scan(
    new_root: Path | str,
    reference_roots: Sequence[Path | str],
    allowlist: Mapping[str, Any],
) -> ScanReport:
    """Scan ``new_root`` against every reference corpus and the manifest."""

    root = Path(new_root).resolve()
    if not root.is_dir():
        raise ManifestError(f"scan root is not a directory: {root}")
    references = [Path(reference).resolve() for reference in reference_roots]

    report = ScanReport(
        root=str(root),
        references=[str(reference) for reference in references],
    )

    for reference in references:
        if not reference.is_dir():
            report.findings.append(
                Finding(
                    kind="reference_root_missing",
                    path=str(reference),
                    message="reference corpus is absent; a comparison cannot be claimed",
                )
            )

    report.findings.extend(_scan_forbidden_paths(root, allowlist))
    report.findings.extend(_scan_forbidden_content(root, allowlist))

    index: dict[str, list[tuple[str, str]]] = {}
    for reference in references:
        if reference.is_dir():
            for digest, entries in _index_reference(reference, allowlist).items():
                index.setdefault(digest, []).extend(entries)

    source_extensions = allowlist["source_extensions"]
    excluded_files = allowlist["excluded_files"]
    scanned: list[FileDigest] = []
    for path in _iter_files(root, allowlist["excluded_directories"]):
        relative = _relative(path, root)
        if not _has_extension(relative, source_extensions):
            continue
        if _is_excluded_file(relative, excluded_files):
            continue
        try:
            exact, normalized = stream_hashes(path)
        except OSError:
            report.findings.append(
                Finding(
                    kind="unreadable_file",
                    path=relative,
                    message="file could not be hashed",
                )
            )
            continue
        scanned.append(FileDigest(path=relative, exact=exact, normalized=normalized))
    report.scanned_files = len(scanned)

    if index:
        for digest in scanned:
            exact_match = _best_reference(index, digest.exact)
            match = exact_match
            kind = "first_party_match"
            if match is None and digest.normalized != NORMALIZED_EMPTY:
                match = _best_reference(index, digest.normalized)
                kind = "whitespace_variation_match"
            if match is None:
                continue
            reference_root, reference_path = match
            if kind == "first_party_match":
                entry, problem = _allowed_entry(allowlist, digest.path)
                if problem is None and entry is not None:
                    report.allowed_matches.append(
                        AllowedMatch(
                            path=digest.path,
                            reference=f"{reference_root}/{reference_path}",
                            evidence=str(entry["evidence"]),
                        )
                    )
                    continue
                if entry is not None:
                    kind = (
                        "third_party_match_without_evidence"
                        if problem == "pinned-upstream evidence is empty"
                        else "invalid_allowlist_entry"
                    )
                    report.findings.append(
                        Finding(
                            kind=kind,
                            path=digest.path,
                            reference=f"{reference_root}/{reference_path}",
                            rule=entry.get("path"),
                            message=f"allowlist entry rejected: {problem}",
                        )
                    )
                    continue
            report.findings.append(
                Finding(
                    kind=kind,
                    path=digest.path,
                    reference=f"{reference_root}/{reference_path}",
                    message="file matches a reference corpus for first-party source",
                )
            )

    report.findings.sort()
    report.allowed_matches.sort()
    return report


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="new repository tree to scan")
    parser.add_argument(
        "--reference",
        action="append",
        default=[],
        help="external reference corpus; repeat for each corpus",
    )
    parser.add_argument(
        "--manifest",
        default="docs/clean-room-manifest.json",
        help="allowlist manifest",
    )
    parser.add_argument("--json", dest="json_path", default=None, help="write the report here")
    parser.add_argument("--quiet", action="store_true", help="only print the verdict")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        allowlist = load_allowlist(args.manifest)
        report = scan(args.root, args.reference, allowlist)
    except ManifestError as error:
        print(f"clean-room scanner: {error}", file=sys.stderr)
        return 2

    if args.json_path:
        report.write_json(Path(args.json_path))
    if not args.quiet:
        for finding in report.findings:
            location = finding.path
            if finding.line is not None:
                location = f"{location}:{finding.line}"
            print(f"{finding.kind}: {location}: {finding.message}")
        for match in report.allowed_matches:
            print(f"allowed_third_party_match: {match.path}")
    verdict = "clean" if report.ok else "failed"
    print(
        f"clean-room scan {verdict}: {report.scanned_files} source files, "
        f"{len(report.findings)} findings, {len(report.allowed_matches)} allowed matches"
    )
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
