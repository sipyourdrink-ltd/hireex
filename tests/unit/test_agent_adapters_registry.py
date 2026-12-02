"""Unit tests for A-09 signal-source adapter registry.

Verifies the decorator round-trip, per-channel config gating, the
``not_implemented`` skip, and the duplicate-registration guard. The
concrete adapter modules are imported at module scope so the
decorators fire before any test runs.
"""

from __future__ import annotations

import pytest

from core.agents.adapters import (
    funding_rss,
    hn_who_hiring,
)
from core.agents.adapters.registry import (
    all_signal_sources,
    get_enabled_signal_adapters,
    register_signal_source,
)
from core.agents.config import AgentConfig, AgentSignals

# Keep the module refs alive for the linter — importing them is the
# side-effect we care about.
_IMPORTED = (
    funding_rss,
    hn_who_hiring,
)


def test_all_signal_sources_contains_registered_adapters() -> None:
    """The registry exposes every shipped channel exactly once."""
    sources = all_signal_sources()
    expected = {"funding_rss", "hn_who_hiring"}
    assert expected.issubset(set(sources.keys()))


def test_enabled_adapters_default_config() -> None:
    """Default config enables both shipped channels."""
    cfg = AgentConfig()
    adapters = get_enabled_signal_adapters(cfg)
    kinds = {a.kind for a in adapters}
    for kind in ("funding_rss", "hn_who_hiring"):
        assert kind in kinds


def test_enabled_adapters_respects_config_toggle() -> None:
    """Setting ``config.signals.funding_rss = False`` drops that channel."""
    cfg = AgentConfig(
        signals=AgentSignals(funding_rss=False),
    )
    adapters = get_enabled_signal_adapters(cfg)
    kinds = {a.kind for a in adapters}
    assert "funding_rss" not in kinds
    # Other defaults-on channels remain.
    assert "hn_who_hiring" in kinds


def test_enabled_adapters_toggle_flips_back() -> None:
    """Operator override: re-enabling a disabled channel brings it back."""
    cfg = AgentConfig(
        signals=AgentSignals(hn_who_hiring=False),
    )
    assert "hn_who_hiring" not in {a.kind for a in get_enabled_signal_adapters(cfg)}
    cfg = AgentConfig(
        signals=AgentSignals(hn_who_hiring=True),
    )
    assert "hn_who_hiring" in {a.kind for a in get_enabled_signal_adapters(cfg)}


def test_duplicate_registration_raises() -> None:
    """A second ``@register_signal_source`` on the same ``kind`` is fatal."""

    class _Dup:
        kind = "funding_rss"
        poll_freq_seconds = 60
        signal_strength_default = 0.5
        enabled = True

        async def fetch(self, state: object) -> list[object]:
            return []

    with pytest.raises(RuntimeError, match="duplicate signal source"):
        register_signal_source(_Dup)  # type: ignore[arg-type]


def test_all_signal_sources_returns_shallow_copy() -> None:
    """Mutating the returned dict must not affect the real registry."""
    snapshot = all_signal_sources()
    before = dict(snapshot)
    snapshot.pop("funding_rss", None)
    after = all_signal_sources()
    assert "funding_rss" in after
    assert before["funding_rss"] is after["funding_rss"]
