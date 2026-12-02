"""T-507 — coordinator boot probe emits ``tavily.ready`` / ``tavily.unavailable``.

These tests drive :meth:`Coordinator.boot` through a stubbed boot-probe
and assert the audit log carries exactly one of the two Tavily ground-
truth events per boot. No live Tavily call is made — the probe resolves
through the key resolver only.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.agents.boot_schemas import BootPlan, SeedCompany
from core.agents.config import AgentConfig, AgentTools
from core.agents.coordinator import Coordinator
from core.agents.scheduler import PriorityScheduler

pytestmark = pytest.mark.asyncio

_USER = "00000000-0000-0000-0000-0000000000bb"


def _user_key(monkeypatch: pytest.MonkeyPatch, key: str | None) -> None:
    """Store ``key`` as the coordinator user's own Tavily key."""
    from core import settings_store

    def _load(user_id: object | None = None) -> dict[str, Any]:
        return {"tavily_api_key": key} if user_id else {}

    monkeypatch.setattr(settings_store, "load_user_settings", _load)


class _AuditSpy:
    """Records every ``audit.write`` call for later assertion."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def write(
        self,
        *,
        event: str,
        ref_ids: dict[str, Any] | None = None,
        outputs: dict[str, Any] | None = None,
        session_id: Any = None,
        **_ignored: Any,
    ) -> None:
        self.events.append(
            {
                "event": event,
                "ref_ids": dict(ref_ids or {}),
                "outputs": dict(outputs or {}) if outputs else None,
                "session_id": session_id,
            },
        )


class _NullSession:
    async def __aenter__(self) -> _NullSession:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def flush(self) -> None:
        return None


def _session_factory() -> _NullSession:
    return _NullSession()


def _make_coord(
    cfg: AgentConfig,
    spy: _AuditSpy,
) -> tuple[Coordinator, PriorityScheduler]:
    sched = PriorityScheduler(config=cfg)
    coord = Coordinator(
        config=cfg,
        backend=object(),  # type: ignore[arg-type]
        state=object(),  # type: ignore[arg-type]
        scheduler=sched,
        audit=spy,  # type: ignore[arg-type]
        session_factory=_session_factory,
        user_id=_USER,
    )
    return coord, sched


async def test_boot_ignores_installation_wide_env_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An env ``TAVILY_API_KEY`` is never used → ``tavily.unavailable``."""
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-abcdef-xyz")
    monkeypatch.setenv("AGENT_TOOLS_TAVILY_API_KEY", "tvly-abcdef-xyz")
    _user_key(monkeypatch, None)
    spy = _AuditSpy()
    cfg = AgentConfig(enabled=True, tools=AgentTools())
    plan = BootPlan(
        seed_companies=[],
        seed_queries=[],
        signal_channels=[],
        expansion_rules=[],
        negative_filters=[],
    )
    coord, _ = _make_coord(cfg, spy)
    monkeypatch.setattr(coord, "_boot_probe", AsyncMock(return_value=plan))

    await coord.boot()

    unavail = [e for e in spy.events if e["event"] == "tavily.unavailable"]
    assert len(unavail) == 1
    assert unavail[0]["ref_ids"]["reason"] == "no_key"
    assert not any(e["event"] == "tavily.ready" for e in spy.events)


