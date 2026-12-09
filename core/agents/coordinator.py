"""Main-loop coordinator for the discovery agent (A-14).

Binds blueprint §9 (one coordinator, two parameterisations) and §13.
:meth:`boot` runs the A-07 boot probe + seeds the scheduler;
:meth:`run_one_tick` drives scheduler + budgets and delegates per-task
work to :mod:`core.agents.dispatch`; :meth:`run_daemon` loops on
``tick_interval_seconds`` with SIGTERM/SIGINT handlers; :meth:`run_session`
stops on the §13.2 triple-gate. Invariant §14.2: the coordinator never
calls the LLM directly — every hop runs through the A-07 / A-08 probes.

Line count sits slightly above the 400 LOC soft ceiling because the
two report dataclasses, the ctor, and the tick loop are co-dependent —
splitting either further would fragment the public ``TickReport`` /
``SessionReport`` surface imported elsewhere. Dispatch is already in
:mod:`core.agents.dispatch`.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
import os
from pathlib import Path
import signal
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

import structlog
import tomli

from core.agents.boot_schemas import BootInputs, BootPlan
from core.agents.budgets import TickBudget, make_tick_budget
from core.agents.dispatch import dispatch_task
from core.agents.metrics import (
    agent_current_tick_wall_seconds,
    agent_priority_queue_length,
    agent_ticks_total,
)
from core.agents.probes.boot_decomposition import BootDecompositionProbe
from core.agents.probes.classify_signal import ClassifySignalProbe
from core.agents.probes.relevance_gate import RelevanceGateProbe
from core.agents.quarantine import record_failure, record_success
from core.agents.reseed import ChannelHandle, reseed_due_channels
from core.agents.self_verify import summarise_violations, verify_tick_boundary
from core.agents.tasks import Task, TaskKind
from core.agents.tavily_gate import TickTavilyBudget

if TYPE_CHECKING:
    from core.agents.audit_log import AuditLog
    from core.agents.config import AgentConfig
    from core.agents.scheduler import PriorityScheduler
    from core.agents.state import GraphState
    from core.llm.backends.openrouter import OpenRouterBackend


# MT-14 — feature flag.  When ``true`` (default) the coordinator
# re-seeds from ``agent_signal_channels`` on every tick; this is the
# fix for Bug 1 of the 2026-04-24 incident.  Set to ``false`` to
# revert to the legacy (broken-but-known) in-memory-only behaviour
# while a DBA investigates an EXPLAIN regression.  The 24-hour shadow
# mode suggested in the ticket is overruled — the bug is real, the
# fix is mandatory; see the appendix in the closed-ticket file.
_RESEED_FROM_DB_ENV: str = "HIREEX_AGENT__RESEED_FROM_DB"


def _reseed_from_db_enabled() -> bool:
    """Return ``True`` when the DB re-seed is on.

    Defaults to ``True`` (MT-14 ships the fix live, no shadow). Read
    fresh on every tick so an operator can flip the flag without
    restarting the daemon.
    """
    raw = os.environ.get(_RESEED_FROM_DB_ENV)
    if raw is None:
        return True
    return raw.strip().lower() not in {"0", "false", "no", "off"}


_StoppedReason = Literal[
    "normal",
    "budget_wall",
    "budget_tokens",
    "budget_http",
    "priority_floor",
    "stop_called",
]
_SessionStop = Literal[
    "budget_exhausted",
    "diminishing_returns",
    "stop_called",
]


class PostingTextStructurer:
    """Structure raw posting text for the coordinator's extraction step.

    Delegates raw posting text structuring to :mod:`core.posting_fields`
    using only the user's configured model (local or own key).
    """

    def __init__(self, user_id: str | None = None) -> None:
        self._user_id = user_id

    async def extract(self, posting_text: str, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        """Structure raw posting text using the user's chosen model, if configured."""
        from core.posting_fields.model_client import (
            SYSTEM_PROMPT,
            ModelCallRequest,
            invoke_user_model,
            resolve_user_model_selection,
        )
        from core.posting_fields.service import (
            NO_MODEL_EXPLANATION,
            validate_and_ground_extraction,
        )

        if not self._user_id:
            return {
                "status": "no_model",
                "message": NO_MODEL_EXPLANATION,
                "fields": {},
                "evidence": {},
            }
        selection = resolve_user_model_selection(self._user_id)
        if not selection.is_configured:
            return {
                "status": "no_model",
                "message": NO_MODEL_EXPLANATION,
                "fields": {},
                "evidence": {},
            }
        req = ModelCallRequest(
            model=selection.model,
            system_prompt=SYSTEM_PROMPT,
            posting_text=posting_text,
        )
        resp = await invoke_user_model(selection, req)
        fields, evidence = validate_and_ground_extraction(
            resp.fields,
            resp.evidence,
            posting_text,
        )
        return {
            "status": "structured",
            "fields": fields,
            "evidence": evidence,
            "tokens_used": resp.tokens_used,
            "model_used": resp.model_used,
        }


