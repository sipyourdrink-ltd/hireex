"""Backend e-mail catalogs: every looked-up key resolves, copy stays neutral.

The catalogs under ``core/i18n/catalogs/<locale>/email.json`` are the only
source of transactional e-mail strings. This test:

- scans the backend mail call sites for the keys they look up and checks
  that the set equals :data:`core.i18n.messages.EMAIL_KEYS`;
- checks that each key resolves to real text (never the raw key) in every
  supported locale and that the catalogs carry no unused keys;
- checks that the catalogs contain no domain, URL or e-mail address, no
  person name and no legal or seller wording.
"""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from core.i18n import messages
from core.i18n.messages import CATALOG_ROOT, EMAIL_KEYS, SUPPORTED_LOCALES, t

REPO_ROOT = Path(__file__).resolve().parents[2]

# Files whose mail code calls ``i18n_t``.
CALL_SITE_FILES: tuple[str, ...] = (
    "api/routes/admin/invitations.py",
    "api/routes/auth.py",
    "api/routes/onboarding.py",
    "core/admin/email_client.py",
    "core/maintenance/daily_shortlist_mail.py",
)

_LITERAL_CALL = re.compile(r"i18n_t\(\s*\w+\s*,\s*\"([a-z_]+)\"")
_KEY_KWARG = re.compile(r"\b(?:subject|body)_key=\"([a-z_]+)\"")

# Latin words that may appear capitalised mid-sentence (product terms).
_ALLOWED_PROPER = frozenset({"HireEx", "Briefing"})
_LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z'/]*")
_DOMAIN = re.compile(r"(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}\b")
_URL_OR_MAIL = re.compile(r"(?i)https?:|www\.|@")
_LEGAL_OR_SELLER = re.compile(
    r"(?i)\b(?:inc|llc|gmbh|l\.?t\.?d|seller|merchant|vat|invoice|billing|"
    r"payment|refund|warranty|liability|trademark|copyright|"
    r"terms of service|privacy policy|legal entity|registered office|"
    r"studio|company)\b|©|™|®"
)
# A capitalised word directly after these marks starts a sentence/clause.
_SENTENCE_START = re.compile(r"(?:^|[.:!?—·]\s+)$")


def _used_keys() -> set[str]:
    found: set[str] = set()
    for rel in CALL_SITE_FILES:
        src = (REPO_ROOT / rel).read_text(encoding="utf-8")
        found.update(_LITERAL_CALL.findall(src))
        found.update(_KEY_KWARG.findall(src))
    return found


def _catalog(locale: str) -> dict[str, str]:
    path = CATALOG_ROOT / locale / "email.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_call_sites_match_declared_keys() -> None:
    assert _used_keys() == set(EMAIL_KEYS)


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
def test_catalog_has_exactly_the_used_keys(locale: str) -> None:
    assert set(_catalog(locale)) == set(EMAIL_KEYS)


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
@pytest.mark.parametrize("key", sorted(EMAIL_KEYS))
def test_every_used_key_resolves(locale: str, key: str) -> None:
    value = t(locale, key)
    assert value != key
    assert value.strip()
    assert value == _catalog(locale)[key]


def test_catalog_lives_in_backend_package() -> None:
    assert CATALOG_ROOT.is_relative_to(REPO_ROOT / "core")


def test_loader_rejects_missing_key(tmp_path: Path) -> None:
    for locale in SUPPORTED_LOCALES:
        d = tmp_path / locale
        d.mkdir()
        data = _catalog(locale)
        if locale == "ru":
            data.pop("welcome_subject")
        (d / "email.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(RuntimeError, match="welcome_subject"):
        messages._load_catalog(tmp_path)


def test_loader_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="unreadable"):
        messages._load_catalog(tmp_path)


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
def test_catalog_has_no_domain_url_or_address(locale: str) -> None:
    for key, value in _catalog(locale).items():
        assert not _DOMAIN.search(value), (key, value)
        assert not _URL_OR_MAIL.search(value), (key, value)


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
def test_catalog_has_no_legal_or_seller_wording(locale: str) -> None:
    for key, value in _catalog(locale).items():
        assert not _LEGAL_OR_SELLER.search(value), (key, value)


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
def test_catalog_has_no_person_name(locale: str) -> None:
    """Capitalised words mid-sentence must be known product terms.

    Hebrew has no letter case, so for ``he`` (and ``ru``) every Latin word
    must be a known product term; Cyrillic words capitalised mid-sentence
    are rejected as well.
    """
    for key, value in _catalog(locale).items():
        for m in re.finditer(r"[^\W\d_][\w'/-]*", value):
            word = m.group(0).split("-")[-1]
            if not word or not word[0].isupper():
                continue
            if _SENTENCE_START.search(value[: m.start()]):
                continue
            assert word in _ALLOWED_PROPER, (key, word)
        if locale != "en":
            for word in _LATIN_WORD.findall(value):
                assert word in _ALLOWED_PROPER, (key, word)
