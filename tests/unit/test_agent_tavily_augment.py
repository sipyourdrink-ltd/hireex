"""Unit tests for the T-507 Tavily gate + augmentor.

Covers:

* :class:`TickTavilyBudget` — counter semantics + cap enforcement.
* :func:`emit_skipped` / :func:`emit_called` — skip-reason audit shape.
* :func:`boot_decomposition_fresh_news` — feature-flag / no-key / budget
  / cache-hit gating.
* :func:`fire_query_augment_seed` — feature-flag / yield-threshold /
  no-key / budget gating.
"""

from __future__ import annotations

from typing import Any

import pytest

from core.agents.config import AgentConfig, AgentTools, TavilySkipReason
from core.agents.tavily_augment import (
    boot_decomposition_fresh_news,
    fire_query_augment_seed,
)
from core.agents.tavily_gate import TickTavilyBudget, emit_called, emit_skipped

pytestmark = pytest.mark.asyncio

_USER_ID = "00000000-0000-4000-8000-00000000a001"


@pytest.fixture
def user_tavily_key(monkeypatch: pytest.MonkeyPatch) -> str:
    """Give ``_USER_ID`` (and only that user) a stored Tavily key."""
    from core import settings_store

    key = "tvly-user-own"

    def _load(user_id: Any = None) -> dict[str, Any]:
        return {"tavily_api_key": key} if user_id == _USER_ID else {}

    monkeypatch.setattr(settings_store, "load_user_settings", _load)
    return key


class _AuditSpy:
    """Minimal :class:`AuditLog` stand-in recording every ``write`` call."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def write(
        self,
        *,
        event: str,
        ref_ids: dict[str, Any] | None = None,
        **_: Any,
    ) -> None:
        self.events.append({"event": event, "ref_ids": dict(ref_ids or {})})


# --------------------------------------------------------------------------- #
# TickTavilyBudget.
# --------------------------------------------------------------------------- #


def test_tick_budget_enforces_cap() -> None:
    budget = TickTavilyBudget(cap=2)
    assert budget.try_consume() is True
    assert budget.used == 1
    assert budget.try_consume() is True
    assert budget.used == 2
    assert budget.try_consume() is False
    assert budget.remaining == 0


def test_tick_budget_zero_cap_rejects_every_call() -> None:
    budget = TickTavilyBudget(cap=0)
    assert budget.try_consume() is False


# --------------------------------------------------------------------------- #
# emit_skipped / emit_called.
# --------------------------------------------------------------------------- #


async def test_emit_skipped_writes_expected_shape() -> None:
    audit = _AuditSpy()
    await emit_skipped(
        audit,
        reason=TavilySkipReason.NO_KEY,
        site="path_c",
    )
    assert audit.events == [
        {
            "event": "tavily.skipped",
            "ref_ids": {"reason": "no_key", "site": "path_c"},
        },
    ]


async def test_emit_skipped_accepts_str_reason() -> None:
    audit = _AuditSpy()
    await emit_skipped(audit, reason="custom", site="boot_decomp")
    assert audit.events[0]["ref_ids"]["reason"] == "custom"


async def test_emit_called_extra_is_folded_into_ref_ids() -> None:
    audit = _AuditSpy()
    await emit_called(
        audit,
        site="path_d",
        extra={"company_domain": "acme.com"},
    )
    assert audit.events[0]["event"] == "tavily.called"
    assert audit.events[0]["ref_ids"] == {
        "site": "path_d",
        "company_domain": "acme.com",
    }


async def test_emit_skipped_swallows_audit_writer_crash() -> None:
    class _Boom:
        async def write(self, **_: Any) -> None:
            raise RuntimeError("db down")

    # Must not propagate — the call site is already degrading gracefully.
    await emit_skipped(
        _Boom(),
        reason=TavilySkipReason.NO_KEY,
        site="path_c",
    )


# --------------------------------------------------------------------------- #
# boot_decomposition_fresh_news.
# --------------------------------------------------------------------------- #


async def test_boot_news_skipped_when_feature_flag_off() -> None:
    audit = _AuditSpy()
    cfg = AgentConfig(
        tools=AgentTools(
            tavily_boot_decomp=False,
        )
    )
    out = await boot_decomposition_fresh_news(
        company_domain="acme.com",
        config=cfg,
        budget=None,
        audit=audit,
    )
    assert out == []
    assert audit.events[0]["event"] == "tavily.skipped"
    assert audit.events[0]["ref_ids"]["reason"] == "feature_flag_off"


async def test_boot_news_skipped_when_no_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Make sure no env or settings-store key leaks into the resolver.
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    audit = _AuditSpy()
    cfg = AgentConfig(
        tools=AgentTools(
            tavily_boot_decomp=True,
        )
    )
    out = await boot_decomposition_fresh_news(
        company_domain="acme.com",
        config=cfg,
        budget=None,
        audit=audit,
    )
    assert out == []
    assert audit.events[-1]["ref_ids"]["reason"] == "no_key"


async def test_boot_news_skipped_when_budget_exhausted(
    monkeypatch: pytest.MonkeyPatch,
    user_tavily_key: str,
) -> None:
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    audit = _AuditSpy()
    cfg = AgentConfig(
        tools=AgentTools(
            tavily_boot_decomp=True,
        )
    )
    budget = TickTavilyBudget(cap=0)  # every call rejected
    out = await boot_decomposition_fresh_news(
        company_domain="acme.com",
        config=cfg,
        budget=budget,
        audit=audit,
        user_id=_USER_ID,
    )
    assert out == []
    # Last event must be budget_exhausted — preceding feature flag + key
    # checks pass so the skip lands on the cap gate.
    reasons = [e["ref_ids"]["reason"] for e in audit.events]
    assert "budget_exhausted" in reasons


# --------------------------------------------------------------------------- #
# fire_query_augment_seed.
# --------------------------------------------------------------------------- #


async def test_fire_query_augment_skipped_when_feature_flag_off() -> None:
    audit = _AuditSpy()
    cfg = AgentConfig(
        tools=AgentTools(
            tavily_fire_query_augment=False,
        )
    )
    out = await fire_query_augment_seed(
        query_text="senior python engineer",
        query_yield_count=0,
        config=cfg,
        budget=None,
        audit=audit,
    )
    assert out == []
    assert audit.events[0]["ref_ids"]["reason"] == "feature_flag_off"


async def test_fire_query_augment_skipped_when_yield_already_high(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    audit = _AuditSpy()
    cfg = AgentConfig(
        tools=AgentTools(
            tavily_fire_query_augment=True,
        )
    )
    out = await fire_query_augment_seed(
        query_text="senior python engineer",
        query_yield_count=5,  # >= threshold
        config=cfg,
        budget=None,
        audit=audit,
    )
    assert out == []
    # Skip-reason shape still includes the hint so operators can grep it.
    assert audit.events[0]["ref_ids"]["hint"] == "yield_above_threshold"


async def test_fire_query_augment_skipped_when_budget_exhausted(
    monkeypatch: pytest.MonkeyPatch,
    user_tavily_key: str,
) -> None:
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    audit = _AuditSpy()
    cfg = AgentConfig(
        tools=AgentTools(
            tavily_fire_query_augment=True,
        )
    )
    budget = TickTavilyBudget(cap=0)
    out = await fire_query_augment_seed(
        query_text="senior python engineer",
        query_yield_count=1,
        config=cfg,
        budget=budget,
        audit=audit,
        user_id=_USER_ID,
    )
    assert out == []
    reasons = [e["ref_ids"]["reason"] for e in audit.events]
    assert "budget_exhausted" in reasons


# --------------------------------------------------------------------------- #
# Config flag aliases.
# --------------------------------------------------------------------------- #


def test_agent_tavily_env_aliases_are_respected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Setting ``AGENT_TAVILY_BOOT_DECOMP=true`` flips the feature flag on."""
    monkeypatch.setenv("AGENT_TAVILY_BOOT_DECOMP", "true")
    monkeypatch.setenv("AGENT_TAVILY_FIRE_QUERY_AUGMENT", "true")
    monkeypatch.setenv("AGENT_TAVILY_TICK_CALL_CAP", "7")
    tools = AgentTools()
    assert tools.tavily_boot_decomp is True
    assert tools.tavily_fire_query_augment is True
    assert tools.tavily_tick_call_cap == 7


