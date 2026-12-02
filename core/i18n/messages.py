"""Tiny locale-aware string loader for backend transactional copy.

Reads the JSON catalogs shipped with the backend under
``core/i18n/catalogs/<lang>/email.json``. Used by ``api.routes.auth``,
``api.routes.onboarding``, ``api.routes.admin.invitations``,
``core.admin.email_client`` and ``core.maintenance.daily_shortlist_mail``
to pick the subject + body that matches the visitor's
``Accept-Language`` header (or the ``hireex-locale`` cookie).

This module is deliberately small: it loads every catalog once at
import time, falls back to English for a key a locale lacks, and
exposes a single ``t(lang, key, **vars)`` function that supports simple
``{name}`` placeholders. We do not ship a full ICU MessageFormat parser
here — backend strings use named-placeholder interpolation only, which
keeps the helper dependency-free.

Every key in :data:`EMAIL_KEYS` must be present in every locale; a
missing catalog file or key fails at import time instead of mailing the
raw key to a user. A key outside the catalogs is logged at ERROR and
returned as-is; under tests (or ``HIREEX_I18N_STRICT=1``) it raises
:class:`MissingMessageError` instead.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Final

log = logging.getLogger(__name__)

# MT-237 follow-up: ES/PL dropped from the supported set.
SUPPORTED_LOCALES: Final[tuple[str, ...]] = ("en", "ru", "he")
DEFAULT_LOCALE: Final[str] = "en"

# Catalogs live next to this module so they ship inside the ``core``
# package (wheel and container image alike).
CATALOG_ROOT: Final[Path] = Path(__file__).resolve().parent / "catalogs"

# Namespaces the backend reads.
_BACKEND_NAMESPACES: Final[tuple[str, ...]] = ("email",)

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


# Keys the backend mail code looks up. ``tests/unit/test_i18n_catalogs.py``
# keeps this set equal to the keys used at the call sites.
EMAIL_KEYS: Final[frozenset[str]] = frozenset(
    {
        "magic_link_subject",
        "magic_link_body_intro",
        "shortlist_ready_subject",
        "welcome_subject",
        "invite_pending_subject",
        "invite_pending_body",
        "invite_pending_eyebrow",
        "invite_approved_subject",
        "invite_approved_body",
        "decline_polite_subject",
        "decline_polite_body",
        "decline_polite_eyebrow",
    }
)


def _load_catalog(root: Path = CATALOG_ROOT) -> dict[str, dict[str, Any]]:
    """Read every ``<locale>/<namespace>.json`` under ``root``.

    Returns:
        Nested dict ``{locale: {key: value}}``. The catalogs are shallow,
        so a flat dict per locale is enough.

    Raises:
        RuntimeError: a catalog file is missing or invalid, or a locale
            lacks one of :data:`EMAIL_KEYS`.
    """
    out: dict[str, dict[str, Any]] = {}
    for locale in SUPPORTED_LOCALES:
        merged: dict[str, Any] = {}
        for ns in _BACKEND_NAMESPACES:
            path = root / locale / f"{ns}.json"
            try:
                merged.update(json.loads(path.read_text(encoding="utf-8")))
            except (FileNotFoundError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"i18n catalog unreadable: {path}: {exc}") from exc
        missing = sorted(EMAIL_KEYS - merged.keys())
        if missing:
            raise RuntimeError(
                f"i18n catalog {locale} lacks keys: {', '.join(missing)}"
            )
        out[locale] = merged
    return out


_CATALOG: dict[str, dict[str, Any]] = _load_catalog()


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
        The localised string, or the English fallback. A key outside the
        catalogs (never one of :data:`EMAIL_KEYS`, which the loader
        guarantees) returns the key itself, logged at ERROR, so a caller
        can detect the miss. ``str.format`` is wrapped so a malformed
        placeholder does not bubble up — we log and return the raw
        template instead.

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
