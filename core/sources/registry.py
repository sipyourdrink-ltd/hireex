"""Central source-adapter registry.

Every provider module registers its adapter class at import time via
``@register_source``. The ingest flow calls ``get_enabled_adapters()``
to fan out over the currently-configured provider set.

The enabled-set is the user's ``source_enabled`` mapping persisted in
the ``user_settings`` table (MT-50; written by the /settings UI).
Callers MUST thread ``user_id`` so per-tenant toggles are honored —
zero-arg calls fall back to ``_DEFAULTS`` (admin) and emit a warning so
multi-tenant regressions are grep-able (MT-112).
"""

from __future__ import annotations

import inspect
import json
import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import text

from core.settings_store import load_user_settings
from core.sources.base import SourceAdapter

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

_REGISTRY: dict[str, type[SourceAdapter]] = {}


def register_source(cls: type[SourceAdapter]) -> type[SourceAdapter]:
    """Class decorator. Key = ``cls.source_name``.

    Resolves ``source_name`` statically — no adapter instance is ever
    constructed at import time. Walks the MRO (via
    :func:`inspect.getattr_static`) so subclasses can inherit the attribute
    from a base. ``property`` descriptors are rejected because they'd force
    instantiation to resolve; this is the fix for bug B#6.

    Raises:
        TypeError: When ``source_name`` is missing, ``None``, a ``property``,
            or anything other than a non-empty ``str``. The message asks the
            adapter author to declare ``source_name: ClassVar[str]``.
    """
    name = inspect.getattr_static(cls, "source_name", None)
    if name is None or isinstance(name, property):
        raise TypeError(
            f"register_source: {cls.__name__} is missing a static "
            "``source_name`` class attribute. Declare it as "
            '``source_name: ClassVar[str] = "..."`` on the class body — '
            "property/instance attributes are rejected so registration never "
            "has to instantiate the adapter.",
        )
    if not isinstance(name, str) or not name:
        raise TypeError(
            f"register_source: {cls.__name__}.source_name must be a non-empty "
            f"str, got {type(name).__name__!r}={name!r}.",
        )
    if name in _REGISTRY:
        log.debug("re-registering source %s (hot reload?)", name)
    _REGISTRY[name] = cls
    return cls


def all_sources() -> dict[str, type[SourceAdapter]]:
    """Return a shallow copy of the full registry."""
    return dict(_REGISTRY)


# Sources that default to ON when their key is absent from the user's
# ``source_enabled`` mapping. Empty by design: every source is
# default-OFF until the tenant (or ``core.settings_store._DEFAULTS``)
# turns it on, so a fresh install never calls an upstream it did not
# opt into.
_DEFAULT_ON: frozenset[str] = frozenset()


def get_enabled_names(user_id: UUID | str | None = None) -> list[str]:
    """Names enabled in this user's settings, in registration order.

    Args:
        user_id: Owner of the run. ``None`` falls back to admin defaults
            (MT-112: multi-tenant call sites must thread the real id).
    """
    user = load_user_settings(user_id) if user_id else load_user_settings()
    flags = user.get("source_enabled") or {}
    out: list[str] = []
    for name in _REGISTRY:
        default = name in _DEFAULT_ON
        if bool(flags.get(name, default)):
            out.append(name)
    return out


def get_enabled_adapters(
    user_id: UUID | str | None = None,
) -> list[SourceAdapter]:
    """Instantiate enabled adapters in registration order.

    Adapters that accept ``user_id`` (MT-115) receive it; zero-arg
    constructors are unaffected.
    """
    out: list[SourceAdapter] = []
    for name in get_enabled_names(user_id=user_id):
        cls = _REGISTRY[name]
        try:
            sig = inspect.signature(cls.__init__)
            accepts_user = "user_id" in sig.parameters
        except (TypeError, ValueError):
            accepts_user = False
        out.append(cls(user_id=user_id) if accepts_user and user_id else cls())
    return out


def _enabled_flags(raw: Any) -> dict[str, Any]:
    """Decode one ``user_settings.source_enabled`` value (jsonb or text)."""
    if isinstance(raw, (str, bytes, bytearray)):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


async def instance_enabled_sources(session: AsyncSession) -> list[str]:
    """Shipped job sources that at least one active user has turned on.

    Cross-tenant background work (the URL re-verify sweep) contacts only
    these: a source no user enabled is never fetched, and neither is a
    source outside :data:`core.sources.attribution.SOURCE_NAMES` (the
    reviewed set this build ships), whatever a settings row holds. Only an
    explicit JSON ``true`` counts as enabled.

    ``session`` must see every ``user_settings`` row: the maintenance role
    (BYPASSRLS) or a session stamped with the RLS admin context.

    Returns:
        Source names in :data:`SOURCE_NAMES` order; empty when none is on.
    """
    from core.sources.attribution import SOURCE_NAMES

    rows = await session.execute(
        text(
            "SELECT s.source_enabled FROM user_settings s "
            "JOIN users u ON u.id = s.user_id "
            "WHERE u.deleted_at IS NULL",
        ),
    )
    enabled: set[str] = set()
    for (raw,) in rows.all():
        enabled.update(name for name, on in _enabled_flags(raw).items() if on is True)
    return [name for name in SOURCE_NAMES if name in enabled]


def describe_sources(user_id: UUID | str | None = None) -> list[dict]:
    """Registry snapshot for the /sources catalog endpoint.

    Only the job sources this build ships
    (:data:`core.sources.attribution.SOURCE_NAMES`). Each row carries
    ``id`` (= ``name``), ``display_name`` (the provider's name, as used in
    attribution), ``label`` (the adapter's label), ``enabled``, ``needs_key``
    (= ``requires_auth``), ``default_on`` and the plain-text ``attribution``
    a UI shows next to the source.
    """
    from core.sources.attribution import SOURCE_ATTRIBUTION, SOURCE_NAMES

    user = load_user_settings(user_id) if user_id else load_user_settings()
    flags = user.get("source_enabled") or {}
    out: list[dict] = []
    for name, cls in _REGISTRY.items():
        if name not in SOURCE_NAMES:
            continue
        default_on = name in _DEFAULT_ON
        label = getattr(cls, "display_label", "") or SOURCE_NAMES[name]
        needs_key = bool(getattr(cls, "requires_auth", False))
        out.append(
            {
                "id": name,
                "name": name,
                "display_name": SOURCE_NAMES[name],
                "label": label,
                "enabled": bool(flags.get(name, default_on)),
                "needs_key": needs_key,
                "requires_auth": needs_key,
                "default_on": default_on,
                "attribution": SOURCE_ATTRIBUTION.get(name, ""),
            },
        )
    return out
