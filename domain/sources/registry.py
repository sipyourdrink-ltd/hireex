"""The pluggable adapter registry for public job sources.

This module is the extension point: a new adapter becomes available by calling
:func:`register_adapter` with an :class:`AdapterEntry`, or by dropping a module
into ``domain/sources/`` that exposes a module-level ``SOURCES`` iterable of
entries. Discovery imports such modules lazily on the first registry read, so a
plugin's own imports are not executed at package import time.

An entry carries the public metadata the API and the settings UI need (``name``,
``label``, ``description``, ``base_url``, ``slug_pattern``, ``feed_boards``,
``enabled_by_default``) and a ``factory`` that turns a ``SourceRuntime`` into an
adapter instance. An entry without a factory is still listed, but it is reported
as unavailable with ``unavailable_reason`` so a client can show it disabled
instead of silently omitting it. ``slug_pattern`` (board slugs) and
``feed_boards`` (feed values) declare the Settings board kind; an entry with
neither takes a bare request.

Registration order is preserved; the four built-in adapters are registered last
in this module so a plugin cannot shadow them by accident. Nothing here performs
I/O at import time, and nothing enumerates boards.
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("hireex.sources.registry")

ADAPTER_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
MAX_DESCRIPTION_LENGTH = 280
MAX_LABEL_LENGTH = 80

# Modules shipped by the repository itself; discovery does not import these.
_BUILTIN_MODULES = frozenset(
    {
        "__init__",
        "airtable",
        "base",
        "registry",
        "ats",
        "remoteok",
        "rippling",
        "signals",
        "smartrecruiters",
        "workable",
    }
)
_PACKAGE = "domain.sources"

# Adapter construction can legitimately fail for a plugin that targets an older
# runtime; such an entry is still listed, but as unavailable with a reason.
_entries: dict[str, AdapterEntry] = {}
_builtin_names: tuple[str, ...] = ()
_discovered = False


@dataclass(frozen=True, slots=True)
class AdapterEntry:
    """One public source adapter and the metadata clients render for it.

    ``factory`` receives a ``SourceRuntime`` and returns a ``SourceAdapter``.
    ``None`` means the adapter is registered but not runnable here; clients see
    ``available=False`` plus ``unavailable_reason``.

    The board kind is declared, never inferred from the name: an entry with
    ``slug_pattern`` takes board slugs, an entry with ``feed_boards`` takes
    feed values, and an entry with neither takes a bare request (the RemoteOK
    shape). The two are mutually exclusive.
    """

    name: str
    label: str
    description: str = ""
    base_url: str | None = None
    slug_pattern: str | None = None
    enabled_by_default: bool = False
    factory: Callable[[Any], Any] | None = None
    unavailable_reason: str | None = None
    feed_boards: bool = False

    @property
    def available(self) -> bool:
        return self.factory is not None

    def build(self, runtime: Any) -> Any:
        if self.factory is None:
            raise ValueError(
                f"{self.name} is not available: {self.unavailable_reason or 'no adapter'}"
            )
        return self.factory(runtime)


def _validate(entry: object) -> AdapterEntry:
    if not isinstance(entry, AdapterEntry):
        raise TypeError("registry entries must be AdapterEntry instances")
    if not ADAPTER_NAME.fullmatch(entry.name):
        raise ValueError(f"adapter name is malformed: {entry.name!r}")
    if not entry.label or entry.label != entry.label.strip():
        raise ValueError(f"adapter {entry.name} needs a non-empty label")
    if len(entry.label) > MAX_LABEL_LENGTH:
        raise ValueError(f"adapter {entry.name} label is too long")
    if len(entry.description) > MAX_DESCRIPTION_LENGTH:
        raise ValueError(f"adapter {entry.name} description is too long")
    if entry.factory is None and not entry.unavailable_reason:
        raise ValueError(f"adapter {entry.name} needs a reason when it is unavailable")
    if entry.feed_boards and entry.slug_pattern is not None:
        raise ValueError(
            f"adapter {entry.name} cannot take both feed boards and a slug pattern"
        )
    return entry


def _store(entry: AdapterEntry, *, replace: bool) -> AdapterEntry:
    validated = _validate(entry)
    if validated.name in _entries and not replace:
        raise ValueError(f"adapter already registered: {validated.name}")
    _entries[validated.name] = validated
    return validated


def register_adapter(entry: AdapterEntry, *, replace: bool = False) -> AdapterEntry:
    """Register an adapter entry; refuse to shadow an existing name by default."""

    _ensure_discovered()
    return _store(entry, replace=replace)


def unregister_adapter(name: str) -> bool:
    """Remove a registered adapter; returns whether it was present."""

    return _entries.pop(name, None) is not None


def _discover_plugins() -> None:
    package = importlib.import_module(_PACKAGE)
    for module in pkgutil.iter_modules(package.__path__):
        if module.name in _BUILTIN_MODULES or module.name.startswith("_"):
            continue
        try:
            loaded = importlib.import_module(f"{_PACKAGE}.{module.name}")
        except Exception:  # noqa: BLE001 - a broken plugin must not hide the others
            logger.warning("job-source plugin %s could not be imported", module.name, exc_info=True)
            continue
        candidates = getattr(loaded, "SOURCES", None)
        if not isinstance(candidates, Iterable):
            continue
        for entry in candidates:
            try:
                register_adapter(entry)
            except (TypeError, ValueError):
                logger.warning("job-source plugin %s declared an invalid entry", module.name)


def _ensure_discovered() -> None:
    global _discovered
    if not _discovered:
        _discovered = True
        _discover_plugins()


def list_adapters() -> tuple[AdapterEntry, ...]:
    """Every registered adapter in registration order, built-ins included."""

    _ensure_discovered()
    return tuple(_entries.values())


def list_sources() -> tuple[AdapterEntry, ...]:
    """Alias for :func:`list_adapters`, named for the public API."""

    return list_adapters()


def get_adapter(name: str) -> AdapterEntry | None:
    _ensure_discovered()
    return _entries.get(name) if isinstance(name, str) else None


def adapter_names() -> tuple[str, ...]:
    return tuple(entry.name for entry in list_adapters())


def builtin_adapter_names() -> tuple[str, ...]:
    """The shipped built-in names in registration order, without discovery.

    Reading this never imports plugin modules; it reports only the entries
    :func:`_register_builtins` stored at registry import time, so callers that
    need the fixed shipped set do not trigger plugin discovery as a side
    effect.
    """

    return _builtin_names


def needs_boards(entry: AdapterEntry) -> bool:
    """Whether :class:`AdapterEntry` takes a board list in Settings.

    Slug boards come from ``slug_pattern``; feed boards from ``feed_boards``.
    A bare entry takes no board list and is requested once, as RemoteOK is.
    """

    return entry.slug_pattern is not None or entry.feed_boards


def _lazy(module: str, attribute: str) -> Callable[[Any], Any]:
    def factory(runtime: Any) -> Any:
        adapter_class = getattr(importlib.import_module(module), attribute)
        return adapter_class(runtime)

    return factory


def _register_builtins() -> None:
    global _builtin_names
    names: list[str] = []
    for entry in (
        AdapterEntry(
            name="greenhouse",
            label="Greenhouse",
            description="Public job boards hosted by Greenhouse.",
            base_url="https://boards-api.greenhouse.io",
            slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
            enabled_by_default=False,
            factory=_lazy("domain.sources.ats", "GreenhouseAdapter"),
        ),
        AdapterEntry(
            name="lever",
            label="Lever",
            description="Public job postings hosted by Lever.",
            base_url="https://api.lever.co",
            slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
            enabled_by_default=False,
            factory=_lazy("domain.sources.ats", "LeverAdapter"),
        ),
        AdapterEntry(
            name="ashby",
            label="Ashby",
            description="Public job boards hosted by Ashby.",
            base_url="https://api.ashbyhq.com",
            slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}(?:\\.[A-Za-z0-9][A-Za-z0-9_-]{0,63})*",
            enabled_by_default=False,
            factory=_lazy("domain.sources.ats", "AshbyAdapter"),
        ),
        AdapterEntry(
            name="remoteok",
            label="RemoteOK",
            description="The public RemoteOK feed; no board slug is needed.",
            base_url="https://remoteok.com",
            slug_pattern=None,
            enabled_by_default=False,
            factory=_lazy("domain.sources.remoteok", "RemoteOkAdapter"),
        ),
        AdapterEntry(
            name="smartrecruiters",
            label="SmartRecruiters",
            description="Public postings hosted by SmartRecruiters.",
            base_url="https://api.smartrecruiters.com",
            slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
            enabled_by_default=False,
            factory=_lazy("domain.sources.smartrecruiters", "SmartRecruitersAdapter"),
        ),
        AdapterEntry(
            name="workable",
            label="Workable",
            description="Public careers widgets hosted by Workable.",
            base_url="https://apply.workable.com",
            slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
            enabled_by_default=False,
            factory=_lazy("domain.sources.workable", "WorkableAdapter"),
        ),
        AdapterEntry(
            name="rippling",
            label="Rippling",
            description="Public ATS boards hosted by Rippling.",
            base_url="https://api.rippling.com",
            slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
            enabled_by_default=False,
            factory=_lazy("domain.sources.rippling", "RipplingAdapter"),
        ),
        AdapterEntry(
            name="airtable",
            label="Airtable shared view",
            description=(
                "An owner-curated Airtable job list read through the API; "
                "requires AIRTABLE_API_KEY."
            ),
            base_url="https://api.airtable.com",
            slug_pattern=None,
            enabled_by_default=False,
            factory=_lazy("domain.sources.airtable", "AirtableAdapter"),
            feed_boards=True,
        ),
    ):
        _store(entry, replace=False)
        names.append(entry.name)
    _builtin_names = tuple(names)


_register_builtins()

__all__ = [
    "ADAPTER_NAME",
    "AdapterEntry",
    "adapter_names",
    "builtin_adapter_names",
    "get_adapter",
    "list_adapters",
    "list_sources",
    "needs_boards",
    "register_adapter",
    "unregister_adapter",
]
