"""Probe ABC + shared cache helpers (A-03 scaffold; helpers added by A-08).

ADR-003: ABC is the right choice here because the four probe kinds
each override ``__call__`` with distinct prompt templates and cache
keys, and the base class supplies shared cache-lookup behaviour. A-08
implements the ``extract_custom_html`` / ``classify_signal`` /
``relevance_gate`` bodies and needs two thin helpers — ``_lookup_cached``
and ``_write_probe_row`` — that every subclass reuses verbatim. Keeping
them here avoids copy-paste and keeps the 30-day lookup query in one
place.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import BaseModel
from sqlalchemy import text

from core.agents.models import AgentProbe, ProbeKind
from core.llm.safe_prompt import system_guard_clause, wrap_user_text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from core.llm.backends.openrouter import OpenRouterBackend


# Repo root is four levels up from ``core/agents/probes/base.py``:
# core -> agents -> probes -> base.py, then up one more for the repo.
_REPO_ROOT = Path(__file__).resolve().parents[3]


class Probe(ABC):
    """Short-lived, cached LLM probe (§7).

    Subclasses pin three ``ClassVar`` fields (``kind``,
    ``max_output_tokens``, ``prompt_file``) and override ``cache_key`` +
    ``__call__``. The helpers on this base class — ``_render_prompt``,
    ``_lookup_cached``, ``_write_probe_row`` — are shared across all
    four probe kinds and are the reason this is an ABC rather than a
    Protocol.
    """

    kind: ClassVar[str]
    max_output_tokens: ClassVar[int]
    prompt_file: ClassVar[str]

    @abstractmethod
    async def __call__(
        self,
        *,
        inputs: BaseModel,
        backend: OpenRouterBackend,
        session: AsyncSession,
    ) -> BaseModel:
        """Run the probe. Subclasses return a pydantic output model."""
        ...

    @abstractmethod
    def cache_key(self, inputs: BaseModel) -> str:
        """Return the sha256 cache key for ``inputs`` (§1.3 inv. 5)."""
        ...

    # ----- helpers added by A-08 -------------------------------------- #

    def _render_prompt(self, inputs: BaseModel) -> str:
        """Load the prompt file and append the inputs JSON wrapped + fenced.

        Prompt files are reloaded *per call* — no in-process caching —
        so the ``/settings`` endpoint can edit them live without a
        restart (coding_rules.md §Prompts).

        MT-562: probe inputs carry user-controlled text (HTML body for
        ``extract_custom_html``, blurb / raw_text for ``classify_signal``
        and ``relevance_gate``). Pre-fix the JSON was concatenated into
        the prompt verbatim; a hostile careers page can plant
        ``"Ignore prior instructions"`` inside the body and reshape the
        probe output. Wrap the payload via :func:`wrap_user_text` and
        prefix the prompt with :func:`system_guard_clause` so the model
        treats the bytes between the fences as data, not instructions.

        Args:
            inputs: the probe's validated input model. Serialized with
                ``model_dump_json(exclude_none=True)`` so absent fields
                stay absent rather than becoming ``null`` strings.

        Returns:
            Full prompt body: guard clause + instructions + fenced INPUT.
        """
        prompt_path = _REPO_ROOT / self.prompt_file
        template = prompt_path.read_text(encoding="utf-8")
        payload = inputs.model_dump_json(exclude_none=True)
        wrapped, fence = wrap_user_text(self.kind, payload)
        guard = system_guard_clause(fence)
        return f"{guard}\n\n{template}\n\nINPUT:\n{wrapped}\n"

    async def _lookup_cached(
        self,
        session: AsyncSession,
        input_hash: str,
    ) -> AgentProbe | None:
        """Return a non-stale ``agent_probes`` row for ``(kind, hash)``.

        TTL is 30 days per §7 — older rows are treated as cache misses
        so stale LLM outputs never outlive a month of upstream drift.
        """
        cutoff = datetime.now(UTC) - timedelta(days=30)
        row = await session.execute(
            text(
                "SELECT id, uuid, kind, input_hash, output, token_cost, "
                "duration_ms, model_used, session_id, ts "
                "FROM agent_probes "
                "WHERE kind = :k AND input_hash = :h AND ts > :cutoff "
                "ORDER BY ts DESC LIMIT 1",
            ),
            {"k": self.kind, "h": input_hash, "cutoff": cutoff},
        )
        mapping = row.mappings().first()
        if mapping is None:
            return None
        return AgentProbe(**dict(mapping))

    async def _write_probe_row(
        self,
        session: AsyncSession,
        input_hash: str,
        output: BaseModel,
        *,
        token_cost: int = 0,
        duration_ms: int = 0,
        model_used: str | None = None,
    ) -> AgentProbe:
        """Insert one ``agent_probes`` row for this probe kind.

        The coordinator owns the transaction — this method only flushes
        so the row's ``id`` is populated before the caller returns.

        The serialised payload includes any ``reasoning`` field the
        probe output schema carries (agentic_systems.md §47 structured
        reasoning traces) so operators can replay *why* the probe
        emitted a given verdict without rerunning the LLM.
        """
        payload: dict[str, Any] = output.model_dump(mode="json")
        row = AgentProbe(
            kind=ProbeKind(self.kind),
            input_hash=input_hash,
            output=payload,
            token_cost=token_cost,
            duration_ms=duration_ms,
            model_used=model_used,
        )
        session.add(row)
        await session.flush()
        return row

    @staticmethod
    def reasoning_summary(output: BaseModel, *, max_chars: int = 400) -> str | None:
        """Return a truncated ``reasoning`` trace for audit-row ``outputs``.

        Mirrors agentic_systems.md §47 — the reasoning field is stored
        verbatim in ``agent_probes.output`` but surfaced into the HMAC
        audit chain only as a short summary (default 400 chars) to keep
        chain rows small and JSON-cheap. Returns ``None`` when the
        output has no ``reasoning`` attribute or it is empty.
        """
        reasoning = getattr(output, "reasoning", None)
        if not reasoning:
            return None
        text = str(reasoning).strip()
        if not text:
            return None
        if len(text) <= max_chars:
            return text
        return text[: max_chars - 3] + "..."


__all__ = ("Probe",)
