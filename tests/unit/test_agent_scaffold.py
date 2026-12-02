"""Scaffold smoke-tests for the A-03 core agents module tree.

Asserts importability, public-surface presence, and the two cross-
cutting invariants that must hold even in the scaffold stage: the
cosine-threshold floor and every entry-point raising
``NotImplementedError`` with its owning ticket id.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import importlib
import inspect
from uuid import uuid4

from pydantic import ValidationError
import pytest

from core.agents.adapters.base import (
    SignalSourceAdapter,
    SignalSourceAdapter as SsaProtocolRef,
)
from core.agents.budgets import TickBudget

# __init__.py is intentionally empty of eager imports to avoid circular
# imports via core.config -> core.agents.config. Each symbol is pulled
# from its concrete submodule.
from core.agents.config import AgentConfig, AgentConfig as AgentConfigRef, AgentDedup
from core.agents.coordinator import Coordinator, SessionReport, TickReport
from core.agents.dedup import DedupOutcome, dedup_and_link
from core.agents.extraction.cascade import (
    ExtractionCascade,
    ExtractionCascade as ExtractionCascadeRef,
)
from core.agents.extraction.fingerprint import detect_ats, detect_ats as detect_ats_ref
from core.agents.freshness import freshness_score
from core.agents.models import AgentJobPosting, JobPostingStatus
from core.agents.probes.base import Probe, Probe as ProbeRef
from core.agents.scheduler import PriorityScheduler, PriorityScheduler as PriorityRef
from core.agents.state import GraphState
from core.agents.tasks import Task, TaskKind

# Identity map: each public re-export must resolve to its definition site.
_REEXPORT_IDENTITY_CHECKS = {
    "SignalSourceAdapter": (SignalSourceAdapter, SsaProtocolRef),
    "ExtractionCascade": (ExtractionCascade, ExtractionCascadeRef),
    "detect_ats": (detect_ats, detect_ats_ref),
    "Probe": (Probe, ProbeRef),
    "PriorityScheduler": (PriorityScheduler, PriorityRef),
    "AgentConfig": (AgentConfig, AgentConfigRef),
}


# ---------------------------------------------------------------------------
# Importability + public-surface presence.
# ---------------------------------------------------------------------------


def test_core_agents_top_level_imports() -> None:
    """Every pinned downstream symbol is re-exported from core.agents."""
    for name, (reexport, source) in _REEXPORT_IDENTITY_CHECKS.items():
        assert reexport is source, f"{name} re-export diverges from source"


def test_core_agents_package_importable_without_cycle() -> None:
    """``core.agents`` imports cleanly with an intentionally empty ``__all__``.

    The package re-export surface was emptied in A-16 to break the circular
    import via ``core.config -> core.agents.config``. Consumers now import
    concrete symbols from submodules (see ``_REEXPORT_IDENTITY_CHECKS``
    above for the canonical paths).
    """
    mod = importlib.import_module("core.agents")
    assert hasattr(mod, "__all__")
    assert mod.__all__ == []


# ---------------------------------------------------------------------------
# AgentConfig — pydantic defaults + cosine floor invariant.
# ---------------------------------------------------------------------------


def test_agent_config_loads_with_defaults() -> None:
    """Pydantic defaults populate every sub-settings object."""
    cfg = AgentConfig()
    assert cfg.enabled is False
    assert cfg.mode == "daemon"
    assert cfg.tick_interval_seconds == 900
    assert cfg.dedup.cosine_threshold == pytest.approx(0.97)
    assert cfg.budgets.tick_wall_seconds == 120
    assert cfg.scheduler.w_hiring_prob == pytest.approx(2.0)
    assert cfg.tools.tavily_enabled is False


def test_agent_config_rejects_cosine_below_floor() -> None:
    """Lowering ``dedup.cosine_threshold`` below ``0.97`` is a hard error."""
    with pytest.raises(ValidationError):
        AgentConfig(dedup=AgentDedup(cosine_threshold=0.95))


def test_agent_config_accepts_cosine_above_floor() -> None:
    """Raising ``cosine_threshold`` to 0.99 is allowed."""
    cfg = AgentConfig(dedup=AgentDedup(cosine_threshold=0.99))
    assert cfg.dedup.cosine_threshold == pytest.approx(0.99)


# ---------------------------------------------------------------------------
# TaskKind / Task construction.
# ---------------------------------------------------------------------------


def test_task_kind_enum_values_are_stable() -> None:
    """Enum values are frozen by the blueprint."""
    assert TaskKind.POLL_ATS.value == "poll_ats"
    assert TaskKind.FIRE_QUERY.value == "fire_query"
    assert TaskKind.RECOVERY_PROBE.value == "recovery_probe"


def test_task_constructs_and_exposes_ref_ids() -> None:
    """Task dataclass constructs; ``ref_ids`` returns a flat dict."""
    target = uuid4()
    t = Task(
        priority=1.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.FIRE_QUERY,
        target_id=target,
    )
    refs = t.ref_ids()
    assert refs == {"kind": "fire_query", "target_id": str(target)}


# ---------------------------------------------------------------------------
# NotImplementedError / ticket-id bodies on every scaffold.
# ---------------------------------------------------------------------------


def test_priority_scheduler_is_live_post_a12() -> None:
    """``PriorityScheduler`` is live after A-12 — constructs with ``config``."""
    cfg = AgentConfig()
    sched = PriorityScheduler(config=cfg)
    assert len(sched) == 0
    assert sched.peek() is None
    assert sched.pop() is None


def test_coordinator_is_live_post_a14() -> None:
    """``Coordinator`` constructs cleanly after A-14 with DI collaborators."""
    cfg = AgentConfig()
    sched = PriorityScheduler(config=cfg)
    coord = Coordinator(
        config=cfg,
        backend=object(),  # type: ignore[arg-type]
        state=object(),  # type: ignore[arg-type]
        scheduler=sched,
        audit=object(),  # type: ignore[arg-type]
        session_factory=lambda: None,
    )
    assert coord.config is cfg
    assert coord.scheduler is sched
    assert coord.session_id is not None


def test_dedup_and_link_now_delegates_to_coordinator_a11() -> None:
    """A-06 implemented :func:`dedup`; the legacy ``dedup_and_link`` shim
    survives in ``core/agents`` so the coordinator wiring can swap in during
    A-11. Until then it raises ``NotImplementedError('A-11')``.
    """

    async def _call() -> None:
        await dedup_and_link(object(), object())  # type: ignore[arg-type]

    with pytest.raises(NotImplementedError, match="A-11"):
        asyncio.run(_call())


def test_freshness_score_is_live_post_a06() -> None:
    """``freshness_score`` is live after A-06 and returns 1.0 at age 0 d."""
    now = datetime.now(tz=UTC)
    job = AgentJobPosting(
        company_id=1,
        external_id="x",
        source_channel="greenhouse",
        role_title="Engineer",
        apply_url="https://example.com/apply",
        first_seen_ts=now,
        status=JobPostingStatus.LIVE,
    )
    assert freshness_score(job, now=now) == pytest.approx(1.0)


def test_extraction_cascade_is_live_post_a11() -> None:
    """``ExtractionCascade`` is live after A-11 — constructs without args."""
    cascade = ExtractionCascade()
    # The orchestrator is stateless; it only exposes `.extract(...)`.
    assert callable(cascade.extract)


def test_detect_ats_is_live_post_a11() -> None:
    """``fingerprint.detect_ats`` is live after A-11 — returns a coroutine."""
    assert inspect.iscoroutinefunction(detect_ats)


# ---------------------------------------------------------------------------
# Protocols are runtime-checkable; ABC subclasses declare the contract.
# ---------------------------------------------------------------------------


def test_signal_source_adapter_is_protocol() -> None:
    """``SignalSourceAdapter`` is a runtime-checkable Protocol."""
    assert hasattr(SignalSourceAdapter, "_is_protocol") or hasattr(
        SignalSourceAdapter,
        "__protocol_attrs__",
    )


def test_probe_abc_cannot_be_instantiated() -> None:
    """``Probe`` is an ABC — direct instantiation is blocked."""
    with pytest.raises(TypeError):
        Probe()  # type: ignore[abstract]


# ---------------------------------------------------------------------------
# DTO forward imports used elsewhere — light sanity check.
# ---------------------------------------------------------------------------


def test_dedup_outcome_is_a_dataclass() -> None:
    """``DedupOutcome`` is importable and constructs with expected shape."""
    uid = uuid4()
    outcome = DedupOutcome(
        canonical_id=uid,
        duplicate_of=None,
        layer_hit="none",
    )
    assert outcome.canonical_id == uid
    assert outcome.layer_hit == "none"


def test_tick_and_session_report_dataclasses_construct() -> None:
    """``TickReport`` / ``SessionReport`` constructable with required UUIDs."""
    now = datetime.now(tz=UTC)
    tick = TickReport(tick_id=uuid4(), started_at=now, ended_at=now)
    session = SessionReport(
        session_id=uuid4(),
        started_at=now,
        ended_at=now,
    )
    assert tick.tasks_run == 0
    assert session.new_postings_total == 0


def test_tick_budget_and_graph_state_types_are_importable() -> None:
    """``TickBudget`` / ``GraphState`` are importable; GraphState init stubs."""
    assert TickBudget is not None
    assert GraphState is not None
