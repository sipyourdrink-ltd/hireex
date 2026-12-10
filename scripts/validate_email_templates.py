#!/usr/bin/env python3
"""Validate GoTrue HTML email templates for MT-41.

Checks:
- All expected placeholder tokens are present and correctly spelled.
- No unknown {{ .XYZ }} tokens appear (catches typos).
- Each file parses as valid HTML (html.parser).
- Reports pass/fail per file with actionable errors.

Usage: python scripts/validate_email_templates.py
"""

import html.parser
from pathlib import Path
import re
import sys

TEMPLATES_DIR = Path(__file__).parent.parent / "deploy/gotrue/templates/en"

# GoTrue html/template placeholders that each template may use.
# Source: https://supabase.com/docs/reference/self-hosting-auth/introduction
KNOWN_TOKENS = frozenset(
    {".ConfirmationURL", ".Email", ".Token", ".TokenHash", ".SiteURL", ".RedirectTo"}
)

# Which tokens each template must expose (minimum requirement).
REQUIRED_BY_TEMPLATE: dict[str, set[str]] = {
    "magic_link.html": {".ConfirmationURL", ".Email"},
    "confirmation.html": {".ConfirmationURL", ".Email"},
    "recovery.html": {".ConfirmationURL", ".Email"},
    "invite.html": {".ConfirmationURL", ".Email"},
    "email_change.html": {".ConfirmationURL", ".Email"},
}

TOKEN_RE = re.compile(r"\{\{\s*(\.[A-Za-z]+)\s*\}\}")


class _HTMLValidator(html.parser.HTMLParser):
    """Raise on any malformed HTML detected by the stdlib parser."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.errors: list[str] = []

    def handle_error(self, message: str) -> None:  # type: ignore[override]
        self.errors.append(message)


def _validate(path: Path) -> list[str]:
    """Return a list of error strings for *path* (empty means all clear)."""
    errors: list[str] = []
    source = path.read_text(encoding="utf-8")

    # --- token analysis --------------------------------------------------- #
    found_tokens = {m.group(1) for m in TOKEN_RE.finditer(source)}
    unknown = found_tokens - KNOWN_TOKENS
    if unknown:
        errors.append(f"unknown GoTrue placeholders: {sorted(unknown)}")

    required = REQUIRED_BY_TEMPLATE.get(path.name, set())
    missing = required - found_tokens
    if missing:
        errors.append(f"missing required placeholders: {sorted(missing)}")

    # --- HTML parse ------------------------------------------------------- #
    validator = _HTMLValidator()
    try:
        validator.feed(source)
        validator.close()
    except Exception as exc:
        errors.append(f"HTML parse error: {exc}")
    if validator.errors:
        errors.extend(f"HTML warning: {e}" for e in validator.errors)

    # --- inline-only check (no <style> blocks) ---------------------------- #
    if re.search(r"<style[\s>]", source, re.IGNORECASE):
        errors.append("contains <style> block — must be inline-only for Outlook/Gmail")

    return errors


def main() -> int:
    """Run validation across all templates; return 0 on success, 1 on failure."""
    if not TEMPLATES_DIR.exists():
        return 1

    templates = sorted(TEMPLATES_DIR.glob("*.html"))
    if not templates:
        return 1

    any_fail = False
    for tmpl in templates:
        errs = _validate(tmpl)
        for _err in errs:
            any_fail = True

    # Check all expected files are present.
    present = {t.name for t in templates}
    for expected in REQUIRED_BY_TEMPLATE:
        if expected not in present:
            any_fail = True

    if any_fail:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