async def test_boot_emits_tavily_unavailable_when_no_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No key anywhere → one ``tavily.unavailable {reason: no_key}`` row."""
    _user_key(monkeypatch, None)
    spy = _AuditSpy()
    cfg = AgentConfig(enabled=True, tools=AgentTools())
    plan = BootPlan(
        seed_companies=[],
        seed_queries=[],
        signal_channels=[],
        expansion_rules=[],
        negative_filters=[],
    )
    coord, _ = _make_coord(cfg, spy)
    monkeypatch.setattr(coord, "_boot_probe", AsyncMock(return_value=plan))

    await coord.boot()

    unavail = [e for e in spy.events if e["event"] == "tavily.unavailable"]
    assert len(unavail) == 1
    assert unavail[0]["ref_ids"]["reason"] == "no_key"
    # No ``tavily.ready`` either — mutually exclusive per the ticket.
    assert not any(e["event"] == "tavily.ready" for e in spy.events)


async def test_boot_emits_tavily_ready_with_settings_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The user's stored key → ``source: settings`` audit row."""
    _user_key(monkeypatch, "tvly-ui-saved")
    spy = _AuditSpy()
    cfg = AgentConfig(enabled=True, tools=AgentTools())
    plan = BootPlan(
        seed_companies=[],
        seed_queries=[],
        signal_channels=[],
        expansion_rules=[],
        negative_filters=[],
    )
    coord, _ = _make_coord(cfg, spy)
    monkeypatch.setattr(coord, "_boot_probe", AsyncMock(return_value=plan))

    await coord.boot()

    ready = [e for e in spy.events if e["event"] == "tavily.ready"]
    assert len(ready) == 1
    assert ready[0]["ref_ids"]["source"] == "settings"
    # The key hint must be a truncated prefix, never the full key.
    assert ready[0]["ref_ids"]["key_hint"].startswith("tvly-u")
    assert "tvly-ui-saved" not in ready[0]["ref_ids"]["key_hint"]


async def test_boot_with_flag_on_fires_one_call_per_new_company(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``AGENT_TAVILY_BOOT_DECOMP=true`` → one augmentor call per seed company.

    The test patches :func:`boot_decomposition_fresh_news` on the
    augmentor module so every call is recorded without touching the
    Tavily HTTP adapter. Proves the coordinator wires through the
    config flag + invokes the augmentor per seed company.
    """
    _user_key(monkeypatch, "tvly-abc")
    monkeypatch.setenv("AGENT_TAVILY_BOOT_DECOMP", "true")
    import core.agents.tavily_augment as aug_mod

    calls: list[dict[str, Any]] = []

    async def _fake_augment(
        *,
        company_domain: str,
        config: Any,
        budget: Any,
        audit: Any,
        session_factory: Any = None,
        user_id: Any = None,
    ) -> list[Any]:
        calls.append({"company_domain": company_domain})
        return []

    monkeypatch.setattr(
        aug_mod,
        "boot_decomposition_fresh_news",
        _fake_augment,
    )

    spy = _AuditSpy()
    # Rebuild the config AFTER the env is set so the flag picks up
    # the alias.
    cfg = AgentConfig(enabled=True, tools=AgentTools())
    plan = BootPlan(
        seed_companies=[
            SeedCompany(domain="alpha.com", reason="test"),
            SeedCompany(domain="beta.co", reason="test"),
        ],
        seed_queries=[],
        signal_channels=[],
        expansion_rules=[],
        negative_filters=[],
    )
    coord, _ = _make_coord(cfg, spy)
    monkeypatch.setattr(coord, "_boot_probe", AsyncMock(return_value=plan))

    await coord.boot()

    # One call per seed company — proves the coordinator iterated the plan.
    assert len(calls) == 2
    assert {c["company_domain"] for c in calls} == {"alpha.com", "beta.co"}


async def test_boot_with_flag_off_never_calls_augmentor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default flags OFF → ``tavily.ready`` fires but the augmentor does not."""
    _user_key(monkeypatch, "tvly-abc")
    monkeypatch.delenv("AGENT_TAVILY_BOOT_DECOMP", raising=False)
    import core.agents.tavily_augment as aug_mod

    calls: list[dict[str, Any]] = []

    async def _fake_augment(**kwargs: Any) -> list[Any]:
        calls.append(kwargs)
        return []

    monkeypatch.setattr(
        aug_mod,
        "boot_decomposition_fresh_news",
        _fake_augment,
    )

    spy = _AuditSpy()
    cfg = AgentConfig(enabled=True, tools=AgentTools())
    plan = BootPlan(
        seed_companies=[SeedCompany(domain="alpha.com", reason="test")],
        seed_queries=[],
        signal_channels=[],
        expansion_rules=[],
        negative_filters=[],
    )
    coord, _ = _make_coord(cfg, spy)
    monkeypatch.setattr(coord, "_boot_probe", AsyncMock(return_value=plan))

    await coord.boot()

    # Flag off → augmentor is never consulted.
    assert calls == []
    # But ``tavily.ready`` still fires from the coordinator boot probe.
    assert any(e["event"] == "tavily.ready" for e in spy.events)
