"""Backend i18n surface (MT-18).

Re-exports the small public helpers from ``messages.py`` so callers do
``from core.i18n import t, resolve_locale`` without reaching into the
sub-module. The helpers read the same JSON catalogs that
``next-intl`` consumes on the frontend
(``web/messages/<lang>/email.json``) so transactional copy stays in
sync between Resend templates and FastAPI route handlers.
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