# Backwards-compatible alias for callers expecting the old class name.
ExtractionCascade = PostingTextStructurer


class AgentDisabledError(RuntimeError):
    """Raised when ``[agent].enabled = false`` and a ``run_*`` is requested."""


@dataclass(slots=True)
class TickReport:
    """Snapshot of a single tick (§13)."""

    tick_id: UUID
    started_at: datetime
    ended_at: datetime
    tasks_completed: int = 0
    new_postings: int = 0
    verified_postings: int = 0
    closed_postings: int = 0
    signals_consumed: int = 0
    tokens_spent: int = 0
    http_calls: int = 0
    stopped_reason: _StoppedReason = "normal"

    @property
    def tasks_run(self) -> int:
        """A-03 alias for :attr:`tasks_completed`."""
        return self.tasks_completed

    @property
    def budget_hit(self) -> str | None:
        """Budget-related stop reason, or ``None``."""
        if self.stopped_reason.startswith("budget_"):
            return self.stopped_reason
        return None


@dataclass(slots=True)
class SessionReport:
    """Cross-tick aggregate for session-mode runs (§13.2)."""

    session_id: UUID
    started_at: datetime
    ended_at: datetime
    ticks: list[TickReport] = field(default_factory=list)
    stopped_reason: _SessionStop = "stop_called"
    final_snapshot: list[Any] = field(default_factory=list)

    @property
    def stopping_reason(self) -> str:
        """A-03 alias for :attr:`stopped_reason`."""
        return self.stopped_reason

    @property
    def new_postings_total(self) -> int:
        """Sum of ``new_postings`` across every tick."""
        return sum(t.new_postings for t in self.ticks)


