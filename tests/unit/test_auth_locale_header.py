"""Unit tests for ``api.routes.auth._safe_locale_header`` (MT-370).

The helper guards the GoTrue POST against the
``UnicodeEncodeError: 'ascii' codec can't encode characters`` crash that
took down the magic-link send path on every Hebrew / Russian /
accented-Polish login. The header value MUST be ASCII; the JSON body
carries the localised subject.
"""

from __future__ import annotations

import pytest

from api.routes.auth import _HEADER_SAFE_LOCALES, _safe_locale_header


@pytest.mark.parametrize("locale", sorted(_HEADER_SAFE_LOCALES))
def test_known_locale_round_trips(locale: str) -> None:
    """Every UI locale we ship MUST round-trip unchanged."""
    assert _safe_locale_header(locale) == locale
    # The result MUST be ASCII-encodable — that is the entire contract.
    assert _safe_locale_header(locale).encode("ascii") is not None


def test_empty_locale_falls_back_to_en() -> None:
    """Empty / None inputs use ``en`` so the send path stays open."""
    assert _safe_locale_header("") == "en"


def test_unknown_locale_falls_back_to_en() -> None:
    """A typo or unknown locale tag does NOT crash the send."""
    assert _safe_locale_header("klingon") == "en"
    assert _safe_locale_header("zh-CN") == "en"


def test_non_ascii_locale_falls_back_to_en() -> None:
    """A header carrying non-ASCII glyphs MUST fall back to ``en``.

    This is the MT-370 regression guard: a malicious or mis-typed
    cookie value shouldn't crash the whole login path. The whitelist
    + ``isascii`` belt-and-braces ensures the header value is always
    encodable.
    """
    assert _safe_locale_header("עברית") == "en"
    assert _safe_locale_header("русский") == "en"
    # And any header value built from the helper is, by contract, ASCII.
    _safe_locale_header("привет").encode("ascii")


def test_case_insensitive() -> None:
    """``HE`` must work the same as ``he`` (case-insensitive whitelist)."""
    assert _safe_locale_header("HE") == "he"
    assert _safe_locale_header(" Ru ") == "ru"
