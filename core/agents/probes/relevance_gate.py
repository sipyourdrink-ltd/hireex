"""``relevance_gate`` probe — §7.3 optional pre-promotion filter.

Runs when a newly discovered Company lands via signal expansion *and*
budgets force a tiebreaker. Returns ``high | medium | low | unknown``;
the coordinator (A-12) keeps ``high`` companies, drops ``low``, and
treats ``medium`` / ``unknown`` as deferred (re-evaluate next tick).

Default-on-error: ``verdict="unknown"`` — **never** ``"high"``. Blueprint
§14.2 calls this out explicitly: a silent high-verdict default on probe
error corrupts the relevance signal and poisons downstream prioritization.
"""

from __future__ import annotations

from hashlib import sha256
import logging
import time
from typing import TYPE_CHECKING, ClassVar

from core.agents.audit import canonical_form
from core.agents.metrics import (
    agent_probe_cache_hits_total,
    agent_probe_cache_misses_total,
    agent_tokens_spent_total,
)
from core.agents.probes.base import Probe
from core.agents.probes.schemas import (
    RelevanceGateInput,
    RelevanceGateOutput,
)
from core.llm.backends.openrouter import AllTiersExhausted

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from core.agents.audit_log import AuditLog
    from core.llm.backends.openrouter import OpenRouterBackend


log = logging.getLogger(__name__)


class RelevanceGateProbe(Probe):
    """Four-way relevance gate for a new Company row."""

    kind: ClassVar[str] = "relevance_gate"
    max_output_tokens: ClassVar[int] = 120
    prompt_file: ClassVar[str] = "prompts/agent_relevance_gate.md"

    def cache_key(self, inputs: RelevanceGateInput) -> str:
        """sha256 of ``(company_domain, blurb)`` canonical JSON.

        ``target_sectors`` / ``core_stack`` live in the prompt body but
        not the cache key: the user's sector preferences change often
        enough that a per-user hash would thrash the cache, and the gate
        cares mostly about the company-side text.
        """
        return sha256(
            canonical_form(
                {
                    "company_domain": inputs.company_domain,
                    "blurb": inputs.blurb,
                },
            ),
        ).hexdigest()

    async def __call__(
        self,
        *,
        inputs: RelevanceGateInput,
        backend: OpenRouterBackend,
        session: AsyncSession,
        audit: AuditLog | None = None,
    ) -> RelevanceGateOutput:
        """Run the probe; return cached or fresh verdict.

        Args:
            inputs: validated ``RelevanceGateInput``.
            backend: shared ``OpenRouterBackend`` with the N-tier chain.
            session: caller-owned async session; this method flushes
                but never commits.
            audit: optional :class:`AuditLog`. A
                ``probe_all_tiers_exhausted`` row is written on
                :class:`AllTiersExhausted`.

        Returns:
            ``RelevanceGateOutput``. On :class:`AllTiersExhausted`,
            returns ``verdict="unknown"`` — never ``"high"``.
        """
        key = self.cache_key(inputs)

        cached = await self._lookup_cached(session, key)
        if cached is not None:
            agent_probe_cache_hits_total.labels(kind=self.kind).inc()
            return RelevanceGateOutput.model_validate(cached.output)
        agent_probe_cache_misses_total.labels(kind=self.kind).inc()

        started = time.perf_counter()
        try:
            out = await backend.complete_chain(
                prompt=self._render_prompt(inputs),
                response_model=RelevanceGateOutput,
            )
        except AllTiersExhausted as exc:
            log.warning(
                "relevance_gate: all tiers exhausted for domain=%s",
                inputs.company_domain,
            )
            if audit is not None:
                await audit.write(
                    event="probe_all_tiers_exhausted",
                    inputs={"kind": self.kind, "input_hash": key},
                    ref_ids={"kind": self.kind, "input_hash": key},
                    notes=str(exc),
                )
            # Default-on-error per blueprint §14.2: NEVER "high".
            return RelevanceGateOutput(verdict="unknown")

        duration_ms = int((time.perf_counter() - started) * 1000)
        agent_tokens_spent_total.labels(probe_kind=self.kind).inc(
            self.max_output_tokens,
        )
        await self._write_probe_row(
            session,
            key,
            out,
            token_cost=self.max_output_tokens,
            duration_ms=duration_ms,
        )
        # agentic_systems.md §47 — emit a success-path audit row
        # carrying the probe's self-reported reasoning summary so an
        # operator replaying the HMAC chain can see *why* a company
        # was kept / demoted without rerunning the LLM.
        if audit is not None:
            summary = self.reasoning_summary(out)
            try:
                await audit.write(
                    event="probe_completed",
                    ref_ids={
                        "kind": self.kind,
                        "input_hash": key,
                        "verdict": out.verdict,
                    },
                    outputs={
                        "verdict": out.verdict,
                        "reasoning": summary,
                    },
                )
            except Exception:
                log.debug(
                    "relevance_gate.audit_write_failed input_hash=%s",
                    key,
                )
        return out


__all__ = ("RelevanceGateProbe",)
