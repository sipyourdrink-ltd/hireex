"""Live DB-backed view over the ``agent_*`` tables (A-14).

Typed facade the coordinator, probes, and adapters talk to. Each public
method opens a short-lived :class:`AsyncSession` via
``session_factory`` so the state never pins a session across tick
boundaries or long HTTP fetches — the coordinator can therefore keep
one :class:`GraphState` instance alive for the lifetime of the agent
without blocking asyncpg's
``idle_in_transaction_session_timeout`` kill window.

Implements the minimum surface :mod:`core.agents.coordinator`,
:mod:`core.agents.dispatch`, :mod:`core.agents.signal_resolution`, and
the A-09 signal adapters actually call: ``get_last_fired_ts``,
``signal_exists``, ``upsert_ats``, and a handful of read helpers. The
scaffold's pinned surface is preserved for tests that ``mock`` or
subclass this class.

Memory surface (agentic_systems.md §5 CoALA: working / procedural /
semantic / episodic)
----------------------------------------------------------------------
The agent persists four memory flavours across three existing tables:

* **Episodic** — ``agent_audit_entries`` (HMAC-chained event stream).
  Retrieval: :meth:`recent_audit_events`, :meth:`audit_events_by_kind`.
* **Semantic** — ``agent_probes`` cache (by input_hash, 30d TTL) +
  ``agent_job_postings.embedding`` pgvector. Retrieval:
  :meth:`recent_probe_outputs`.
* **Procedural** — cached ``boot_decomposition`` probe row (seed
  queries, expansion rules, negative filters) treated as the rule-book.
  Retrieval: :meth:`latest_boot_plan_row`.
* **Working** — per-session in-process scratch bag on :attr:`_working`
  so the coordinator can thread a short-term context dict across
  dispatch steps without re-derivation. Retrieval: :meth:`working_get`
  / mutation: :meth:`working_set`.

Each retrieval helper is read-only, bounded (``limit`` default 25), and
swallows transient DB failures into an empty list so one bad row never
aborts a tick. Stays 100% inside Postgres — agentic_systems.md §141
explicitly blesses pgvector-on-Postgres as 2026 SOTA; no external
memory framework (Mem0 / Letta / Zep) is introduced.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import text

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from contextlib import AbstractAsyncContextManager

    from sqlalchemy.ext.asyncio import AsyncSession

    from core.agents.schemas import CompanyDTO, JobPostingDTO, SignalDTO

log = logging.getLogger(__name__)

# Upper bound on any single retrieval helper — keeps per-tick memory
# reads cheap even when the chain / probe tables have grown large.
_MEM_MAX_LIMIT: int = 100


class GraphState:
    """DB-backed facade over the ``agent_*`` tables (§1).

    ``session_factory`` is an async-context-manager factory — typically
    :func:`core.db.engine.get_session`. Each method opens its own
    session; none hold one across awaits to external I/O.
    """

    def __init__(
        self,
        *,
        session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]]
        | None = None,
        session: AsyncSession | None = None,
    ) -> None:
        """Bind to a session factory (preferred) or a single session.

        Either a ``session_factory`` callable returning an async CM, or
        a single ``session`` (wrapped in a no-op CM), must be provided.
        Both-``None`` is legal so the tests that stub every method with
        ``monkeypatch`` can still construct an instance.
        """
        self._session_factory = session_factory
        self._static_session = session
        # Working memory (CoALA §5): in-process scratch bag cleared on
        # process restart. Never persisted — anything worth keeping
        # lands in one of the three DB-backed stores instead.
        self._working: dict[str, Any] = {}

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[AsyncSession]:
        """Yield an :class:`AsyncSession` — new per call when factory-bound."""
        if self._session_factory is not None:
            async with self._session_factory() as session:
                yield session
            return
        if self._static_session is not None:
            yield self._static_session
            return
        raise RuntimeError(
            "GraphState has no session_factory or session; "
            "construct with session_factory=get_session for live DB I/O.",
        )

    # ------------------------------------------------------------------ #
    # Adapter-facing surface (A-09).
    # ------------------------------------------------------------------ #

    async def get_last_fired_ts(self, kind: str) -> datetime | None:
        """Return ``agent_signal_channels.last_fired_ts`` for ``kind``."""
        try:
            async with self._session() as session:
                row = await session.execute(
                    text(
                        "SELECT last_fired_ts FROM agent_signal_channels "
                        "WHERE kind = :kind LIMIT 1",
                    ),
                    {"kind": kind},
                )
                return row.scalar()
        except Exception:
            # Missing table / transient failure → unbounded first fetch.
            return None

    async def signal_exists(
        self,
        *,
        url: str | None = None,
        raw_text: str | None = None,
    ) -> bool:
        """Return ``True`` when an ``agent_signals`` row already matches."""
        if not url and not raw_text:
            return False
        clauses: list[str] = []
        params: dict[str, Any] = {}
        if url:
            clauses.append("url = :url")
            params["url"] = url
        if raw_text:
            clauses.append("raw_text = :raw_text")
            params["raw_text"] = raw_text
        where = " OR ".join(clauses)
        try:
            async with self._session() as session:
                row = await session.execute(
                    text(
                        f"SELECT 1 FROM agent_signals WHERE {where} "  # noqa: S608
                        "LIMIT 1",
                    ),
                    params,
                )
                return row.scalar() is not None
        except Exception:
            return False

    # ------------------------------------------------------------------ #
    # Coordinator / dispatch-facing surface.
    # ------------------------------------------------------------------ #

    async def upsert_ats(
        self,
        company_id: int,
        fp: dict[str, Any],
    ) -> None:
        """Set ``agent_companies.ats`` for ``company_id`` (JSONB merge)."""
        try:
            async with self._session() as session:
                await session.execute(
                    text(
                        "UPDATE agent_companies SET ats = :ats, "
                        "updated_at = now() WHERE id = :id",
                    ),
                    {"ats": fp, "id": company_id},
                )
                await session.commit()
        except Exception:
            # A-14: mutations must be best-effort so one broken row does
            # not abort the tick; the dispatch layer already swallows.
            return

    async def get_company(self, company_id: UUID) -> CompanyDTO | None:
        """Load one company by UUID. Returns ``None`` when absent."""
        try:
            async with self._session() as session:
                row = await session.execute(
                    text("SELECT * FROM agent_companies WHERE uuid = :u"),
                    {"u": str(company_id)},
                )
                rec = row.mappings().first()
                if rec is None:
                    return None
                from core.agents.schemas import CompanyDTO as _Dto

                return _Dto.model_validate(dict(rec))
        except Exception:
            return None

    async def tracked_companies(self) -> list[CompanyDTO]:
        """Return all non-dormant companies."""
        try:
            async with self._session() as session:
                rows = await session.execute(
                    text(
                        "SELECT * FROM agent_companies "
                        "WHERE status = 'tracked' ORDER BY id DESC",
                    ),
                )
                from core.agents.schemas import CompanyDTO as _Dto

                return [_Dto.model_validate(dict(r)) for r in rows.mappings()]
        except Exception:
            return []

    async def upsert_company(self, dto: CompanyDTO) -> CompanyDTO:
        """Upsert a company row — delegates to A-15 ingest wire."""
        # Full upsert lives in :mod:`core.agents.signal_resolution`; the
        # scaffold surface returns the DTO unchanged so callers that
        # pre-populated the row (via resolver) still get a value.
        return dto

    async def get_posting(self, posting_id: UUID) -> JobPostingDTO | None:
        """Load one posting by UUID; ``None`` when absent."""
        try:
            async with self._session() as session:
                row = await session.execute(
                    text("SELECT * FROM agent_job_postings WHERE uuid = :u"),
                    {"u": str(posting_id)},
                )
                rec = row.mappings().first()
                if rec is None:
                    return None
                from core.agents.schemas import JobPostingDTO as _Dto

                return _Dto.model_validate(dict(rec))
        except Exception:
            return None

    async def upsert_posting(self, dto: JobPostingDTO) -> JobPostingDTO:
        """Upsert a posting — delegates to A-15 ingest wire."""
        return dto

    async def append_signal(self, dto: SignalDTO) -> SignalDTO:
        """Append a signal row — A-15 wires the DB insert."""
        return dto

    # ------------------------------------------------------------------ #
    # Memory surface (agentic_systems.md §5 CoALA).
    # ------------------------------------------------------------------ #

    async def recent_audit_events(
        self,
        *,
        limit: int = 25,
        event_prefix: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return the most-recent ``agent_audit_entries`` rows.

        Episodic-memory retrieval. Bounded at ``_MEM_MAX_LIMIT`` so a
        runaway limit can never flood the tick. ``event_prefix`` filters
        by ``LIKE 'prefix%'`` at the DB level when provided.

        Failures swallow to ``[]`` so a missing table or a transient
        connection fault never aborts a tick.
        """
        capped = max(1, min(int(limit), _MEM_MAX_LIMIT))
        params: dict[str, Any] = {"limit": capped}
        # ``where`` is one of exactly two fixed literals below — no user
        # input reaches the SQL string itself. The caller-supplied
        # ``event_prefix`` value flows through the ``:prefix`` bind.
        where = ""
        if event_prefix:
            where = "WHERE event LIKE :prefix "
            params["prefix"] = f"{event_prefix}%"
        stmt = (
            "SELECT id, ts, event, ref_ids "  # noqa: S608 — fixed literals
            "FROM agent_audit_entries "
            f"{where}"
            "ORDER BY id DESC LIMIT :limit"
        )
        try:
            async with self._session() as session:
                rows = await session.execute(text(stmt), params)
                return [dict(r) for r in rows.mappings().all()]
        except Exception:
            log.debug("state.recent_audit_events failed", exc_info=True)
            return []

    async def audit_events_by_kind(
        self,
        *,
        event: str,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """Return the most-recent events with exact ``event`` match.

        Thin wrapper around :meth:`recent_audit_events` that swaps the
        ``LIKE`` for an equality check — cheaper index probe on the
        ``agent_audit_entries.event`` column.
        """
        capped = max(1, min(int(limit), _MEM_MAX_LIMIT))
        try:
            async with self._session() as session:
                rows = await session.execute(
                    text(
                        "SELECT id, ts, event, ref_ids "
                        "FROM agent_audit_entries WHERE event = :e "
                        "ORDER BY id DESC LIMIT :limit",
                    ),
                    {"e": event, "limit": capped},
                )
                return [dict(r) for r in rows.mappings().all()]
        except Exception:
            log.debug("state.audit_events_by_kind failed", exc_info=True)
            return []

    async def recent_probe_outputs(
        self,
        *,
        kind: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Return the most-recent ``agent_probes`` rows for ``kind``.

        Semantic-memory retrieval. Surfaces the cached LLM outputs +
        reasoning traces so the coordinator can reuse a recent verdict
        without re-hashing the inputs. Bounded at ``_MEM_MAX_LIMIT``.
        """
        capped = max(1, min(int(limit), _MEM_MAX_LIMIT))
        try:
            async with self._session() as session:
                rows = await session.execute(
                    text(
                        "SELECT id, ts, kind, input_hash, output, "
                        "token_cost, duration_ms, model_used "
                        "FROM agent_probes WHERE kind = :k "
                        "ORDER BY ts DESC LIMIT :limit",
                    ),
                    {"k": kind, "limit": capped},
                )
                return [dict(r) for r in rows.mappings().all()]
        except Exception:
            log.debug("state.recent_probe_outputs failed", exc_info=True)
            return []

    async def latest_boot_plan_row(self) -> dict[str, Any] | None:
        """Return the most-recent cached boot-decomposition output (rules).

        Procedural-memory retrieval — the BootPlan is treated as the
        rule-book (seed queries, expansion rules, negative filters).
        Returns the raw JSONB output of the freshest row. ``None`` when
        no boot has run yet; callers fall back to the deterministic
        default set in :class:`BootDecompositionProbe`.
        """
        try:
            async with self._session() as session:
                row = await session.execute(
                    text(
                        "SELECT output FROM agent_probes "
                        "WHERE kind = 'boot_decomposition' "
                        "ORDER BY ts DESC LIMIT 1",
                    ),
                )
                rec = row.mappings().first()
                if rec is None:
                    return None
                return dict(rec.get("output") or {})
        except Exception:
            log.debug("state.latest_boot_plan_row failed", exc_info=True)
            return None

    def working_get(self, key: str, default: Any = None) -> Any:
        """Read from the in-process working-memory scratch bag.

        CoALA §5 working memory — cleared on process restart. Never
        persisted; the DB-backed layers own anything worth keeping.
        """
        return self._working.get(key, default)

    def working_set(self, key: str, value: Any) -> None:
        """Write to the in-process working-memory scratch bag."""
        self._working[key] = value

    def working_clear(self) -> None:
        """Drop every key from working memory (e.g., on session change)."""
        self._working.clear()


__all__ = ("GraphState",)
