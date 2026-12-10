"""Append-only HMAC-chained writer for ``agent_audit_entries`` (A-04).

Consumes the pure helpers landed in A-01 (:mod:`core.agents.audit`):
``canonical_form``, ``compute_entry_hash``, ``verify_chain_entries``
and ``hmac_secret_from_env``. This module adds the DB-backed writer and
chain-verifier surface that A-14's coordinator will inject into every
tick boundary, HTTP fetch, LLM probe, graph mutation, and expansion-rule
application.

Concurrent writer serialization
-------------------------------
Two concurrent ``write()`` calls on distinct sessions must not read the
same ``prev_hash``. This module uses a Postgres **transaction-level
advisory lock** (``pg_advisory_xact_lock``) rather than ``SELECT ... FOR
UPDATE`` because the genesis row does not exist yet when the first
writer lands: ``FOR UPDATE`` has nothing to lock on an empty table. The
advisory lock serialises regardless of row presence and auto-releases
on ``COMMIT`` / ``ROLLBACK``.

``_ADVISORY_LOCK_KEY`` is a fixed 64-bit constant — one global lane per
DB, which is exactly the granularity we want for a singleton chain.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
import time
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from core.agents.audit import (
    canonical_form,
    compute_entry_hash,
    hmac_secret_from_env,
    verify_chain_entries,
)
from core.agents.models import AgentAuditEntry
from core.db.engine import lock_scope

slog = structlog.get_logger(__name__)

# 64-bit constant used as the advisory-lock key. Picked once, never
# changed — any value works as long as every writer shares it.
_ADVISORY_LOCK_KEY = 0x6869_7265_6578_0401  # "hireex" + ticket tag.


@dataclass(frozen=True)
class VerificationResult:
    """Outcome of an end-to-end chain walk."""

    ok: bool
    broken_at: int | None  # id of the first offending row, or None.


def _hash_payload(payload: dict[str, Any] | None) -> str | None:
    """Return the SHA-256 hex of the canonical form of ``payload``.

    ``None`` input returns ``None`` so the writer can distinguish an
    empty dict ``{}`` from the absence of an outputs side.
    """
    if payload is None:
        return None
    return sha256(canonical_form(payload)).hexdigest()


class AuditLog:
    """HMAC-chained append-only writer for ``agent_audit_entries``.

    Each :meth:`write` call inserts one row whose ``entry_hash`` is an
    HMAC-SHA256 over ``(prev_hash, event, inputs_hash, outputs_hash,
    ref_ids)``. The previous row's ``entry_hash`` is read under a
    transaction-level advisory lock so two concurrent writers cannot
    both observe the same tail and produce a forked chain.

    The caller owns the ``AsyncSession``'s transaction — this class
    never commits. A crash between the structlog mirror and the DB
    insert is observable (log line without a row) and preferred to the
    inverse.
    """

    def __init__(
        self,
        session: AsyncSession | None,
        *,
        secret: bytes | None = None,
        session_factory: Any | None = None,
    ) -> None:
        """Bind this writer to ``session`` using ``secret`` or env default.

        ``session`` may be ``None`` to construct a *deferred* writer — the
        caller must then either bind a live session per-call via
        :meth:`bind_session` or pass a ``session_factory`` here. When
        both are absent at :meth:`write` time, a hard error is raised.

        When ``session_factory`` is provided, every :meth:`write` /
        :meth:`verify_chain` call opens its own short-lived session,
        runs the statement, commits, and closes — the writer stays
        stateless between calls. This is the production path: the
        Coordinator constructs the log without a session and writes
        through ``session_factory`` so no DB connection is ever held
        across a long-running tick or LLM await.

        The ``bind_session`` path is preserved for unit tests and for
        callers (like boot) that want every writer inside one in-flight
        transaction to share the same session.
        """
        self._session = session
        self._secret = secret if secret is not None else hmac_secret_from_env()
        self._session_factory = session_factory

    async def _write_row(
        self,
        s: AsyncSession,
        *,
        event: str,
        inputs_hash: str,
        outputs_hash: str | None,
        ref_ids_: dict[str, Any],
        notes: str | None,
        session_id: UUID | None,
    ) -> AgentAuditEntry:
        """Run the SELECT-prev + INSERT against ``s``.

        Factored out so :meth:`write` can dispatch to either the bound
        session or one it opens itself via ``session_factory``. The
        caller owns committing the session.

        MT-580: ``pg_advisory_xact_lock`` is bound to the current
        transaction. Under engine AUTOCOMMIT (pgbouncer pooler) the
        lock releases after the SELECT statement, before the INSERT,
        letting two concurrent writers read the same ``prev_hash``
        and produce a forked chain. ``lock_scope`` brackets the lock
        + read + insert in one explicit txn so the lock survives.
        """
        async with lock_scope(s):
            await s.execute(
                text("SELECT pg_advisory_xact_lock(:k)"),
                {"k": _ADVISORY_LOCK_KEY},
            )
            prev_hash = await s.scalar(
                text(
                    "SELECT entry_hash FROM agent_audit_entries "
                    "ORDER BY id DESC LIMIT 1",
                ),
            )
            entry_hash = compute_entry_hash(
                prev_hash=prev_hash,
                event=event,
                inputs_hash=inputs_hash,
                outputs_hash=outputs_hash,
                canonical_inputs=ref_ids_,
                secret=self._secret,
            )
            row = AgentAuditEntry(
                uuid=uuid4(),
                ts=datetime.now(UTC),
                event=event,
                inputs_hash=inputs_hash,
                outputs_hash=outputs_hash,
                prev_hash=prev_hash,
                entry_hash=entry_hash,
                ref_ids=ref_ids_,
                notes=notes,
                session_id=session_id,
            )
            s.add(row)
            await s.flush()
            return row

    def bind_session(self, session: AsyncSession) -> None:
        """Bind a live session for the next :meth:`write` / :meth:`verify`.

        Allows the Coordinator to reuse a single :class:`AuditLog`
        instance across ticks while opening a fresh session per write
        via ``session_factory``. The caller owns the session's
        transaction — binding does not commit.
        """
        self._session = session

    async def write(
        self,
        *,
        event: str,
        inputs: dict[str, Any] | None = None,
        outputs: dict[str, Any] | None = None,
        ref_ids: dict[str, Any] | None = None,
        notes: str | None = None,
        session_id: UUID | None = None,
    ) -> AgentAuditEntry:
        """Append a new entry to the chain and return the persisted row.

        The method:

        1. Takes ``pg_advisory_xact_lock(_ADVISORY_LOCK_KEY)`` to
           serialise concurrent writers on the same DB.
        2. Reads the latest ``entry_hash`` (or ``None`` on an empty
           table).
        3. Computes ``inputs_hash`` / ``outputs_hash`` via SHA-256 over
           the canonical JSON; ``None`` outputs stay ``None``.
        4. Computes ``entry_hash`` via A-01's
           :func:`compute_entry_hash`.
        5. Inserts a row via the A-01 ``AgentAuditEntry`` SQLModel.
        6. Mirrors an INFO structlog event with shortened hashes.

        Args:
            event: Short event label (e.g. ``"tick.start"``).
            inputs: Optional inputs-side payload; canonicalized + hashed.
            outputs: Optional outputs-side payload; canonicalized + hashed.
            ref_ids: Graph references (JSONB column on the row).
            notes: Freeform note column.
            session_id: Optional session UUID.

        Returns:
            The persisted :class:`AgentAuditEntry` row with its ``id``
            populated by the DB.
        """
        started = time.perf_counter()
        ref_ids_ = dict(ref_ids) if ref_ids is not None else {}

        inputs_hash = _hash_payload(inputs) or sha256(b"{}").hexdigest()
        outputs_hash = _hash_payload(outputs)

        try:
            if self._session is not None:
                row = await self._write_row(
                    self._session,
                    event=event,
                    inputs_hash=inputs_hash,
                    outputs_hash=outputs_hash,
                    ref_ids_=ref_ids_,
                    notes=notes,
                    session_id=session_id,
                )
            elif self._session_factory is not None:
                # Stateless write: open a fresh session, commit, close.
                # Keeps the writer usable when the caller can't pin a
                # session across the call (boot probe's fallback-audit
                # path, long-running tick boundaries).
                async with self._session_factory() as s:
                    row = await self._write_row(
                        s,
                        event=event,
                        inputs_hash=inputs_hash,
                        outputs_hash=outputs_hash,
                        ref_ids_=ref_ids_,
                        notes=notes,
                        session_id=session_id,
                    )
                    await s.commit()
            else:
                raise RuntimeError(  # noqa: TRY301 — inline is clearer
                    "AuditLog.write called without a bound session and "
                    "no session_factory configured",
                )
        except Exception as exc:
            duration_ms = (time.perf_counter() - started) * 1000.0
            slog.error(
                "agent.audit.write.error",
                audit_event=event,
                duration_ms=round(duration_ms, 3),
                outcome=type(exc).__name__,
                exception=repr(exc),
            )
            raise

        duration_ms = (time.perf_counter() - started) * 1000.0
        slog.info(
            "agent.audit.write",
            audit_event=event,
            ts=row.ts.isoformat(),
            ref_ids=ref_ids_,
            inputs_hash=inputs_hash[:12],
            outputs_hash=outputs_hash[:12] if outputs_hash else None,
            duration_ms=round(duration_ms, 3),
            outcome="ok",
        )
        return row

    async def verify_chain(
        self,
        from_id: int = 0,
        to_id: int | None = None,
    ) -> VerificationResult:
        """Walk rows in ``[from_id, to_id]`` and verify HMAC + prev-hash.

        Returns ``(True, None)`` on success, else ``(False, row_id)``
        where ``row_id`` is the first offending row. An empty window is
        treated as valid.
        """
        if to_id is not None:
            stmt = text(
                "SELECT id, event, inputs_hash, outputs_hash, prev_hash, "
                "entry_hash, ref_ids FROM agent_audit_entries "
                "WHERE id >= :f AND id <= :t ORDER BY id ASC",
            )
            params = {"f": from_id, "t": to_id}
        else:
            stmt = text(
                "SELECT id, event, inputs_hash, outputs_hash, prev_hash, "
                "entry_hash, ref_ids FROM agent_audit_entries "
                "WHERE id >= :f ORDER BY id ASC",
            )
            params = {"f": from_id}
        result = await self._session.execute(stmt, params)
        rows = result.mappings().all()
        if not rows:
            return VerificationResult(ok=True, broken_at=None)

        entries = [dict(row) for row in rows]
        ok, bad_idx = verify_chain_entries(entries, self._secret)
        if ok:
            return VerificationResult(ok=True, broken_at=None)
        broken_row = entries[bad_idx] if bad_idx is not None else None
        broken_at = int(broken_row["id"]) if broken_row is not None else None
        return VerificationResult(ok=False, broken_at=broken_at)

    async def replay(self, from_id: int = 0) -> list[AgentAuditEntry]:
        """Return rows with ``id >= from_id`` in ascending ``id`` order."""
        stmt = text(
            "SELECT id, uuid, ts, event, inputs_hash, outputs_hash, "
            "prev_hash, entry_hash, ref_ids, notes, session_id "
            "FROM agent_audit_entries WHERE id >= :f ORDER BY id ASC",
        )
        result = await self._session.execute(stmt, {"f": from_id})
        rows = result.mappings().all()
        return [AgentAuditEntry(**dict(row)) for row in rows]


__all__ = ("AuditLog", "VerificationResult")
