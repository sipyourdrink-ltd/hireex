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

_USER_ID = "00000000-0000-4000-8000-00000000b001"


def _patch_user_key(monkeypatch: pytest.MonkeyPatch, key: str | None) -> None:
    """Store ``key`` as ``_USER_ID``'s own Tavily key (no other user has one)."""
    from core import settings_store

    def _load(user_id: Any = None) -> dict[str, Any]:
        if key is not None and user_id == _USER_ID:
            return {"tavily_api_key": key}
        return {}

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
    user_id: str | None = None,
) -> tuple[Coordinator, PriorityScheduler]:
    sched = PriorityScheduler(config=cfg)
    coord = Coordinator(
        config=cfg,
        backend=object(),  # type: ignore[arg-type]
        state=object(),  # type: ignore[arg-type]
        scheduler=sched,
        audit=spy,  # type: ignore[arg-type]
        session_factory=_session_factory,
        user_id=user_id,
    )
    return coord, sched


async def test_boot_ignores_installation_tavily_key_in_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``TAVILY_API_KEY`` / ``AGENT_TOOLS_TAVILY_API_KEY`` are never used.

    The owning user has no key of their own, so web search is off and the
    audit row says so, even with installation keys in the environment.
    """
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-installation-env")
    monkeypatch.setenv("AGENT_TOOLS_TAVILY_API_KEY", "tvly-installation-tools")
    _patch_user_key(monkeypatch, None)
    spy = _AuditSpy()
    cfg = AgentConfig(enabled=True, tools=AgentTools())
    plan = BootPlan(
        seed_companies=[],
        seed_queries=[],
        signal_channels=[],
        expansion_rules=[],
        negative_filters=[],
    )
    coord, _ = _make_coord(cfg, spy, user_id=_USER_ID)
    monkeypatch.setattr(coord, "_boot_probe", AsyncMock(return_value=plan))

    await coord.boot()

    assert not any(e["event"] == "tavily.ready" for e in spy.events)
    unavail = [e for e in spy.events if e["event"] == "tavily.unavailable"]
    assert len(unavail) == 1
    assert unavail[0]["ref_ids"]["reason"] == "no_key"
    assert "your own Tavily API key" in unavail[0]["ref_ids"]["detail"]
    assert "tvly-installation" not in repr(spy.events)


async def test_boot_emits_tavily_unavailable_when_no_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No key anywhere → one ``tavily.unavailable {reason: no_key}`` row."""
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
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
    # Prevent the settings-store lookup from returning a stray key.
    monkeypatch.setattr(
        "core.agents.config.load_user_settings",
        lambda: {},
        raising=False,
    )

    await coord.boot()

    unavail = [e for e in spy.events if e["event"] == "tavily.unavailable"]
    assert len(unavail) == 1
    assert unavail[0]["ref_ids"]["reason"] == "no_key"
    # No ``tavily.ready`` either — mutually exclusive per the ticket.
    assert not any(e["event"] == "tavily.ready" for e in spy.events)


async def test_boot_emits_tavily_ready_with_user_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The owning user's own key → one ``tavily.ready {source: user}`` row."""
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-installation-env")
    _patch_user_key(monkeypatch, "tvly-ui-saved")
    spy = _AuditSpy()
    cfg = AgentConfig(enabled=True, tools=AgentTools())
    plan = BootPlan(
        seed_companies=[],
        seed_queries=[],
        signal_channels=[],
        expansion_rules=[],
        negative_filters=[],
    )
    coord, _ = _make_coord(cfg, spy, user_id=_USER_ID)
    monkeypatch.setattr(coord, "_boot_probe", AsyncMock(return_value=plan))

    await coord.boot()

    ready = [e for e in spy.events if e["event"] == "tavily.ready"]
    assert len(ready) == 1
    assert ready[0]["ref_ids"]["source"] == "user"
    # The key hint must be a truncated prefix of the user's key.
    assert ready[0]["ref_ids"]["key_hint"].startswith("tvly-u")
    assert "tvly-ui-saved" not in ready[0]["ref_ids"]["key_hint"]
    assert not any(e["event"] == "tavily.unavailable" for e in spy.events)


