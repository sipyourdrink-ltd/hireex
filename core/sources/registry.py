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
import logging
import os
from uuid import UUID

from core.settings_store import load_user_settings
from core.sources.base import SourceAdapter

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


# Sources that default to ON when their key is absent from
# user_settings.json. MT-540: LinkedIn was previously grandfathered ON,
# but a fresh tenant without creds crashed every ingest cycle on
# ``adapter.initialize()``. The default set is now empty by design;
# operators that still want LinkedIn-on-install can opt in with
# ``HIREEX_LINKEDIN_GRANDFATHERED=true`` (one knob, no special-case
# code paths). All other sources stay default-OFF — symmetric posture.
_DEFAULT_ON: frozenset[str] = (
    frozenset({"linkedin"})
    if os.environ.get("HIREEX_LINKEDIN_GRANDFATHERED", "").lower()
    in {"1", "true", "yes", "on"}
    else frozenset()
)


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

    Adapters that accept ``user_id`` (e.g. LinkedIn, MT-115) receive it;
    legacy zero-arg constructors are unaffected.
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


def describe_sources(user_id: UUID | str | None = None) -> list[dict]:
    """Registry snapshot for the /sources catalog endpoint."""
    user = load_user_settings(user_id) if user_id else load_user_settings()
    flags = user.get("source_enabled") or {}
    out: list[dict] = []
    for name, cls in _REGISTRY.items():
        default_on = name in _DEFAULT_ON
        label = getattr(cls, "display_label", "") or name.replace("_", " ").title()
        out.append(
            {
                "name": name,
                "label": label,
                "requires_auth": bool(getattr(cls, "requires_auth", False)),
                "default_on": default_on,
                "enabled": bool(flags.get(name, default_on)),
            },
        )
    return out
