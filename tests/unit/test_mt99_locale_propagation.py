"""MT-99 — UI locale rides the wire to the API on every request.

The frontend sets a ``hireex-locale`` cookie when the user picks a
language, then reads the cookie back in ``request<T>()``,
``autoProfile``, and ``classifyArchetype`` to attach an
``Accept-Language`` header. The Python side already resolves the cookie
> header > default per :func:`core.i18n.locale_from_request`; this test
pins both halves of that contract.

We assert two things:

1. The web ``request<T>`` helper sources the locale from the cookie
   (read by ``readLocaleCookie``) and forwards it as
   ``Accept-Language``. A static read of the source file is sufficient.
2. The server-side resolver favours the cookie when both header and
   cookie are present (the cookie reflects an explicit user choice;
   the header reflects OS preference and frequently disagrees).
"""

from __future__ import annotations

from pathlib import Path

from core.i18n import locale_from_request

_API_TS = Path(__file__).resolve().parents[2] / "web" / "src" / "lib" / "api.ts"


def test_request_helper_reads_locale_cookie_and_sets_header() -> None:
    """``request<T>()`` must wire ``hireex-locale`` cookie → ``Accept-Language``."""
    src = _API_TS.read_text(encoding="utf-8")
    assert "readLocaleCookie" in src, (
        "MT-99: ``readLocaleCookie`` helper must exist in web/src/lib/api.ts"
    )
    assert "Accept-Language" in src, (
        "MT-99: ``request<T>`` must forward an ``Accept-Language`` header"
    )
    # The multipart fetches (autoProfile, classifyArchetype) bypass the
    # ``request<T>`` helper, so they must each carry their own header.
    assert src.count("Accept-Language") >= 3, (
        "MT-99: locale must propagate through ``request<T>``, ``autoProfile``, "
        "and ``classifyArchetype`` — three separate header writes."
    )


def test_resolver_prefers_cookie_over_header() -> None:
    """When both signals are present, the cookie wins (explicit choice)."""
    locale = locale_from_request("en-US,en;q=0.9", "ru")
    assert locale == "ru"


def test_resolver_falls_back_to_header_without_cookie() -> None:
    """No cookie ⇒ honour the browser's ``Accept-Language`` if supported.

    MT-237 follow-up: the resolver now ships en/ru/he only, so the
    test asserts a still-supported locale. An unsupported header
    value should fall back to the default (covered separately).
    """
    locale = locale_from_request("he-IL,he;q=0.9,en;q=0.5", None)
    assert locale.startswith("he")


def test_resolver_falls_back_to_default_on_empty_input() -> None:
    """No signal at all ⇒ resolver returns the configured default locale."""
    locale = locale_from_request("", None)
    assert isinstance(locale, str)
    assert locale != ""
