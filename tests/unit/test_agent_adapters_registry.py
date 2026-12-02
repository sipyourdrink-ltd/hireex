"""Unit tests for A-09 signal-source adapter registry.

Verifies the decorator round-trip, per-channel config gating, the
``not_implemented`` skip, and the duplicate-registration guard. The
seven concrete adapter modules are imported at module scope so the
decorators fire before any test runs.
"""

from __future__ import annotations

import pytest

from core.agents.adapters import (
    conf_speaker,
    employee_update,
    funding_rss,
    github_contributor,
    hn_who_hiring,
    x_post,
    yc_batch,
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
    yc_batch,
    funding_rss,
    hn_who_hiring,
    conf_speaker,
    x_post,
    github_contributor,
    employee_update,
)


def test_all_signal_sources_contains_seven_adapters() -> None:
    """The registry exposes every ticket-named channel exactly once."""
    sources = all_signal_sources()
    expected = {
        "yc_batch",
        "funding_rss",
        "hn_who_hiring",
        "conf_speaker",
        "x_post",
        "github_contributor",
        "employee_update",
    }
    assert expected.issubset(set(sources.keys()))


def test_enabled_adapters_skips_not_implemented_by_default() -> None:
    """Default config enables only the three reliable channels.

    ``conf_speaker`` / ``x_post`` / ``github_contributor`` /
    ``employee_update`` ship ``False`` in defaults because they depend
    on external keys or flaky upstreams — operators flip them on
    explicitly via ``[agent.signals]``.
    """
    cfg = AgentConfig()
    adapters = get_enabled_signal_adapters(cfg)
    kinds = {a.kind for a in adapters}
    # Defaults-off channels stay off until operator opts in.
    assert "employee_update" not in kinds
    assert "conf_speaker" not in kinds
    assert "x_post" not in kinds
    assert "github_contributor" not in kinds
    # Reliable trio is always enabled.
    for kind in ("yc_batch", "funding_rss", "hn_who_hiring"):
        assert kind in kinds


def test_enabled_adapters_respects_config_toggle() -> None:
    """Setting ``config.signals.yc_batch = False`` drops that channel."""
    cfg = AgentConfig(
        signals=AgentSignals(yc_batch=False),
    )
    adapters = get_enabled_signal_adapters(cfg)
    kinds = {a.kind for a in adapters}
    assert "yc_batch" not in kinds
    # Other defaults-on channels remain.
    assert "funding_rss" in kinds
    assert "hn_who_hiring" in kinds


def test_enabled_adapters_opt_in_flips_back() -> None:
    """Operator override: setting a defaults-off channel to ``True`` re-enables it."""
    cfg = AgentConfig(
        signals=AgentSignals(conf_speaker=True),
    )
    adapters = get_enabled_signal_adapters(cfg)
    kinds = {a.kind for a in adapters}
    assert "conf_speaker" in kinds


def test_duplicate_registration_raises() -> None:
    """A second ``@register_signal_source`` on the same ``kind`` is fatal."""

    class _Dup:
        kind = "yc_batch"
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
    snapshot.pop("yc_batch", None)
    after = all_signal_sources()
    assert "yc_batch" in after
    assert before["yc_batch"] is after["yc_batch"]
