"""``classify_signal`` probe — §7.2 signal-to-company fallback.

Runs only when §4.2 deterministic resolution (URL parse, known-domain
lookup, ATS fingerprint) has exhausted. Returns one of three verdicts
plus an optional domain; the coordinator (A-11) translates those into
``AgentCompany`` upserts or drops the signal.

Default-on-error: ``verdict="ambiguous"``. An "ambiguous" verdict never
promotes a company — it just means "try again later". A transient probe
outage therefore slows discovery instead of corrupting the graph.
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
    ClassifySignalInput,
    ClassifySignalOutput,
)
from core.llm.backends.openrouter import AllTiersExhausted

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from core.agents.audit_log import AuditLog
    from core.llm.backends.openrouter import OpenRouterBackend


log = logging.getLogger(__name__)


class ClassifySignalProbe(Probe):
    """Bounded LLM classifier for one raw hiring signal."""

    kind: ClassVar[str] = "classify_signal"
    max_output_tokens: ClassVar[int] = 200
    prompt_file: ClassVar[str] = "prompts/agent_classify_signal.md"

    def cache_key(self, inputs: ClassifySignalInput) -> str:
        """sha256 of ``(raw_text, channel_hint)`` canonical JSON."""
        return sha256(
            canonical_form(
                {
                    "raw_text": inputs.raw_text,
                    "channel_hint": inputs.channel_hint,
                },
            ),
        ).hexdigest()

    async def __call__(
        self,
        *,
        inputs: ClassifySignalInput,
        backend: OpenRouterBackend,
        session: AsyncSession,
        audit: AuditLog | None = None,
    ) -> ClassifySignalOutput:
        """Run the probe; return cached or fresh classification.

        Args:
            inputs: validated ``ClassifySignalInput``.
            backend: shared ``OpenRouterBackend`` with the N-tier chain.
            session: caller-owned async session; this method flushes
                but never commits.
            audit: optional :class:`AuditLog`. A
                ``probe_all_tiers_exhausted`` row is written on
                :class:`AllTiersExhausted`.

        Returns:
            ``ClassifySignalOutput``. On :class:`AllTiersExhausted`,
            returns an ``ambiguous`` default (blueprint §14.2).
        """
        key = self.cache_key(inputs)

        cached = await self._lookup_cached(session, key)
        if cached is not None:
            agent_probe_cache_hits_total.labels(kind=self.kind).inc()
            return ClassifySignalOutput.model_validate(cached.output)
        agent_probe_cache_misses_total.labels(kind=self.kind).inc()

        started = time.perf_counter()
        try:
            out = await backend.complete_chain(
                prompt=self._render_prompt(inputs),
                response_model=ClassifySignalOutput,
            )
        except AllTiersExhausted as exc:
            log.warning(
                "classify_signal: all tiers exhausted for channel=%s",
                inputs.channel_hint,
            )
            if audit is not None:
                await audit.write(
                    event="probe_all_tiers_exhausted",
                    inputs={"kind": self.kind, "input_hash": key},
                    ref_ids={"kind": self.kind, "input_hash": key},
                    notes=str(exc),
                )
            # Default-on-error per blueprint §14.2.
            return ClassifySignalOutput(verdict="ambiguous")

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
        # agentic_systems.md §47 — emit a success audit row with the
        # probe's self-reported reasoning summary so the HMAC chain
        # carries "why did this signal classify this way?" without
        # rerunning the LLM. Never raises — audit failure is structlog-
        # mirrored inside AuditLog.write and must not abort the tick.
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
                    "classify_signal.audit_write_failed input_hash=%s",
                    key,
                )
        return out


__all__ = ("ClassifySignalProbe",)