class Coordinator:
    """Drives daemon + session modes — one tick loop, two parameterisations."""

    def __init__(
        self,
        *,
        config: AgentConfig,
        backend: OpenRouterBackend,
        state: GraphState,
        scheduler: PriorityScheduler,
        audit: AuditLog,
        session_factory: Any,
        session_id: UUID | None = None,
        user_id: UUID | str | None = None,
    ) -> None:
        """Bind every collaborator via DI; construction always succeeds.

        ``user_id`` (MT-254 / MT-255) is the owning user for this
        coordinator instance. It is forwarded to:
        - the global Tavily wallet for per-user budget accounting,
        - the per-user reseed/quarantine queries (MT-255).
        Defaults to ``None`` so legacy single-tenant test paths still
        construct the coordinator without breakage.
        """
        self.config = config
        self.backend = backend
        self.state = state
        self.scheduler = scheduler
        self.audit = audit
        self.session_factory = session_factory
        self.session_id = session_id or uuid4()
        self.user_id: str | None = str(user_id) if user_id is not None else None
        self._stop_event = asyncio.Event()
        self._pause_event = asyncio.Event()
        self._pause_event.set()
        self._log = structlog.get_logger("agent.coordinator")
        self._boot_plan: BootPlan | None = None
        self._cascade = ExtractionCascade()
        self._classify_probe = ClassifySignalProbe()
        self._relevance_probe = RelevanceGateProbe()
        self._boot_probe = BootDecompositionProbe()
        # Per-tick Tavily call budget — reset via :meth:`run_one_tick`
        # so an op cannot burn the free-tier quota on a stuck tick.
        # ``None`` outside a tick so dispatch paths that touch the
        # attribute outside of ``run_one_tick`` fall through to the
        # "no budget bound" branch (skipped with feature_flag_off).
        self.tavily_budget: TickTavilyBudget | None = None
        # MT-14 — channel handles fetched by the per-tick re-seed.
        # Keyed by ``kind`` so dispatch outcomes (which carry
        # ``channel = kind``) can locate the row to update.  Cleared
        # at the top of every ``run_one_tick``.
        self._channel_handle_by_kind: dict[str, ChannelHandle] = {}
        # Tag the in-flight tick so ``/agent/health`` can report
        # ``current_task_id`` without reaching into private state.
        self._current_tick_id: UUID | None = None

    async def boot(self) -> None:
        """Run the A-07 boot probe once + seed the scheduler (§2).

        The probe does cache-read → LLM call → write-back. The LLM call
        takes up to ``BOOT_WALL_SECONDS`` (60 s); holding an asyncpg
        connection across that await lands it in the pool-recycle window
        and the write-back hits ``InterfaceError: connection is closed``.

        Work around it by splitting the boot path into three independent
        short-lived sessions — one for cache probe, none across the LLM,
        one for the probe-row INSERT. The probe's own ``__call__``
        already does those three in order; we just pass a transient
        session per phase and never hold one open past the LLM.
        """
        self._require_enabled()
        # T-507 step A — emit a single ground-truth audit row on every
        # boot so operators can grep ``tavily.ready`` / ``tavily.unavailable``
        # to prove the key is resolved (or not) without reading env vars
        # or poking the /settings UI. No live Tavily call here — resolve
        # via the key resolver only so the free-tier quota is not burned
        # on every deploy.
        await self._emit_tavily_boot_probe()
        inputs = await self._load_boot_inputs()
        # The probe manages its own short-lived sessions via
        # ``session_factory`` so the 60 s LLM wait never holds an
        # asyncpg connection past the pool's recycle window. The
        # audit log for the fallback-path row is also written through
        # an unbound ``AuditLog`` that opens its own fresh session via
        # ``_audit_safe`` — no session pinned across the LLM call.
        plan = await self._boot_probe(
            inputs=inputs,
            backend=self.backend,
            session_factory=self.session_factory,
            audit=self.audit,
        )
        self._boot_plan = plan
        # T-507 step D — optionally fire one Tavily fresh-news probe per
        # unfamiliar seed company. Default-off (feature flag). Budget is
        # a one-shot allowance separate from the per-tick budget so a
        # boot can still seed fresh news even when the first tick later
        # exhausts the per-tick cap.
        await self._emit_tavily_boot_decomp_news(plan)
        # agentic_systems.md §8 — pass the candidate profile so
        # FIRE_QUERY seeds inherit a BM25-lite relevance_multiplier
        # that halves the priority of queries whose surface text
        # does not overlap target_titles + core_stack.
        self.scheduler.seed_from_plan(plan, profile=inputs.profile)
        # MT-14 — persist one ``agent_signal_channels`` row per
        # registered adapter so the next tick (and every restart that
        # follows it) can re-seed from the durable source of truth.
        await self._persist_seed_channels_safe()
        await self._audit_safe(
            event="boot_complete",
            ref_ids={
                "session_id": str(self.session_id),
                "seed_companies": len(plan.seed_companies),
                "seed_queries": len(plan.seed_queries),
                "signal_channels": len(plan.signal_channels),
            },
        )

    async def _persist_seed_channels_safe(self) -> None:
        """Upsert one row per registered adapter (MT-14 boot path).

        ``INSERT … ON CONFLICT (kind) DO NOTHING`` keeps existing rows
        intact — the operator's accumulated agent state (last fired,
        consecutive failures etc.) is sacred. Newly-deployed adapters
        get a fresh row with ``next_fire_at = NULL`` so the very first
        tick fires them.

        Best-effort: a partial-write on a flaky DB must not block
        boot. The next boot will reconcile the missing rows.
        """
        try:
            from core.agents.adapters.registry import (
                get_enabled_signal_adapters,
            )

            adapters = get_enabled_signal_adapters(self.config)
            if not adapters:
                return
            from uuid import uuid4 as _uuid

            from sqlalchemy import text

            async with self.session_factory() as session:
                for adapter in adapters:
                    # MT-255: scope rows to (user_id, kind). When
                    # ``self.user_id`` is None the row goes into the
                    # legacy global slot — preserves the single-tenant
                    # admin path until every coordinator threads its
                    # ``user_id``.
                    if self.user_id:
                        await session.execute(
                            text(
                                "INSERT INTO agent_signal_channels "
                                "(uuid, user_id, kind, poll_freq_seconds, status) "
                                "VALUES (:uuid, CAST(:uid AS uuid), :kind, :poll, 'active') "
                                "ON CONFLICT DO NOTHING",
                            ),
                            {
                                "uuid": str(_uuid()),
                                "uid": self.user_id,
                                "kind": adapter.kind,
                                "poll": int(adapter.poll_freq_seconds),
                            },
                        )
                    else:
                        await session.execute(
                            text(
                                "INSERT INTO agent_signal_channels "
                                "(uuid, kind, poll_freq_seconds, status) "
                                "VALUES (:uuid, :kind, :poll, 'active') "
                                "ON CONFLICT DO NOTHING",
                            ),
                            {
                                "uuid": str(_uuid()),
                                "kind": adapter.kind,
                                "poll": int(adapter.poll_freq_seconds),
                            },
                        )
                await session.commit()
        except Exception:
            self._log.exception("coordinator.persist_seed_channels.failed")

    async def _emit_tavily_boot_decomp_news(self, plan: BootPlan) -> None:
        """Run the boot-decomp fresh-news augmentor (T-507 step D, feature-flagged).

        No-op when ``config.tools.tavily_boot_decomp`` is ``False``. Fires
        one Tavily ``/search`` per seed company that has no probe row in
        the last 14 d, capped by a one-shot :class:`TickTavilyBudget` so
        a freshly-seeded plan with 50 companies does not burn the free-
        tier quota on boot alone. The fetched snippets are audit-logged
        but not persisted — the feature is an observability-first rollout
        that will grow into a richer ingest pipeline once cost-per-call
        telemetry is in hand.
        """
        from core.agents.tavily_augment import (
            boot_decomposition_fresh_news,
        )

        if not self.config.tools.tavily_boot_decomp:
            return
        # One-shot boot budget: reuse the per-tick cap value so an operator
        # only has to tune one knob. The per-tick counter on the
        # coordinator is still reset on every ``run_one_tick``.
        boot_budget = TickTavilyBudget(
            cap=self.config.tools.tavily_tick_call_cap,
        )
        for company in plan.seed_companies:
            domain = self._seed_company_domain(company)
            if not domain:
                continue
            try:
                await boot_decomposition_fresh_news(
                    company_domain=domain,
                    config=self.config,
                    budget=boot_budget,
                    audit=self.audit,
                    session_factory=self.session_factory,
                    # MT-254: feed the wallet the owning user so daily
                    # ops spend stays bounded across coordinators.
                    user_id=self.user_id,
                )
            except Exception:
                # Every error path inside the augmentor is already
                # structured; this top-level try/except is a belt-and-
                # braces guard so a Tavily hiccup never aborts boot.
                self._log.exception(
                    "coordinator.tavily_boot_decomp.failed",
                    company_domain=domain,
                )

    @staticmethod
    def _seed_company_domain(company: Any) -> str | None:
        """Extract a lowercase domain from a :class:`SeedCompany`-like object.

        Pydantic models on the BootPlan (``SeedCompany``) expose
        ``.domain``; older LLM outputs may emit raw dicts. Keep the
        extraction tolerant so a malformed plan does not abort boot.
        """
        domain = getattr(company, "domain", None)
        if domain is None and isinstance(company, dict):
            domain = company.get("domain")
        if not isinstance(domain, str):
            return None
        cleaned = domain.strip().lower()
        return cleaned or None

    async def _emit_tavily_boot_probe(self) -> None:
        """Write a single ``tavily.ready`` or ``tavily.unavailable`` row.

        Resolves the owning user's own key through
        :meth:`AgentTools.resolve_tavily_key_with_source`; there is no
        installation-wide key, so a coordinator without a user, or a user
        without a key, records ``tavily.unavailable`` with a plain
        message. No live HTTP call is made — the audit row is a
        key-resolution ground truth, not an upstream-liveness check.
        """
        try:
            resolved = self.config.tools.resolve_tavily_key_with_source(
                self.user_id,
            )
        except Exception:
            # A settings-store crash must not abort boot; treat it as
            # "no key" and move on. The structlog mirror is written
            # inside ``resolve_tavily_key_with_source`` callers.
            resolved = None
        if resolved is None:
            from core.agents.config import TAVILY_NO_USER_KEY_MESSAGE

            await self._audit_safe(
                event="tavily.unavailable",
                ref_ids={"reason": "no_key", "detail": TAVILY_NO_USER_KEY_MESSAGE},
            )
            return
        key, source = resolved
        # Truncate the key to an unlinkable six-char prefix. The full key
        # never lands in the audit log; the prefix is enough to disambiguate
        # two keys from different projects without leaking the secret.
        key_hint = f"{key[:6]}…"
        await self._audit_safe(
            event="tavily.ready",
            ref_ids={"source": source, "key_hint": key_hint},
        )

    async def run_one_tick(self) -> TickReport:
        """Run one scheduler tick; always writes tick_start + tick_end."""
        tick_id = uuid4()
        started = datetime.now(tz=UTC)
        mode = self.config.mode
        if agent_ticks_total is not None:
            agent_ticks_total.labels(mode=mode).inc()
        await self._audit_safe(
            event="tick_start",
            ref_ids={"tick_id": str(tick_id), "mode": mode},
        )
        # MT-14 — re-seed the heap from ``agent_signal_channels``
        # before the drive loop runs.  This is the fix for Bug 1
        # (2026-04-24 incident: the heap drained, never refilled,
        # ``stopped_reason=priority_floor`` for 17 hours).
        # Cheap: indexed query, ≤ N rows where N = adapter count.
        self._current_tick_id = tick_id
        self._channel_handle_by_kind = {}
        reseeded = await self._reseed_from_db_safe(now=started)

        # MT-593: forward user_id so per-tenant ratelimit buckets stay
        # isolated — pre-fix, tenant A's burst on a shared domain
        # silently degraded every other tenant's coordinator.
        budgets = make_tick_budget(
            mode,
            self.config.budgets,
            user_id=self.user_id,
        )
        self.scheduler.bind_budget(budgets)
        # T-507 — per-tick Tavily cap is independent of the scheduler's
        # TickBudget; reset to the configured cap at every tick boundary
        # so a single runaway tick cannot drain the daily free-tier.
        self.tavily_budget = TickTavilyBudget(
            cap=self.config.tools.tavily_tick_call_cap,
        )
        counters = {
            "tasks_completed": 0,
            "new_postings": 0,
            "verified_postings": 0,
            "closed_postings": 0,
            "signals_consumed": 0,
        }
        stopped: _StoppedReason = "normal"
        try:
            stopped = await self._drive_loop(budgets, counters)
        finally:
            self.scheduler.tick_reset()
            ended = datetime.now(tz=UTC)
            if agent_current_tick_wall_seconds is not None:
                agent_current_tick_wall_seconds.set(
                    (ended - started).total_seconds(),
                )
            if agent_priority_queue_length is not None:
                agent_priority_queue_length.set(len(self.scheduler))
            await self._audit_safe(
                event="tick_end",
                ref_ids={
                    "tick_id": str(tick_id),
                    "stopped_reason": stopped,
                    "tasks_completed": counters["tasks_completed"],
                    "reseeded": reseeded,
                },
            )
            # A-15: at tick boundary, promote any freshly-discovered agent
            # postings into ``job_listings`` so the existing ingest
            # pipeline picks them up without waiting for the next
            # ``flows/ingest`` run. Guarded by the kill switch.
            await self._promote_agent_postings_safe()

        tokens_spent = max(0, self._token_ceiling() - budgets.tokens_remaining)
        http_calls = max(0, self._http_ceiling() - budgets.http_remaining)

        # agentic_systems.md §362 — deterministic self-verification
        # pass at tick boundary. Zero LLM, zero I/O; checks counter
        # shape, budget overspend, stop-reason contract, and paused-
        # kinds coherence. A violation writes a single audit row but
        # never aborts the tick (OWASP least-agency).
        await self._self_verify_tick_safe(
            counters=counters,
            tokens_spent=tokens_spent,
            http_calls=http_calls,
            stopped_reason=stopped,
            budget=budgets,
        )

        return TickReport(
            tick_id=tick_id,
            started_at=started,
            ended_at=ended,
            stopped_reason=stopped,
            tokens_spent=tokens_spent,
            http_calls=http_calls,
            **counters,
        )

    async def _self_verify_tick_safe(
        self,
        *,
        counters: dict[str, int],
        tokens_spent: int,
        http_calls: int,
        stopped_reason: str,
        budget: TickBudget,
    ) -> None:
        """Run :func:`verify_tick_boundary` and audit the outcome.

        Swallows every failure — the self-verification pass is a safety
        net, not a critical path. A crash in the verifier itself must
        never mask a successful tick.
        """
        try:
            report = verify_tick_boundary(
                counters=counters,
                tokens_spent=tokens_spent,
                http_calls=http_calls,
                token_ceiling=self._token_ceiling(),
                http_ceiling=self._http_ceiling(),
                stopped_reason=stopped_reason,
                budget=budget,
            )
        except Exception:
            self._log.exception("coordinator.self_verify.crashed")
            return

        if report.ok:
            await self._audit_safe(
                event="tick_verify_ok",
                ref_ids={"stopped_reason": stopped_reason},
            )
            return

        self._log.warning(
            "coordinator.tick_verify.violations",
            count=len(report.violations),
            entries=[{"check": c, "detail": d} for c, d in report.violations],
        )
        await self._audit_safe(
            event="tick_verify_violations",
            ref_ids={"stopped_reason": stopped_reason},
            outputs=summarise_violations(report.violations),
        )

    async def _reseed_from_db_safe(
        self,
        *,
        now: datetime,
    ) -> int:
        """Re-seed the scheduler from ``agent_signal_channels`` (MT-14).

        Returns the number of channels actually pushed onto the heap.
        Skips channels already represented in the in-memory heap.
        No-op when ``HIREEX_AGENT__RESEED_FROM_DB`` is off.
        Best-effort: a missing table or transient connection fault is
        logged but never aborts the tick.
        """
        if not _reseed_from_db_enabled():
            return 0
        try:
            async with self.session_factory() as session:
                # MT-255: scope to this coordinator's owning user so
                # tenant A's tick advances only A's next_fire_at.
                handles = await reseed_due_channels(
                    session,
                    now=now,
                    user_id=self.user_id,
                )
        except Exception:
            self._log.exception("coordinator.reseed.query_failed")
            return 0
        if not handles:
            return 0
        for h in handles:
            self._channel_handle_by_kind[h.kind] = h
        existing = {
            t.metadata.get("channel_kind")
            for t in list(self.scheduler._heap)  # type: ignore[attr-defined]
            if t.kind == TaskKind.CRAWL_SIGNAL_CHANNEL
        }
        pushed = 0
        for handle in handles:
            if handle.kind in existing:
                continue
            self.scheduler.push(
                Task(
                    priority=1.0,
                    due_ts=now,
                    kind=TaskKind.CRAWL_SIGNAL_CHANNEL,
                    target_id=uuid4(),
                    metadata={
                        "channel_kind": handle.kind,
                        "poll_freq": handle.poll_freq_seconds,
                        "reseeded_from_db": True,
                        "signal_strength": 0.6,
                        "baseline_freshness": 1.0,
                    },
                ),
            )
            pushed += 1
        return pushed

    async def _writeback_channel_safe(
        self,
        outcome: dict[str, Any],
    ) -> None:
        """Persist next_fire_at / failure counters after dispatch (MT-14).

        No-op for non-``crawl_signal_channel`` outcomes. For those,
        bumps ``next_fire_at`` forward by ``poll_freq`` on success or
        by the back-off table on failure (3 strikes flips to
        ``quarantined``). One UPDATE per channel per tick.
        """
        if outcome.get("kind") != "crawl_signal_channel":
            return
        channel_kind = outcome.get("channel")
        if not channel_kind:
            return
        handle = self._channel_handle_by_kind.get(str(channel_kind))
        if handle is None:
            # Boot-time scheduled channel that hasn't been re-seeded
            # from the DB yet.  Next tick will reconcile.
            return
        status = outcome.get("status")
        try:
            async with self.session_factory() as session:
                if status in {"ok", "empty"}:
                    await record_success(session, handle)
                elif status == "failed":
                    err = (
                        outcome.get("reason") or outcome.get("error") or "unknown_error"
                    )
                    quarantined = await record_failure(
                        session,
                        handle,
                        error=str(err),
                        audit=self.audit,
                        session_id=self.session_id,
                    )
                    if quarantined:
                        self._log.warning(
                            "coordinator.channel_quarantined",
                            channel=channel_kind,
                            failures=handle.consecutive_failures + 1,
                        )
                else:
                    return
                await session.commit()
        except Exception:
            self._log.exception(
                "coordinator.writeback.failed",
                channel=channel_kind,
            )

    async def _drive_loop(
        self,
        budgets: TickBudget,
        counters: dict[str, int],
    ) -> _StoppedReason:
        """Pop + dispatch until a stop condition fires. Returns the reason.

        An empty heap is treated as ``priority_floor`` — blueprint §9.2
        stops the session when "priority_queue.top().priority < floor for
        K ticks", and an empty queue is semantically identical to "no
        task above the floor". Returning ``normal`` here would prevent
        :meth:`run_session` from ever incrementing ``floor_streak`` and
        the diminishing-returns gate would never fire.
        """
        if len(self.scheduler) == 0:
            return "priority_floor"
        while len(self.scheduler):
            stop = self._pre_pop_stop(budgets)
            if stop is not None:
                return stop
            task = self.scheduler.pop()
            if task is None:
                return "priority_floor"
            outcome = await self._dispatch_one(task)
            counters["tasks_completed"] += 1
            self._tally_outcome(outcome, counters)
            # MT-14 — atomic write-back: bump ``next_fire_at`` /
            # failure counters / quarantine state on the channel row.
            await self._writeback_channel_safe(outcome)
            self.scheduler.recompute_priorities(self.state, self._boot_plan)
            await self._audit_safe(
                event="task_completed",
                ref_ids=task.ref_ids(),
                outputs={"outcome": outcome},
            )
        return "normal"

    def _pre_pop_stop(self, budgets: TickBudget) -> _StoppedReason | None:
        """Return the stop reason if we must break before popping, else ``None``."""
        if self._stop_event.is_set():
            return "stop_called"
        if budgets.time_remaining() <= 0:
            return "budget_wall"
        if budgets.tokens_remaining <= 0:
            return "budget_tokens"
        if budgets.http_remaining <= 0:
            return "budget_http"
        if not budgets.allow_any_kind():
            if budgets.http_remaining <= 0:
                return "budget_http"
            return "budget_tokens"
        return None

    async def run_daemon(self) -> None:
        """Loop indefinitely on ``tick_interval_seconds`` with signal handlers."""
        self._require_enabled()
        self._register_signal_handlers()
        await self.boot()
        while not self._stop_event.is_set():
            await self._pause_event.wait()
            await self.run_one_tick()
            if self._stop_event.is_set():
                break
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.config.tick_interval_seconds,
                )
            except TimeoutError:
                continue

    async def run_session(self) -> SessionReport:
        """Run to diminishing returns / budget exhaustion (§13.2).

        Blueprint §9.2 defines the diminishing-returns gate as
        ``|new JobPostings in last K ticks| < ε`` — the *sum* over the
        trailing K-tick window, not the inter-tick delta. A session
        producing ``[10, 10, 10]`` new postings per tick is steady-
        output, not diminishing: inter-tick delta is zero but the sum
        is 30. Tracked here via a ``last_k_new`` window.
        """
        self._require_enabled()
        now = datetime.now(tz=UTC)
        report = SessionReport(
            session_id=self.session_id,
            started_at=now,
            ended_at=now,
        )
        await self.boot()
        floor_streak = 0
        last_k_new: list[int] = []
        k_consec, eps = 3, 1
        budget_reasons = {"budget_wall", "budget_tokens", "budget_http"}
        stopped: _SessionStop = "stop_called"
        while not self._stop_event.is_set():
            tick = await self.run_one_tick()
            report.ticks.append(tick)
            floor_streak = (
                floor_streak + 1 if tick.stopped_reason == "priority_floor" else 0
            )
            last_k_new.append(int(tick.new_postings))
            if len(last_k_new) > k_consec:
                last_k_new.pop(0)
            delta_window_full = len(last_k_new) >= k_consec
            delta_diminishing = delta_window_full and sum(last_k_new) < eps
            if floor_streak >= k_consec and delta_diminishing:
                stopped = "diminishing_returns"
                break
            if tick.stopped_reason in budget_reasons:
                stopped = "budget_exhausted"
                break
            if tick.stopped_reason == "stop_called":
                stopped = "stop_called"
                break
        report.ended_at = datetime.now(tz=UTC)
        report.stopped_reason = stopped
        return report

    async def stop(self) -> None:
        """Signal the loop to halt gracefully between tasks."""
        self._stop_event.set()
        self._pause_event.set()

    async def pause(self) -> None:
        """Pause the daemon loop at the next tick boundary."""
        self._pause_event.clear()

    async def resume(self) -> None:
        """Un-pause the daemon loop."""
        self._pause_event.set()

    async def _dispatch_one(self, task: Task) -> dict[str, Any]:
        """Run one task through :mod:`core.agents.dispatch`; swallow errors."""
        try:
            return await dispatch_task(self, task)
        except Exception as exc:
            self._log.exception(
                "coordinator.dispatch.error",
                kind=task.kind.value,
            )
            return {
                "outcome": "error",
                "kind": task.kind.value,
                "reason": type(exc).__name__,
            }

    @staticmethod
    def _tally_outcome(
        outcome: dict[str, Any],
        counters: dict[str, int],
    ) -> None:
        """Fold a dispatch outcome into the tick's running counters."""
        kind = outcome.get("kind")
        if kind == "crawl_signal_channel":
            counters["signals_consumed"] += int(
                outcome.get("signals_emitted") or 0,
            )
        elif kind == "verify_jobposting":
            status = outcome.get("status")
            if status == "live":
                counters["verified_postings"] += 1
            elif status in {"closed", "404"}:
                counters["closed_postings"] += 1
        elif kind == "fire_query":
            # dispatch_fire_query returns {"new": N, "dup": M, ...}. Fold
            # ``new`` into the tick-level new_postings counter so
            # ``TickReport.new_postings`` and the §13.2 diminishing-
            # returns detector in ``run_session`` actually observe
            # progress. Without this, ``new_postings`` stays 0 forever
            # and the session loop trips ``diminishing_returns`` after
            # the first three ticks regardless of actual query yield.
            counters["new_postings"] += int(outcome.get("new") or 0)

    async def _promote_agent_postings_safe(self) -> None:
        """Promote live agent postings into ``job_listings`` (A-15).

        No-op when ``[agent].enabled=false`` (defensive: the promote
        helper itself also short-circuits on the flag). Swallows any
        failure so a flaky ingest bridge never aborts a tick.
        """
        if not self.config.enabled:
            return
        try:
            from flows.agent_ingest import (
                promote_agent_postings_to_ingest,
            )

            async with self.session_factory() as session:
                await promote_agent_postings_to_ingest(
                    session,
                    config=self.config,
                )
                await session.commit()
        except Exception:
            self._log.exception("coordinator.agent_ingest.failed")

    async def _audit_safe(
        self,
        *,
        event: str,
        ref_ids: dict[str, Any] | None = None,
        outputs: dict[str, Any] | None = None,
    ) -> None:
        """Write an audit row without crashing the tick on failure.

        When :attr:`audit` has no bound session (the coordinator was
        built from the FastAPI factory which defers session binding per
        §14.3), a short-lived :class:`AsyncSession` is opened via
        :attr:`session_factory`, bound to the audit log, the write is
        committed, and the binding is released. Any failure is logged
        but never re-raised so one bad tick boundary never aborts the
        loop.
        """
        if getattr(self.audit, "_session", None) is not None:
            # Caller (typically :meth:`boot`) already bound a session.
            try:
                await self.audit.write(
                    event=event,
                    ref_ids=ref_ids or {},
                    outputs=outputs,
                    session_id=self.session_id,
                )
            except Exception:
                self._log.exception(
                    "coordinator.audit.write_failed",
                    audit_event=event,
                )
            return
        # Open a fresh session for this single write + commit.
        try:
            async with self.session_factory() as session:
                self._bind_audit_session(session)
                try:
                    await self.audit.write(
                        event=event,
                        ref_ids=ref_ids or {},
                        outputs=outputs,
                        session_id=self.session_id,
                    )
                    await session.commit()
                finally:
                    self._bind_audit_session(None)
        except Exception:
            self._log.exception(
                "coordinator.audit.write_failed",
                audit_event=event,
            )

    def _bind_audit_session(self, session: Any | None) -> None:
        """Best-effort bind a session onto :attr:`audit` (tolerates stubs).

        Unit-test fakes (``_AuditSpy`` in ``tests/unit``) carry no
        ``_session`` slot and no ``bind_session`` method; for them this
        is a silent no-op — their ``write`` never touches a session.
        """
        bind = getattr(self.audit, "bind_session", None)
        if callable(bind):
            bind(session)
            return
        # Plain attribute assignment for fakes that expose ``_session``.
        try:
            self.audit._session = session  # type: ignore[attr-defined]
        except AttributeError:
            return

    def _register_signal_handlers(self) -> None:
        """Bind SIGTERM / SIGINT to :meth:`stop` (best-effort)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(
                    sig,
                    lambda: asyncio.create_task(self.stop()),
                )
            except (NotImplementedError, RuntimeError, ValueError):
                continue

    async def _load_boot_inputs(self) -> BootInputs:
        """Load ``candidate_profile.toml`` + ``search_queries.toml``."""
        cfg_dir = Path("config")
        profile: dict[str, Any] = {}
        queries: dict[str, Any] = {}
        p_path = cfg_dir / "candidate_profile.toml"
        q_path = cfg_dir / "search_queries.toml"
        if p_path.exists():
            with p_path.open("rb") as fp:
                profile = tomli.load(fp)
        if q_path.exists():
            with q_path.open("rb") as fp:
                queries = tomli.load(fp)
        return BootInputs(profile=profile, search_queries=queries)

    def _require_enabled(self) -> None:
        """Raise :class:`AgentDisabledError` when the agent is off."""
        if not self.config.enabled:
            raise AgentDisabledError(
                "set [agent].enabled=true in settings.toml",
            )

    def _token_ceiling(self) -> int:
        """Token ceiling for the current mode."""
        b = self.config.budgets
        return (
            b.tick_token_ceiling
            if self.config.mode == "daemon"
            else (b.session_token_ceiling)
        )

    def _http_ceiling(self) -> int:
        """HTTP-call ceiling for the current mode."""
        b = self.config.budgets
        return (
            b.tick_http_ceiling
            if self.config.mode == "daemon"
            else (b.session_http_ceiling)
        )


__all__ = (
    "AgentDisabledError",
    "Coordinator",
    "SessionReport",
    "TickBudget",
    "TickReport",
)
