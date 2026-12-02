"""Tiny locale-aware string loader for backend transactional copy.

Reads the JSON files committed under ``web/messages/<lang>/email.json``
(MT-18). Used by ``api.routes.auth`` and ``api.routes.onboarding`` to
pick the magic-link / welcome / shortlist-ready subject + body that
matches the visitor's ``Accept-Language`` header (or the
``hireex-locale`` cookie next-intl stamps on the frontend).

This module is deliberately small: it loads all five catalogs once at
import time, falls back to English on any miss, and exposes a single
``t(lang, key, **vars)`` function that supports the ICU-flavoured
``{name}`` placeholders the next-intl frontend uses. We do not ship a
full ICU MessageFormat parser here — backend strings use simple
named-placeholder interpolation only, which keeps the helper
dependency-free.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Final

log = logging.getLogger(__name__)

# Single source-of-truth list. Mirrors `web/src/i18n/config.ts`.
# MT-237 follow-up: ES/PL dropped from the supported set.
SUPPORTED_LOCALES: Final[tuple[str, ...]] = ("en", "ru", "he")
DEFAULT_LOCALE: Final[str] = "en"

# Locate `web/messages/` relative to this file. The repo layout is
# `<repo>/core/i18n/messages.py` and `<repo>/web/messages/<lang>/...`,
# so two `parent` calls land on the repo root.
# excluded-pending-rewrite: ``web/`` is removed, so these catalogs are
# missing until a rewrite restores the backend email copy. Until then
# ``t()`` logs every lookup at ERROR and returns the raw key; under tests
# it raises :class:`MissingMessageError` instead (see ``_strict_lookups``).
_REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[2]
_MESSAGES_ROOT: Final[Path] = _REPO_ROOT / "web" / "messages"

# Namespaces the backend reads. We do not load `app.json` /
# `marketing.json` server-side — those only matter to the frontend.
_BACKEND_NAMESPACES: Final[tuple[str, ...]] = ("email",)

_CATALOG: dict[str, dict[str, Any]] = {}

# ``1``/``true`` forces a missing key to raise; ``0``/``false`` forces the
# logged raw-key fallback. Unset: raise only while pytest runs a test.
_STRICT_ENV: Final[str] = "HIREEX_I18N_STRICT"


class MissingMessageError(LookupError):
    """Raised by :func:`t` for a missing key when lookups are strict."""


def _strict_lookups() -> bool:
    """Return whether a missing key must raise instead of falling back."""
    raw = os.environ.get(_STRICT_ENV, "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return "PYTEST_CURRENT_TEST" in os.environ


def _load_catalog() -> dict[str, dict[str, Any]]:
    """Read every ``<locale>/<namespace>.json`` once at import time.

    Returns:
        Nested dict ``{locale: {namespace_key: value}}`` where the
        namespace name is flattened into the key path
        (e.g. ``"magic_link_subject"``). The frontend's `email.json`
        is shallow so a flat dict is enough — no JSON-pointer lookups.

    Missing files are logged but not fatal; the lookup falls back to
    English and ultimately to the raw key, so a partially shipped
    locale degrades gracefully.
    """
    out: dict[str, dict[str, Any]] = {}
    for locale in SUPPORTED_LOCALES:
        merged: dict[str, Any] = {}
        for ns in _BACKEND_NAMESPACES:
            path = _MESSAGES_ROOT / locale / f"{ns}.json"
            try:
                merged.update(json.loads(path.read_text(encoding="utf-8")))
            except FileNotFoundError:
                log.warning("i18n catalog missing: %s", path)
            except json.JSONDecodeError as exc:
                log.exception("i18n catalog invalid JSON %s: %s", path, exc)
        out[locale] = merged
    return out


_CATALOG = _load_catalog()


def resolve_locale(raw: str | None) -> str:
    """Coerce a raw locale-ish string to one of ``SUPPORTED_LOCALES``.

    Accepts the BCP-47 prefix (``ru-RU`` → ``ru``) plus bare slugs.
    Falls back to ``DEFAULT_LOCALE`` for empty / unknown values.
    """
    if not raw:
        return DEFAULT_LOCALE
    primary = raw.strip().lower().split("-", 1)[0]
    if primary in SUPPORTED_LOCALES:
        return primary
    return DEFAULT_LOCALE


def locale_from_request(
    accept_language: str | None,
    cookie_value: str | None,
) -> str:
    """Pick a locale for an inbound HTTP request.

    Cookie wins over ``Accept-Language`` because the user's explicit
    pick on the frontend is the strongest signal. Otherwise we fall
    through to header parsing and finally the default.
    """
    if cookie_value and cookie_value in SUPPORTED_LOCALES:
        return cookie_value
    if not accept_language:
        return DEFAULT_LOCALE
    # Naive q-value-agnostic parse: take the first comma-separated token
    # whose primary tag is one we ship. Good enough for transactional
    # email — exact ranking would not change the outcome here.
    for raw in accept_language.split(","):
        candidate = resolve_locale(raw.split(";", 1)[0])
        if candidate != DEFAULT_LOCALE or raw.strip().lower().startswith("en"):
            return candidate
    return DEFAULT_LOCALE


def t(lang: str, key: str, **vars: Any) -> str:
    """Return the formatted message for ``(lang, key)`` with placeholders.

    Args:
        lang: Locale slug; falls back to ``DEFAULT_LOCALE`` when unknown.
        key: Flat key into the loaded ``email.json`` catalog.
        **vars: Optional placeholders for simple ``{name}`` substitution.

    Returns:
        The localised string, or the English fallback, or the key itself
        as a last resort (logged at ERROR). ``str.format`` is wrapped so
        a malformed placeholder does not bubble up — we log and return
        the raw template instead.

    Raises:
        MissingMessageError: The key is in no catalog and lookups are
            strict (under pytest, or ``HIREEX_I18N_STRICT=1``).
    """
    locale = lang if lang in SUPPORTED_LOCALES else DEFAULT_LOCALE
    template = _CATALOG.get(locale, {}).get(key)
    if template is None:
        # Fallback to English so an untranslated key still ships text.
        template = _CATALOG.get(DEFAULT_LOCALE, {}).get(key)
    if template is None:
        if _strict_lookups():
            raise MissingMessageError(f"i18n key missing: {key}")
        log.error("i18n key missing: %s", key)
        return key
    if not vars:
        return str(template)
    try:
        return str(template).format(**vars)
    except (KeyError, IndexError, ValueError) as exc:
        log.warning("i18n format error for %s/%s: %s", locale, key, exc)
        return str(template)
