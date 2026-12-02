"""``extract_custom_html`` probe — Path D of the extraction cascade (§7.1).

Last-resort LLM extraction when ATS fingerprinting, schema.org JSON-LD,
and CSS heuristics all fail on a careers page. HTML is normalized +
truncated to 30k chars *before* the cache key is computed so the same
logical page (modulo boilerplate) always hits the same ``agent_probes``
row.

Default-on-error: empty ``ExtractHtmlOutput``. The cascade caller treats
an empty list as "no postings here" rather than re-queuing the URL, so a
probe outage degrades gracefully instead of amplifying traffic.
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
from core.agents.probes.schemas import ExtractHtmlInput, ExtractHtmlOutput
from core.llm.backends.openrouter import AllTiersExhausted

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from core.agents.audit_log import AuditLog
    from core.llm.backends.openrouter import OpenRouterBackend


log = logging.getLogger(__name__)

# Maximum HTML body surfaced to the LLM after normalization. Matches the
# §7.1 ticket contract: 30k chars keeps us inside cheap-model context
# windows with room left for the prompt + JSON response.
_HTML_TRUNCATE_CHARS = 30_000



# excluded-pending-rewrite: the HTML normalizer (core.agents.extraction) is
# removed; ``_safe_normalize`` falls back to raw truncation.
def normalize(html: str, *, max_chars: int = 30_000) -> str:
    """Stub for the removed HTML normalizer (excluded-pending-rewrite)."""
    raise NotImplementedError("excluded-pending-rewrite: html normalizer removed")

class ExtractCustomHtmlProbe(Probe):
    """Extract up to 50 job postings from a normalized careers page."""

    kind: ClassVar[str] = "extract_custom_html"
    max_output_tokens: ClassVar[int] = 5000
    prompt_file: ClassVar[str] = "prompts/agent_extract_custom_html.md"

    def _safe_normalize(self, html: str) -> str:
        """Normalize + truncate. Falls back to raw truncation if stub raises.

        ``core.agents.extraction.html_normalize.normalize`` is an A-11
        implementation target and currently raises
        ``NotImplementedError``. We still need a stable cache key today,
        so the fallback is a deterministic raw truncation.
        """
        try:
            normalized = normalize(html, max_chars=_HTML_TRUNCATE_CHARS)
        except NotImplementedError:
            normalized = html
        return normalized[:_HTML_TRUNCATE_CHARS]

    def cache_key(self, inputs: ExtractHtmlInput) -> str:
        """sha256 of ``(normalized_html, company_domain)`` canonical JSON."""
        normalized = self._safe_normalize(inputs.html)
        return sha256(
            canonical_form(
                {"html": normalized, "domain": inputs.company_domain},
            ),
        ).hexdigest()

    async def __call__(
        self,
        *,
        inputs: ExtractHtmlInput,
        backend: OpenRouterBackend,
        session: AsyncSession,
        audit: AuditLog | None = None,
    ) -> ExtractHtmlOutput:
        """Run the probe; return cached or fresh extraction.

        Args:
            inputs: validated ``ExtractHtmlInput``.
            backend: shared ``OpenRouterBackend`` with the N-tier chain.
            session: caller-owned async session; this method flushes but
                does not commit.
            audit: optional :class:`AuditLog`. When present, a
                ``probe_all_tiers_exhausted`` row is appended on
                :class:`AllTiersExhausted`.

        Returns:
            The parsed :class:`ExtractHtmlOutput`. On
            :class:`AllTiersExhausted`, returns an empty-list default
            (blueprint §14.2) instead of raising.
        """
        key = self.cache_key(inputs)

        cached = await self._lookup_cached(session, key)
        if cached is not None:
            agent_probe_cache_hits_total.labels(kind=self.kind).inc()
            return ExtractHtmlOutput.model_validate(cached.output)
        agent_probe_cache_misses_total.labels(kind=self.kind).inc()

        # Mutate the inputs to the normalized HTML so the prompt text
        # matches the cache-key input — avoids sending the 4 MB original
        # to the LLM when the normalized view is 30k.
        rendered_inputs = inputs.model_copy(
            update={"html": self._safe_normalize(inputs.html)},
        )
        started = time.perf_counter()
        try:
            out = await backend.complete_chain(
                prompt=self._render_prompt(rendered_inputs),
                response_model=ExtractHtmlOutput,
            )
        except AllTiersExhausted as exc:
            log.warning(
                "extract_custom_html: all tiers exhausted for domain=%s",
                inputs.company_domain,
            )
            if audit is not None:
                await audit.write(
                    event="probe_all_tiers_exhausted",
                    inputs={"kind": self.kind, "input_hash": key},
                    ref_ids={"kind": self.kind, "input_hash": key},
                    notes=str(exc),
                )
            # Default-on-error per blueprint §14.2.
            return ExtractHtmlOutput(postings=[])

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
        # agentic_systems.md §47 — emit a success-path audit row with
        # the probe's self-reported reasoning summary so the chain
        # carries *why* Path D extracted N postings (or 0) without
        # rerunning the LLM. Audit failure is swallowed per §14.2.
        if audit is not None:
            summary = self.reasoning_summary(out)
            try:
                await audit.write(
                    event="probe_completed",
                    ref_ids={
                        "kind": self.kind,
                        "input_hash": key,
                        "postings_emitted": len(out.postings),
                    },
                    outputs={
                        "postings_emitted": len(out.postings),
                        "reasoning": summary,
                    },
                )
            except Exception:
                log.debug(
                    "extract_custom_html.audit_write_failed input_hash=%s",
                    key,
                )
        return out


__all__ = ("ExtractCustomHtmlProbe",)
