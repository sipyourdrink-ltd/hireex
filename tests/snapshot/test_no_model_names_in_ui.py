"""MT-23 L1 — drift guard: no model brand names in user-visible surface.

Greps the four user-visible source roots for the six brand tokens that
must NEVER appear in production UI strings:

    {claude, gpt, gemini, deepseek, anthropic, openai}

Each match is checked against an allow-list of files where model slugs
*are* legitimate plumbing (the catalog itself, the OR client, prompt
files, and the marketing memo). A hit outside the allow-list fails the
build — the operator-facing layer stays free of model brand names so
the proprietary-algorithm framing holds.

The guard runs case-insensitively (``ANTHROPIC`` and ``Anthropic`` both
fail) and on whole-word boundaries (``compatible`` does not match
``patio``-like substrings).
"""

from __future__ import annotations

from pathlib import Path
import re

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

# The six tokens — the moment any of these ships in user-visible code,
# the ticket's threat model fails. Every entry is a *whole-word* match
# (no false positives on substrings like ``opens`` matching ``openai``).
_MODEL_TOKENS = (
    "claude",
    "gpt",
    "gemini",
    "deepseek",
    "anthropic",
    "openai",
)

# Source roots the snapshot scans. The frontend live-text bundle
# (`web/src`), the locale catalogs, the Python profile templates, and
# the prompt files. Adding a new user-visible surface here is the
# expected place to extend the snapshot's reach.
_SCAN_ROOTS = (
    REPO_ROOT / "web" / "src",
    REPO_ROOT / "web" / "messages",
    REPO_ROOT / "core" / "profile",
)

# Files allowed to contain the brand tokens — these are plumbing or
# memos that legitimately need to name OpenRouter model slugs:
#
# * ``core/billing/pricing.py``     — the catalog (single source of
#                                     truth for slug → display).
# * ``core/billing/openrouter.py``  — the OR Management API client
#                                     (the wire ``model`` field, the
#                                     ``Authorization: Bearer`` block).
# * ``prompts/**.md``               — prompt content (mentions like
#                                     "frontier lab Anthropic" stay
#                                     because they steer the LLM).
# * ``pr/marketing/**``             — the research memo + go-to copy.
# * fixtures + tests                — test data may carry slugs.
# * model picker (admin-only)       — operator pastes raw OR slugs.
_ALLOWLIST_RELATIVE_GLOBS = (
    "core/billing/pricing.py",
    "core/billing/openrouter.py",
    "prompts/**/*.md",
    "prompts/**/*.example",
    "pr/marketing/**",
    "tests/**",
    "web/src/components/settings/model-picker.tsx",
    "web/src/lib/api.ts",  # OR model list type — slugs only as types.
)

# Files we *intentionally* skip — the file extensions that carry
# *content* (TS/TSX/JSX/JS for the Next app, JSON for catalogs, MD for
# docs, PY for the Python profile). Binary assets and lockfiles are
# excluded so a coincidence in compressed bytes doesn't fail the build.
_SCAN_EXTENSIONS = {".ts", ".tsx", ".js", ".jsx", ".json", ".md", ".py"}


def _is_allowlisted(path: Path) -> bool:
    """``True`` when ``path`` matches any of the allow-list globs."""
    rel = path.relative_to(REPO_ROOT)
    rel_str = str(rel)
    for pattern in _ALLOWLIST_RELATIVE_GLOBS:
        if rel.match(pattern) or rel_str.startswith(pattern.rstrip("*")):
            return True
    return False


def _iter_scanable_files() -> list[Path]:
    """Walk the scan roots and return file paths to grep over."""
    out: list[Path] = []
    for root in _SCAN_ROOTS:
        if not root.exists():
            continue
        for entry in root.rglob("*"):
            if not entry.is_file():
                continue
            if entry.suffix.lower() not in _SCAN_EXTENSIONS:
                continue
            # Skip node_modules and similar bulk-vendored trees.
            parts = set(entry.parts)
            if "node_modules" in parts or "__pycache__" in parts:
                continue
            out.append(entry)
    return out


# Compile once — ``\b`` enforces whole-word match, ``IGNORECASE`` makes
# ``GPT`` and ``gpt`` both fail.
_TOKEN_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(t) for t in _MODEL_TOKENS) + r")\b",
    re.IGNORECASE,
)


def test_no_model_brand_names_in_user_facing_surface() -> None:
    """Fail if any user-facing source file contains a model brand token."""
    offenders: list[tuple[str, int, str]] = []
    for path in _iter_scanable_files():
        if _is_allowlisted(path):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for line_no, line in enumerate(text.splitlines(), start=1):
            match = _TOKEN_RE.search(line)
            if match:
                rel = path.relative_to(REPO_ROOT)
                offenders.append(
                    (
                        str(rel),
                        line_no,
                        f"{match.group(0)!r} in: {line.strip()[:120]}",
                    ),
                )

    if offenders:
        sample = "\n".join(
            f"  {p}:{ln} — {snippet}" for p, ln, snippet in offenders[:20]
        )
        pytest.fail(
            "MT-23 L1 violation: model brand names found in user-facing "
            f"surface ({len(offenders)} hit(s)):\n{sample}",
        )


# Paths that MAY not exist on every worktree (e.g. ``pr/marketing`` is
# the marketing-research memo bundle that lives in the integration
# branch but not always on a per-ticket worktree base). Stale entries
# OUTSIDE this allow-list still fail the build — the goal is to catch
# the case where someone renames ``model-picker.tsx`` without
# updating the snapshot.
_OPTIONAL_ALLOWLIST_PATHS: frozenset[str] = frozenset({"pr/marketing/**"})


def test_allowlist_paths_actually_exist() -> None:
    """Sanity: every required allowlist glob resolves to at least one file.

    Catches a stale allow-list entry (e.g. someone renames
    ``model-picker.tsx`` and the allow-list still references the old
    path — silently lets violations slip through). Optional entries
    in ``_OPTIONAL_ALLOWLIST_PATHS`` are skipped when the directory is
    not on the filesystem (acceptable on a stripped-down worktree).
    """
    missing: list[str] = []
    for pattern in _ALLOWLIST_RELATIVE_GLOBS:
        # ``Path.rglob`` matches relative to the parent — so we expand
        # against ``REPO_ROOT`` for every entry.
        if pattern.endswith("/**") or pattern.endswith("/**/*"):
            base = REPO_ROOT / pattern.split("**")[0]
            if not base.exists() and pattern not in _OPTIONAL_ALLOWLIST_PATHS:
                missing.append(pattern)
            continue
        if "**" in pattern:
            head, _, _ = pattern.partition("**")
            head = head.rstrip("/")
            base = REPO_ROOT / head if head else REPO_ROOT
            if not base.exists() and pattern not in _OPTIONAL_ALLOWLIST_PATHS:
                missing.append(pattern)
            continue
        if not (REPO_ROOT / pattern).exists():
            missing.append(pattern)
    if missing:
        pytest.fail(
            "MT-23 L1 allow-list contains stale paths "
            f"(rename or delete required): {missing}",
        )
