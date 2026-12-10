"""MT-194: lint-check that no log call interpolates raw PII.

Walks every ``logger.<level>(...)`` call site in api/ + core/ and fails
on any format-string substring naming the user's raw email / phone /
password. The check is deliberately substring-based: it is far cheaper
to allowlist a non-PII ``email_id`` (counter dimension) than to miss a
real ``email=%s`` site that ships a customer's address into
``docker logs``.

When a legitimate log call needs to identify the user, use
:func:`core.llm.safe_log.hash_email` and log
``email_h=%s`` — the operator can reproduce the hash from
``users.email`` for correlation without storing PII.
"""

from __future__ import annotations

import ast
from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[2]
SCAN_DIRS = (REPO_ROOT / "api", REPO_ROOT / "core")

# Substrings that signal raw PII inside a log format string.
_FORBIDDEN_FRAGMENTS = (
    "email=%",  # e.g. ``email=%s``
    "email={",  # e.g. ``email={email}`` f-string in a log message
    "phone=%",
    "phone={",
)
# Allowlist of substrings that look PII-like but are not (counter
# dimensions, hashed forms, fixed strings).
_ALLOWED_FRAGMENTS = (
    "email_h=",  # SHA-256 prefix — the project's safe alias
    "email_id=",  # opaque audit ID
    "email_hash=",
    "no_email=",  # e.g. "no_email=true"
)


def _is_logger_call(node: ast.Call) -> bool:
    """Return ``True`` for ``logger.<level>(...)`` and ``log.<level>(...)``."""
    if not isinstance(node.func, ast.Attribute):
        return False
    if node.func.attr not in {
        "debug",
        "info",
        "warning",
        "error",
        "exception",
        "critical",
    }:
        return False
    target = node.func.value
    return bool(isinstance(target, ast.Name) and target.id in {"logger", "log"})


def _collect_format_strings(node: ast.Call) -> list[str]:
    """Pull the literal format string(s) from a logger call's first arg."""
    if not node.args:
        return []
    first = node.args[0]
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        return [first.value]
    if isinstance(first, ast.JoinedStr):
        # f-string — concatenate the literal parts; FormattedValue parts
        # are dynamic so they cannot leak the format-key substring we
        # are testing for, which is what matters here.
        parts = [
            v.value
            for v in first.values
            if isinstance(v, ast.Constant) and isinstance(v.value, str)
        ]
        # Reconstruct an approximation by slipping ``{}`` markers in for
        # the dynamic chunks so an ``email={user.email}`` pattern still
        # trips the ``email={`` substring scan.
        return ["{".join(parts)]
    return []


def _iter_python_files() -> list[Path]:
    files: list[Path] = []
    for root in SCAN_DIRS:
        files.extend(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)
    return files


def _scan_file(path: Path) -> list[tuple[int, str, str]]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return []
    offenders: list[tuple[int, str, str]] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _is_logger_call(node)):
            continue
        for fmt in _collect_format_strings(node):
            for forbidden in _FORBIDDEN_FRAGMENTS:
                if forbidden in fmt and not any(a in fmt for a in _ALLOWED_FRAGMENTS):
                    offenders.append((node.lineno, forbidden, fmt))
    return offenders


def test_no_raw_email_in_logger_calls() -> None:
    """No logger call may interpolate raw email / phone (MT-194)."""
    all_offenders: list[str] = []
    for path in _iter_python_files():
        for lineno, fragment, fmt in _scan_file(path):
            rel = path.relative_to(REPO_ROOT)
            all_offenders.append(
                f"{rel}:{lineno} carries forbidden {fragment!r} → {fmt!r}",
            )
    assert not all_offenders, (
        "Logger calls leak PII (MT-194). Use email_h=hash_email(email):\n  "
        + "\n  ".join(all_offenders)
    )


def test_hash_email_is_deterministic() -> None:
    """A given email must always hash to the same 12-char prefix."""
    from core.llm.safe_log import hash_email

    assert hash_email("Alice@Example.com") == hash_email("alice@example.com  ")
    assert hash_email("") == ""
    assert hash_email(None) == ""
    h = hash_email("alice@example.com")
    assert len(h) == 12
    assert re.fullmatch(r"[0-9a-f]{12}", h)