async def test_boot_with_flag_on_fires_one_call_per_new_company(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``AGENT_TAVILY_BOOT_DECOMP=true`` → one augmentor call per seed company.

    The owning user has a stored Tavily key, the only key production
    uses. The test patches :func:`boot_decomposition_fresh_news` on the
    augmentor module so every call is recorded without touching the
    Tavily HTTP adapter. Proves the coordinator wires through the
    config flag + invokes the augmentor per seed company for that user.
    """
    _patch_user_key(monkeypatch, "tvly-abc")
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
        user_id: str | None = None,
    ) -> list[Any]:
        calls.append({"company_domain": company_domain, "user_id": user_id})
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
    coord, _ = _make_coord(cfg, spy, user_id=_USER_ID)
    monkeypatch.setattr(coord, "_boot_probe", AsyncMock(return_value=plan))

    await coord.boot()

    # One call per seed company — proves the coordinator iterated the plan.
    assert len(calls) == 2
    assert {c["company_domain"] for c in calls} == {"alpha.com", "beta.co"}
    assert {c["user_id"] for c in calls} == {_USER_ID}
    assert any(e["event"] == "tavily.ready" for e in spy.events)


async def test_boot_with_flag_on_and_only_env_keys_fires_no_tavily_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Installation env keys alone never reach Tavily, even with the flag on.

    ``TAVILY_API_KEY`` and ``AGENT_TOOLS_TAVILY_API_KEY`` are set, the
    owning user has no stored key, and the real augmentor runs: every
    seed company is skipped as ``no_key`` and no Tavily client is built.
    """
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-installation-env")
    monkeypatch.setenv("AGENT_TOOLS_TAVILY_API_KEY", "tvly-installation-tools")
    monkeypatch.setenv("AGENT_TAVILY_BOOT_DECOMP", "true")
    _patch_user_key(monkeypatch, None)
    from core.agents.adapters import tavily as tavily_adapter

    tavily_calls: list[Any] = []

    class _SpyTavily:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            tavily_calls.append(("construct", kwargs.get("api_key")))

        async def search(self, query: str, **_kwargs: Any) -> list[Any]:
            tavily_calls.append(("search", query))
            return []

    monkeypatch.setattr(tavily_adapter, "TavilyWebSearch", _SpyTavily)

    spy = _AuditSpy()
    cfg = AgentConfig(enabled=True, tools=AgentTools())
    assert cfg.tools.tavily_boot_decomp is True
    plan = BootPlan(
        seed_companies=[
            SeedCompany(domain="alpha.example", reason="test"),
            SeedCompany(domain="beta.example", reason="test"),
        ],
        seed_queries=[],
        signal_channels=[],
        expansion_rules=[],
        negative_filters=[],
    )
    coord, _ = _make_coord(cfg, spy, user_id=_USER_ID)
    monkeypatch.setattr(coord, "_boot_probe", AsyncMock(return_value=plan))

    await coord.boot()

    assert tavily_calls == []
    skipped = [
        e
        for e in spy.events
        if e["event"] == "tavily.skipped" and e["ref_ids"].get("site") == "boot_decomp"
    ]
    assert [e["ref_ids"]["reason"] for e in skipped] == ["no_key", "no_key"]
    assert not any(e["event"] == "tavily.called" for e in spy.events)
    assert not any(e["event"] == "tavily.ready" for e in spy.events)
    assert "tvly-installation" not in repr(spy.events)


async def test_boot_with_flag_off_never_calls_augmentor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default flags OFF → ``tavily.ready`` fires but the augmentor does not."""
    _patch_user_key(monkeypatch, "tvly-abc")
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
    coord, _ = _make_coord(cfg, spy, user_id=_USER_ID)
    monkeypatch.setattr(coord, "_boot_probe", AsyncMock(return_value=plan))

    await coord.boot()

    # Flag off → augmentor is never consulted.
    assert calls == []
    # But ``tavily.ready`` still fires from the coordinator boot probe.
    assert any(e["event"] == "tavily.ready" for e in spy.events)
