#!/usr/bin/env python3
"""Audit env-var usage across the repo.

Greps the codebase for three classes of environment touch-points:

1. Raw ``os.getenv("FOO")`` / ``os.environ["FOO"]`` reads — ALL of these
   should migrate to typed ``Settings`` fields (HireEx coding rule).
2. ``Settings.X.field`` accesses — the surface that actually consumes
   secrets and config in the running app.
3. ``BaseSettings`` subclasses + their ``env_prefix`` — the catalogue of
   typed env namespaces this repo declares.

Emits a Markdown report (default: ``dev/reports/env-usage-<date>.md``)
listing every hit so a human can cross-check the docs/operations/github-
secrets.md matrix without spelunking. Exit code 0 always — this is a
reporter, not a gate.

Usage:
    uv run python scripts/audit_env_usage.py [--out PATH]
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import datetime as _dt
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO_ROOT / "dev" / "reports" / "env-usage-2026-04-25.md"
SCAN_ROOTS: tuple[str, ...] = ("core", "api", "flows", "scripts")
SKIP_DIRS: frozenset[str] = frozenset(
    {"__pycache__", ".venv", "venv", "node_modules", ".git", "htmlcov"},
)

# Patterns we care about
_RE_OS_GETENV = re.compile(r'os\.getenv\(\s*["\']([A-Z][A-Z0-9_]+)["\']')
_RE_OS_ENVIRON = re.compile(r'os\.environ\[\s*["\']([A-Z][A-Z0-9_]+)["\']')
_RE_OS_ENVIRON_GET = re.compile(
    r'os\.environ\.get\(\s*["\']([A-Z][A-Z0-9_]+)["\']',
)
_RE_SETTINGS_FIELD = re.compile(
    r"\bsettings\.([a-z_][a-z_0-9]*)(?:\.([a-z_][a-z_0-9]*))?",
)
_RE_BASESETTINGS_CLASS = re.compile(
    r"^class\s+([A-Z][A-Za-z0-9_]*)\s*\(\s*BaseSettings\s*\)\s*:",
)
_RE_ENV_PREFIX = re.compile(r'env_prefix\s*=\s*["\']([A-Z_][A-Z0-9_]*)["\']')


def _iter_py_files(root: Path) -> list[Path]:
    """Walk ``root`` and yield all ``*.py`` files, skipping ``SKIP_DIRS``."""
    out: list[Path] = []
    for path in root.rglob("*.py"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        out.append(path)
    return sorted(out)


def _scan_raw_env(files: list[Path]) -> list[tuple[Path, int, str, str]]:
    """Return a list of ``(path, lineno, var_name, full_line)`` tuples."""
    hits: list[tuple[Path, int, str, str]] = []
    for fp in files:
        try:
            text = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            for rx in (_RE_OS_GETENV, _RE_OS_ENVIRON, _RE_OS_ENVIRON_GET):
                for m in rx.finditer(line):
                    hits.append((fp, lineno, m.group(1), line.strip()))
    return hits


def _scan_settings_access(files: list[Path]) -> dict[str, set[Path]]:
    """Map ``settings.<sub>.<field>`` strings to the files referencing them."""
    out: dict[str, set[Path]] = defaultdict(set)
    for fp in files:
        try:
            text = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in _RE_SETTINGS_FIELD.finditer(text):
            sub, field = m.group(1), m.group(2)
            key = f"settings.{sub}.{field}" if field else f"settings.{sub}"
            out[key].add(fp)
    return out


def _scan_basesettings(files: list[Path]) -> list[tuple[Path, str, str | None]]:
    """Return ``(path, class_name, env_prefix)`` for every BaseSettings class."""
    out: list[tuple[Path, str, str | None]] = []
    for fp in files:
        try:
            text = fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Iterate line-by-line so we can pair a class with the FIRST
        # env_prefix declaration that follows it (within the next 40 lines).
        lines = text.splitlines()
        i = 0
        while i < len(lines):
            m = _RE_BASESETTINGS_CLASS.search(lines[i])
            if m:
                cls_name = m.group(1)
                prefix: str | None = None
                for j in range(i + 1, min(i + 80, len(lines))):
                    p = _RE_ENV_PREFIX.search(lines[j])
                    if p:
                        prefix = p.group(1)
                        break
                    # Stop scanning at the next top-level class to avoid
                    # bleeding the next class's prefix into this one.
                    if _RE_BASESETTINGS_CLASS.search(lines[j]):
                        break
                out.append((fp, cls_name, prefix))
            i += 1
    return out


def _rel(path: Path) -> str:
    """Return ``path`` relative to repo root with forward slashes."""
    try:
        return str(path.relative_to(REPO_ROOT)).replace("\\", "/")
    except ValueError:
        return str(path)


def _render(
    raw_hits: list[tuple[Path, int, str, str]],
    settings_access: dict[str, set[Path]],
    basesettings: list[tuple[Path, str, str | None]],
) -> str:
    """Render the Markdown report."""
    today = _dt.date.today().isoformat()
    lines: list[str] = []
    lines.append(f"# Env-var Usage Audit ({today})")
    lines.append("")
    lines.append(
        "Generated by `scripts/audit_env_usage.py` — re-run to refresh.",
    )
    lines.append("")

    # 1. Raw os.getenv / os.environ — what should migrate
    lines.append("## 1. Raw `os.getenv` / `os.environ` reads")
    lines.append("")
    if not raw_hits:
        lines.append("_None — every env touch-point flows through Settings._")
    else:
        lines.append(
            f"**{len(raw_hits)} call site(s) found.** "
            "Each should migrate to a typed `Settings` field unless it's a "
            "shim inside `core/config.py` itself.",
        )
        lines.append("")
        lines.append("| File | Line | Variable | Code |")
        lines.append("|---|---:|---|---|")
        for fp, lineno, var, code in raw_hits:
            safe_code = code.replace("|", "\\|")
            lines.append(f"| `{_rel(fp)}` | {lineno} | `{var}` | `{safe_code}` |")
    lines.append("")

    # 2. BaseSettings catalogue
    lines.append("## 2. `BaseSettings` subclasses + `env_prefix`")
    lines.append("")
    lines.append(
        f"**{len(basesettings)} class(es) declared.** "
        "Every prefix here MUST appear in `docs/operations/github-secrets.md` "
        "if any of its fields are loaded from a GitHub Secret in production.",
    )
    lines.append("")
    lines.append("| File | Class | env_prefix |")
    lines.append("|---|---|---|")
    for fp, cls_name, prefix in sorted(basesettings, key=lambda x: (str(x[0]), x[1])):
        prefix_md = f"`{prefix}`" if prefix else "_(none)_"
        lines.append(f"| `{_rel(fp)}` | `{cls_name}` | {prefix_md} |")
    lines.append("")

    # 3. Settings-access surface (top consumers)
    lines.append("## 3. `settings.X.Y` access surface")
    lines.append("")
    lines.append(
        f"**{len(settings_access)} distinct attribute paths.** "
        "Sorted by number of unique caller files (desc).",
    )
    lines.append("")
    lines.append("| Attribute | Files | Sample callers |")
    lines.append("|---|---:|---|")
    rows = sorted(
        settings_access.items(),
        key=lambda kv: (-len(kv[1]), kv[0]),
    )
    for attr, callers in rows[:120]:
        sample = ", ".join(
            sorted(_rel(c) for c in list(callers)[:3]),
        )
        lines.append(f"| `{attr}` | {len(callers)} | {sample} |")
    if len(rows) > 120:
        lines.append(f"| _… {len(rows) - 120} more rows truncated_ | | |")
    lines.append("")

    return "\n".join(lines) + "\n"


def main() -> int:
    """Audit entry point."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"Report output path (default: {DEFAULT_OUT})",
    )
    args = parser.parse_args()

    files: list[Path] = []
    for sub in SCAN_ROOTS:
        files.extend(_iter_py_files(REPO_ROOT / sub))

    raw_hits = _scan_raw_env(files)
    settings_access = _scan_settings_access(files)
    basesettings = _scan_basesettings(files)

    report = _render(raw_hits, settings_access, basesettings)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    sys.stdout.write(
        f"audit: scanned {len(files)} files; "
        f"raw_env={len(raw_hits)} basesettings={len(basesettings)} "
        f"settings_attrs={len(settings_access)} -> {args.out}\n",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
