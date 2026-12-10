"""Backend i18n surface (MT-18).

Re-exports the small public helpers from ``messages.py`` so callers do
``from core.i18n import t, resolve_locale`` without reaching into the
sub-module. The helpers read the backend's own JSON catalogs under
``core/i18n/catalogs/<lang>/email.json``.
"""

from __future__ import annotations

from core.i18n.messages import (
    DEFAULT_LOCALE,
    SUPPORTED_LOCALES,
    locale_from_request,
    resolve_locale,
    t,
)

__all__ = [
    "DEFAULT_LOCALE",
    "SUPPORTED_LOCALES",
    "locale_from_request",
    "resolve_locale",
    "t",
]
