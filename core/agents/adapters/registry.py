"""Adapter registration for the seven blueprint §4 signal channels.

Every concrete adapter in this package decorates its class with
``@register_signal_source`` at import time. The coordinator (A-14) calls
:func:`get_enabled_signal_adapters` to get a live, config-gated list of
instances; :func:`all_signal_sources` exposes the raw registry for tests
and introspection.

The registry key is ``cls.kind``. Duplicate kinds are a hard error —
collisions would silently overwrite each other otherwise.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.agents.adapters.base import SignalSourceAdapter
    from core.agents.config import AgentConfig

_REGISTRY: dict[str, type[SignalSourceAdapter]] = {}


def register_signal_source(
    cls: type[SignalSourceAdapter],
) -> type[SignalSourceAdapter]:
    """Class decorator keyed by ``cls.kind``.

    Reads ``kind`` from the class dict first so uninstantiable shells
    (e.g. classes whose ``__init__`` needs config) can still register.
    Falls back to instantiating a default-arg instance only when the
    class does not declare ``kind`` as a ClassVar attribute.
    """
    kind = cls.__dict__.get("kind") or cls().kind
    if kind in _REGISTRY:
        raise RuntimeError(f"duplicate signal source: {kind}")
    _REGISTRY[kind] = cls
    return cls


def all_signal_sources() -> dict[str, type[SignalSourceAdapter]]:
    """Return a shallow copy of the registry — safe for test asserts."""
    return dict(_REGISTRY)


def get_enabled_signal_adapters(
    config: AgentConfig,
) -> list[SignalSourceAdapter]:
    """Instantiate adapters enabled by ``config`` and not ``not_implemented``.

    Per-channel toggles live under ``config.signals.<kind>`` (see
    :class:`core.agents.config.AgentSignals`). Missing attributes default
    to enabled so new adapters don't regress when config is stale. The
    ``cls.enabled`` ClassVar is a second kill-switch; an instance
    carrying ``not_implemented=True`` is silently skipped so the
    coordinator can log ``signal_channel_unavailable`` once per boot.
    """
    signals_cfg = getattr(config, "signals", None)
    out: list[SignalSourceAdapter] = []
    for kind, cls in _REGISTRY.items():
        inst = cls()
        if getattr(inst, "not_implemented", False):
            continue
        flag = getattr(signals_cfg, kind, True) if signals_cfg is not None else True
        if flag and getattr(cls, "enabled", True):
            out.append(inst)
    return out


def _reset_registry_for_tests() -> None:
    """Drop the registry. Test-only helper — production code never calls."""
    _REGISTRY.clear()


__all__ = (
    "all_signal_sources",
    "get_enabled_signal_adapters",
    "register_signal_source",
)