def test_agent_tavily_defaults_are_off() -> None:
    """Default AgentTools must have both new feature flags off."""
    tools = AgentTools()
    assert tools.tavily_boot_decomp is False
    assert tools.tavily_fire_query_augment is False
    assert tools.tavily_tick_call_cap == 20


# --------------------------------------------------------------------------- #
# Offline-mode invariant: no Tavily key → everything degrades silently.
# --------------------------------------------------------------------------- #


async def test_offline_mode_both_augmentors_return_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No key + both flags ON → augmentors return [] with ``no_key`` skip.

    Proves the do-not-break invariant from T-507: "Offline mode (no
    Tavily key) keeps working — adapter raises TavilyUnavailable,
    callers fall back to non-Tavily branches." Both call sites must
    emit a ``no_key`` skip and return an empty list without raising.
    """
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    # Stub the settings store to return no key.
    from core import settings_store

    monkeypatch.setattr(
        settings_store,
        "load_user_settings",
        lambda: {},
    )
    audit = _AuditSpy()
    cfg = AgentConfig(
        tools=AgentTools(
            tavily_boot_decomp=True,
            tavily_fire_query_augment=True,
        )
    )
    # Call site 1 — boot_decomp fresh-news probe.
    boot_out = await boot_decomposition_fresh_news(
        company_domain="acme.com",
        config=cfg,
        budget=None,
        audit=audit,
    )
    # Call site 2 — fire_query augment.
    fq_out = await fire_query_augment_seed(
        query_text="senior python engineer",
        query_yield_count=0,
        config=cfg,
        budget=None,
        audit=audit,
    )
    # Both fell back cleanly, no raise.
    assert boot_out == []
    assert fq_out == []
    # Both audit events carry ``reason=no_key``.
    reasons = [e["ref_ids"].get("reason") for e in audit.events]
    assert reasons.count("no_key") == 2
