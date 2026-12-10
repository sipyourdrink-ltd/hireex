"""MT-632: GoTrue locale templates must carry the correct lang/dir + script.

Scans every ``deploy/vps/gotrue/templates/<locale>/*.html`` and asserts:

- ``<html lang="<locale>">`` matches the directory.
- HE templates also carry ``dir="rtl"`` on the root element.
- The body copy is non-English by script (HE: Hebrew range, RU: Cyrillic).
- Magic-link templates preserve the MT-371 ``/auth/callback`` bypass URL so
  the link points at the canonical web origin, not ``api.example.com/auth``.
"""

from __future__ import annotations

from pathlib import Path
import re

import pytest

TEMPLATE_ROOT: Path = (
    Path(__file__).resolve().parents[2] / "deploy" / "vps" / "gotrue" / "templates"
)

# Unicode ranges per script: Hebrew U+0590-U+05FF, Cyrillic U+0400-U+04FF.
SCRIPT_RANGES: dict[str, re.Pattern[str]] = {
    "he": re.compile(r"[֐-׿]"),
    "ru": re.compile(r"[Ѐ-ӿ]"),
}

EXPECTED_FILES: tuple[str, ...] = (
    "confirmation.html",
    "email_change.html",
    "invite.html",
    "magic_link.html",
    "recovery.html",
)


def _locales() -> list[str]:
    """Return locale subdirs that should be validated.

    EN is the source of truth; HE/RU are the cohorts MT-632 tracks.
    """
    return sorted(
        d.name for d in TEMPLATE_ROOT.iterdir() if d.is_dir() and d.name != "en"
    )


@pytest.mark.parametrize("locale", _locales())
@pytest.mark.parametrize("filename", EXPECTED_FILES)
def test_template_lang_attribute_matches_locale(locale: str, filename: str) -> None:
    """``<html lang="..">`` must match the directory name."""
    path = TEMPLATE_ROOT / locale / filename
    html = path.read_text(encoding="utf-8")

    match = re.search(r'<html\s+lang="([^"]+)"', html)
    assert match is not None, f'{path} missing <html lang="..">'
    assert match.group(1) == locale, (
        f'{path} declares lang="{match.group(1)}" but lives under templates/{locale}/'
    )


@pytest.mark.parametrize("filename", EXPECTED_FILES)
def test_he_templates_are_rtl(filename: str) -> None:
    """Hebrew templates must carry ``dir=\"rtl\"`` on the root element.

    Without it Gmail/Apple Mail render the table left-to-right; the layout
    looks like a phishing test.
    """
    path = TEMPLATE_ROOT / "he" / filename
    html = path.read_text(encoding="utf-8")

    root = re.search(r"<html\b[^>]*>", html)
    assert root is not None, f"{path} has no <html ..> tag"
    assert 'dir="rtl"' in root.group(0), f'{path} root <html> tag is missing dir="rtl"'


@pytest.mark.parametrize("locale", _locales())
@pytest.mark.parametrize("filename", EXPECTED_FILES)
def test_template_body_uses_native_script(locale: str, filename: str) -> None:
    """The visible copy must contain at least one native-script character.

    Strips ``<head>`` so RTL/LTR + meta tags do not pollute the heuristic.
    A pure copy-paste from EN trips this check immediately.
    """
    pattern = SCRIPT_RANGES.get(locale)
    if pattern is None:
        pytest.skip(f"locale '{locale}' has no script-range guard configured")

    path = TEMPLATE_ROOT / locale / filename
    html = path.read_text(encoding="utf-8")
    body = re.split(r"</head>", html, maxsplit=1)[-1]

    assert pattern.search(body), (
        f"{path} body has no native-script characters; looks like an English "
        f"copy with only the lang attribute swapped"
    )


@pytest.mark.parametrize("locale", _locales())
def test_magic_link_preserves_mt371_callback(locale: str) -> None:
    """MT-371: HREF must use ``{{ .SiteURL }}/auth/callback?token=..``.

    Defaulting to ``{{ .ConfirmationURL }}`` makes GoTrue route the link at
    ``api.example.com/auth/v1/verify``; the magic-link UX breaks because the
    cookie is set on the wrong origin.
    """
    path = TEMPLATE_ROOT / locale / "magic_link.html"
    html = path.read_text(encoding="utf-8")

    assert "{{ .SiteURL }}/auth/callback?token={{ .TokenHash }}" in html, (
        f"{path} dropped the MT-371 magic-link bypass URL"
    )


@pytest.mark.parametrize("filename", EXPECTED_FILES)
def test_he_template_has_mt165_outlook_avatar(filename: str) -> None:
    """MT-165 parity: Outlook needs nested-table avatar with ``bgcolor=``.

    The HE fix-wave shipped without this nested table; Outlook 2016/2019
    drops the avatar background entirely without the attribute fallback.
    """
    path = TEMPLATE_ROOT / "he" / filename
    html = path.read_text(encoding="utf-8")

    assert 'bgcolor="#C65A3A"' in html, (
        f'{path} is missing the MT-165 Outlook bgcolor="#C65A3A" fallback'
    )
