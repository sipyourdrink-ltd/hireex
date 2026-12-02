"""FastAPI routes for the autonomous-discovery agent (A-16, MT-11).

Thin router over the RQ-backed lifecycle in :mod:`core.runners`. Exposes:

* ``POST /agent/start`` / ``POST /agent/stop`` — RQ-backed lifecycle.
  ``start`` enqueues the curated ``agent.run_user_tick`` job (idempotent:
  refuses to enqueue a second non-terminal run for the same user).
  ``stop`` flips ``agent_runs.cancel_signaled`` and publishes on the
  Redis pub/sub channel ``agent:cancel:{user_id}``.
* ``GET /agent/runs`` / ``GET /agent/runs/{id}/logs/stream`` — list +
  tail per-user runs, SSE off ``agent_audit_entries``.
* ``GET /agent/status`` — derives the current state from the latest
  ``agent_runs`` row for the caller.
* ``GET /agent/{companies,signals,queries,probes}`` and
  ``GET /agent/companies/{id}[/jobs]`` — paginated/filtered reads
  (unchanged from MT-10).
* ``GET /agent/logs/stream`` — SSE tail of ``agent_audit_entries``
  (unchanged from MT-10; per-run variant lives at ``/agent/runs/{id}/logs/stream``).
* ``GET /agent/metrics`` — Prometheus text exposition.

Pre-MT-11 this module owned an in-process ``app.state.agent_coordinator``
slot. That slot is gone — coordinators live inside the RQ worker, one
per job, scoped to that job's lifetime. The legacy ``/agent/pause`` and
``/agent/resume`` are returned with HTTP 410 since RQ workers do not
expose pause primitives.

Per ``dev/coding_rules.md``: ``Annotated[X, Depends(...)]``, error shape
``{"detail": "..."}``, no auth (localhost-only), routes stay thin.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import AsyncIterator
from datetime import UTC, datetime
import json
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import DBDep
from api.deps.auth import (
    forbid_llm_during_impersonation,
    get_current_user,
    require_admin,
    require_engine_room_writes,
)
from api.deps.plans import consume_cap, require_plan
from api.schemas import (
    AgentFacetsResponse,
    AgentStatus,
    AgentTickReport,
    CompanyDetailResponse,
    CompanyListResponse,
    JobPostingListResponse,
    ProbeListResponse,
    QueryListResponse,
    SignalListResponse,
)
from core.db.engine import get_session
from core.db.models import User
from core.runners.dispatch import DispatchError, dispatch, signal_cancel

# --------------------------------------------------------------------------- #
# Cursor + filter helpers for /agent/{queries,probes}.
# --------------------------------------------------------------------------- #

# Upper bound on the ``q`` substring filter. Long ILIKE patterns don't
# help (operators never paste a 10 KB blob), and an unbounded text field
# would invite ReDoS-like CPU spikes on the Postgres scan. 128 chars
# fits role titles, company names, full URLs.
_Q_MAX_LENGTH: int = 128

# Cap on distinct-value facet buckets returned by the /facets endpoints.
# All domains today (7 channels, 3 intents, 4 probe kinds, handful of
# model IDs / verdicts) fit well under this; the cap is a guard rail
# against an accidental SELECT DISTINCT over a free-text column.
_FACET_CAP: int = 100


def _encode_cursor(ts: datetime | None, row_id: int | None) -> str | None:
    """Serialise a ``(timestamp, id)`` pair as an opaque URL-safe token.

    The cursor pins both a monotonic timestamp and the row id so pages
    stay stable under insert load: ties on ``fired_ts`` / ``ts`` are
    broken deterministically by ``id DESC``. Encoded as compact JSON in
    base64 (URL-safe, no padding) so FastAPI happily accepts it in the
    query string.

    Returns ``None`` when the page has no remaining rows.
    """
    if ts is None and row_id is None:
        return None
    payload = json.dumps(
        {"ts": ts.isoformat() if ts else None, "id": row_id},
        separators=(",", ":"),
    ).encode("ascii")
    return base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")


def _decode_cursor(cursor: str | None) -> tuple[datetime | None, int | None]:
    """Inverse of :func:`_encode_cursor`. Rejects malformed input with 400.

    Raises :class:`HTTPException` (status 400) on any decode error —
    corrupted cursors must not silently fall through to "page 1" since
    that would hide the error from the operator and infinite-loop the
    UI's "Load older" button.
    """
    if cursor is None or cursor == "":
        return None, None
    try:
        # Re-pad the base64 payload; ``urlsafe_b64encode`` strips ``=``.
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        obj = json.loads(raw.decode("ascii"))
        ts_raw = obj.get("ts")
        row_id = obj.get("id")
        ts = datetime.fromisoformat(ts_raw) if ts_raw else None
        return ts, (int(row_id) if row_id is not None else None)
    except (
        ValueError,
        TypeError,
        binascii.Error,
        json.JSONDecodeError,
    ) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="invalid cursor",
        ) from exc


def _validate_q(q: str | None) -> str | None:
    """Return the trimmed ``q`` param or raise 400 when it breaks bounds.

    Length-capped at :data:`_Q_MAX_LENGTH` and stripped; empty strings
    normalise to ``None`` (same as an absent param). The caller binds the
    value as a SQLAlchemy parameter — never concatenates it into SQL.
    """
    if q is None:
        return None
    trimmed = q.strip()
    if trimmed == "":
        return None
    if len(trimmed) > _Q_MAX_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"q exceeds max length {_Q_MAX_LENGTH}",
        )
    return trimmed


def _ilike_escape(term: str) -> str:
    """Escape ILIKE metacharacters so user input matches literally.

    Postgres ILIKE treats ``%`` / ``_`` / ``\\`` as wildcards; without
    escaping, a paste like ``100%_match`` would match "any sequence any
    char match", surfacing the wrong rows. The wrapping ``%...%`` that
    makes the filter a substring search is added by the caller.
    """
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


router = APIRouter(prefix="/agent", tags=["agent"])

# SSE poll cadence + heartbeat interval. 1 s pairs well with the
# coordinator's tick rate (~seconds) without hammering Postgres; the 15 s
# heartbeat matches the procs SSE (``api/routes/procs.py``) so reverse
# proxies see traffic on both streams with the same keep-alive budget.
_SSE_POLL_SECONDS: float = 1.0
_SSE_HEARTBEAT_SECONDS: float = 15.0

# Cap on ``GET /agent/runs`` page size. Operators rarely care past the
# last 20; the upper bound caps a hostile ``?limit=10000`` from burning
# the index scan.
_RUNS_PAGE_DEFAULT: int = 20
_RUNS_PAGE_MAX: int = 100


# --------------------------------------------------------------------------- #
# RQ-backed lifecycle (MT-11).
# --------------------------------------------------------------------------- #


CurrentUserDep = Annotated[User, Depends(get_current_user)]
# MT-604: ``/agent/{companies,signals,queries,probes}`` and the related
# facet endpoints expose corpus rows that have NO ``user_id`` column —
# the agent storage layer is single-tenant by design. Until a
# user_id column lands on each table, gate the reads behind the
# admin role so a free-tier sign-in cannot scrape a competitor's
# companies, queries, signals or probe verdicts.
AdminUserDep = Annotated[User, Depends(require_admin)]


@router.post(
    "/start",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[
        # MT-334: lifecycle mutation on the discovery agent is engine-room
        # writes territory. Nerd Pack subscribers see /agent/controls but
        # cannot start runs (they pay to look, not to spawn background
        # work against the shared budget). ``require_engine_room_writes``
        # short-circuits on `is_admin` so the existing plan + cap gates
        # still police real admins.
        # The queued tick runs model calls on the user's own key: refused
        # while an admin impersonates the user.
        Depends(forbid_llm_during_impersonation),
        Depends(require_engine_room_writes),
        Depends(require_plan("pro")),
        Depends(consume_cap("agent.start")),
    ],
)
async def agent_start(user: CurrentUserDep) -> dict[str, str]:
    """Enqueue the per-user agent tick on the RQ worker.

    Idempotent: when the caller already has a non-terminal run
    (``queued`` or ``running``), the endpoint returns the existing
    ``run_id`` instead of stacking a duplicate. The plan + cap gates
    still fire on every call so the daily counter reflects intent
    (matches the legacy ``/agent/start`` semantics — a click that lands
    on an existing run still counts toward the user's daily quota).
    """
    try:
        run_id = await asyncio.to_thread(
            dispatch,
            "agent.run_user_tick",
            user.id,
            None,
        )
    except DispatchError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="agent enqueue failed",
        ) from exc
    return {
        "run_id": run_id,
        "mode": "daemon",
        "started_at": datetime.now(tz=UTC).isoformat(),
    }


@router.post(
    "/stop",
    dependencies=[
        # MT-334: same engine-room gate as /agent/start. Stop is a write
        # against the shared run table — only admins should issue it.
        Depends(require_engine_room_writes),
        Depends(require_plan("pro")),
    ],
)
async def agent_stop(
    user: CurrentUserDep,
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, str]:
    """Cancel the caller's active agent run.

    Flips ``agent_runs.cancel_signaled`` and publishes on
    ``agent:cancel:{user_id}`` so the worker drops out of the tick loop
    inside one cancel-poll cadence (~300 ms in the steady state). 404
    when the user has no non-terminal run.
    """
    row = await session.execute(
        text(
            "SELECT id FROM agent_runs "
            "WHERE user_id = :uid AND registry_name = 'agent.run_user_tick' "
            "AND status IN ('queued', 'running') "
            "ORDER BY created_at DESC LIMIT 1",
        ),
        {"uid": str(user.id)},
    )
    rec = row.first()
    if rec is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="no running agent",
        )
    run_id = str(rec[0])
    await asyncio.to_thread(signal_cancel, user.id, run_id)
    return {
        "run_id": run_id,
        "stopped_at": datetime.now(tz=UTC).isoformat(),
    }


@router.post("/pause")
async def agent_pause() -> None:
    """Pause is no longer supported (RQ workers have no pause primitive)."""
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="pause not supported in MT-11; use /agent/stop + /agent/start",
    )


@router.post("/resume")
async def agent_resume() -> None:
    """Resume is no longer supported (RQ workers have no pause primitive)."""
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail="resume not supported in MT-11; use /agent/start to enqueue",
    )


# --------------------------------------------------------------------------- #
# Runs list + per-run SSE log stream (MT-11).
# --------------------------------------------------------------------------- #


@router.get("/runs")
async def list_runs(
    user: CurrentUserDep,
    session: Annotated[AsyncSession, DBDep],
    limit: Annotated[
        int, Query(ge=1, le=_RUNS_PAGE_MAX),
    ] = _RUNS_PAGE_DEFAULT,
) -> dict[str, Any]:
    """Return the caller's most recent ``agent_runs`` rows.

    Sorted by ``created_at DESC``, capped at ``limit`` (default 20).
    The shape is intentionally flat — the SSE per-run log endpoint at
    ``/agent/runs/{id}/logs/stream`` carries the audit-row tail.
    """
    rows = await session.execute(
        text(
            "SELECT id, registry_name, status, exit_code, "
            "       cancel_signaled, started_at, finished_at, "
            "       created_at, pid "
            "FROM agent_runs "
            "WHERE user_id = :uid "
            "ORDER BY created_at DESC LIMIT :limit",
        ),
        {"uid": str(user.id), "limit": limit},
    )
    items = [
        {
            "id": str(r["id"]),
            "registry_name": r["registry_name"],
            "status": r["status"],
            "exit_code": r["exit_code"],
            "cancel_signaled": bool(r["cancel_signaled"]),
            "started_at": r["started_at"].isoformat() if r["started_at"] else None,
            "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None,
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "pid": r["pid"],
        }
        for r in rows.mappings()
    ]
    return {"items": items, "total": len(items)}


# --------------------------------------------------------------------------- #
# Status (derived from latest ``agent_runs`` row).
# --------------------------------------------------------------------------- #


async def _latest_run_for_user(
    session: AsyncSession,
    user_id: str,
) -> dict[str, Any] | None:
    """Return the user's most recent ``agent_runs`` row, or ``None``."""
    row = await session.execute(
        text(
            "SELECT id, status, started_at, created_at "
            "FROM agent_runs "
            "WHERE user_id = :uid AND registry_name = 'agent.run_user_tick' "
            "ORDER BY created_at DESC LIMIT 1",
        ),
        {"uid": user_id},
    )
    rec = row.mappings().first()
    return dict(rec) if rec is not None else None


async def _last_tick_from_audit(
    session: AsyncSession,
) -> tuple[datetime | None, AgentTickReport | None]:
    """Return ``(ts, report)`` for the most recent ``tick_end`` row."""
    row = await session.execute(
        text(
            "SELECT ts, ref_ids FROM agent_audit_entries "
            "WHERE event = 'tick_end' ORDER BY id DESC LIMIT 1",
        ),
    )
    rec = row.mappings().first()
    if rec is None:
        return None, None
    ref_ids = rec.get("ref_ids") or {}
    ts = rec["ts"]
    tick_id = str(ref_ids.get("tick_id") or "")
    stopped_reason = str(ref_ids.get("stopped_reason") or "normal")
    tasks_completed = int(ref_ids.get("tasks_completed") or 0)
    return ts, AgentTickReport(
        tick_id=tick_id,
        started_at=ts,
        ended_at=ts,
        tasks_completed=tasks_completed,
        stopped_reason=stopped_reason,
    )


async def _count_companies_by_status(
    session: AsyncSession,
    status_: str,
) -> int:
    """Return ``COUNT(*)`` of ``agent_companies`` rows matching ``status``."""
    row = await session.execute(
        text("SELECT COUNT(*) FROM agent_companies WHERE status = :s"),
        {"s": status_},
    )
    return int(row.scalar() or 0)


async def _last_activity_for_user(
    session: AsyncSession,
    user_id: str,
) -> datetime | None:
    """Return the wall-clock of the most recent ``agent_runs`` row.

    MT-954: powers the user-facing visualizer's honesty gate. Walks
    ANY registry (``agent.run_user_tick``, ``score.fanout_for_user``,
    future entries) and ANY status — the user just needs to know
    whether the team has done something for them lately. Falls back
    to ``COALESCE(finished_at, started_at, created_at)`` so a newly
    queued run that's still pending reads as fresh activity rather
    than absence.

    Args:
        session: Active async DB session.
        user_id: UUID string of the caller.

    Returns:
        Latest activity timestamp, or ``None`` when the user has
        never had an agent run.
    """
    row = await session.execute(
        text(
            "SELECT COALESCE(finished_at, started_at, created_at) AS ts "
            "FROM agent_runs WHERE user_id = :uid "
            "ORDER BY COALESCE(finished_at, started_at, created_at) DESC "
            "LIMIT 1",
        ),
        {"uid": user_id},
    )
    rec = row.mappings().first()
    return rec["ts"] if rec is not None else None


@router.get("/status", response_model=AgentStatus)
async def agent_status(
    user: CurrentUserDep,
    session: Annotated[AsyncSession, DBDep],
) -> AgentStatus:
    """Return the latest ``agent_runs`` row + derived graph + tick metrics."""
    run_id: str | None = None
    started_at: datetime | None = None
    running = False
    try:
        latest = await _latest_run_for_user(session, str(user.id))
    except Exception:
        latest = None
    if latest is not None:
        run_id = str(latest["id"])
        started_at = latest.get("started_at") or latest.get("created_at")
        running = latest["status"] in {"queued", "running"}

    try:
        last_ts, last_report = await _last_tick_from_audit(session)
        tracked = await _count_companies_by_status(session, "tracked")
        dormant = await _count_companies_by_status(session, "dormant")
    except Exception:
        # Fresh DB / missing tables: return a well-shaped zero-state
        # rather than 500. The operator uses /status as a liveness probe
        # on first boot before the migration has run.
        last_ts, last_report, tracked, dormant = None, None, 0, 0

    # MT-954: append the per-user `last_activity_at`. Defended in its
    # own try/except so a missing `agent_runs` table on a fresh-boot
    # liveness probe still returns 200 with `null`. The visualizer
    # reads this to drive the 24 h honesty gate.
    try:
        last_activity_at = await _last_activity_for_user(session, str(user.id))
    except Exception:
        last_activity_at = None

    return AgentStatus(
        running=running,
        paused=False,
        mode="daemon" if running else None,
        run_id=run_id,
        started_at=started_at,
        last_tick_ts=last_ts,
        last_tick_report=last_report,
        priority_queue_length=0,
        companies_tracked=tracked,
        companies_dormant=dormant,
        last_activity_at=last_activity_at,
    )


# --------------------------------------------------------------------------- #
# Read endpoints.
# --------------------------------------------------------------------------- #


def _dict_rows(rows: Any) -> list[dict[str, Any]]:
    """Return a list of dict rows from a SQLAlchemy ``mappings()`` result."""
    return [dict(r) for r in rows.mappings()]


@router.get("/companies", response_model=CompanyListResponse)
async def list_companies(
    session: Annotated[AsyncSession, DBDep],
    _admin: AdminUserDep,
    status_: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CompanyListResponse:
    """Paginated list of ``agent_companies`` rows, optionally filtered.

    MT-604: admin-only. ``agent_companies`` has no ``user_id`` column,
    so a per-user filter cannot be expressed yet. The corpus carries
    every tenant's tracked-company shortlist; gating the read keeps
    the data behind the same boundary as the rest of the engine room.
    """
    where = ""
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if status_:
        where = " WHERE status = :status"
        params["status"] = status_
    rows = await session.execute(
        text(
            f"SELECT * FROM agent_companies{where} "  # noqa: S608
            "ORDER BY id DESC LIMIT :limit OFFSET :offset",
        ),
        params,
    )
    items = _dict_rows(rows)
    count_row = await session.execute(
        text(f"SELECT COUNT(*) FROM agent_companies{where}"),  # noqa: S608
        {k: v for k, v in params.items() if k not in {"limit", "offset"}},
    )
    total = int(count_row.scalar() or 0)
    return CompanyListResponse(items=items, total=total)


@router.get("/companies/{company_id}", response_model=CompanyDetailResponse)
async def get_company(
    company_id: int,
    session: Annotated[AsyncSession, DBDep],
    _admin: AdminUserDep,
) -> CompanyDetailResponse:
    """Return one company plus up to 20 of its most recent postings.

    MT-604: admin-only — see :func:`list_companies` for the rationale.
    """
    row = await session.execute(
        text("SELECT * FROM agent_companies WHERE id = :id"),
        {"id": company_id},
    )
    rec = row.mappings().first()
    if rec is None:
        raise HTTPException(status_code=404, detail="company not found")
    postings = await session.execute(
        text(
            "SELECT * FROM agent_job_postings WHERE company_id = :id "
            "ORDER BY first_seen_ts DESC LIMIT 20",
        ),
        {"id": company_id},
    )
    return CompanyDetailResponse(
        company=dict(rec),
        recent_postings=_dict_rows(postings),
    )


@router.get(
    "/companies/{company_id}/jobs",
    response_model=JobPostingListResponse,
)
async def list_company_jobs(
    company_id: int,
    session: Annotated[AsyncSession, DBDep],
    _admin: AdminUserDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JobPostingListResponse:
    """Paginated ``agent_job_postings`` rows for a single company.

    MT-604: admin-only — see :func:`list_companies` for the rationale.
    """
    rows = await session.execute(
        text(
            "SELECT * FROM agent_job_postings WHERE company_id = :id "
            "ORDER BY first_seen_ts DESC LIMIT :limit OFFSET :offset",
        ),
        {"id": company_id, "limit": limit, "offset": offset},
    )
    items = _dict_rows(rows)
    count_row = await session.execute(
        text(
            "SELECT COUNT(*) FROM agent_job_postings WHERE company_id = :id",
        ),
        {"id": company_id},
    )
    total = int(count_row.scalar() or 0)
    return JobPostingListResponse(items=items, total=total)


@router.get("/signals", response_model=SignalListResponse)
async def list_signals(
    session: Annotated[AsyncSession, DBDep],
    _admin: AdminUserDep,
    channel: Annotated[str | None, Query()] = None,
    since: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SignalListResponse:
    """Paginated ``agent_signals`` rows, optionally filtered by channel/since.

    MT-604: admin-only. Signal payloads carry per-tenant outreach
    intent and source-channel attribution; the table has no
    ``user_id`` column today.
    """
    clauses: list[str] = []
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if channel:
        clauses.append("source_channel = :channel")
        params["channel"] = channel
    if since is not None:
        clauses.append("observed_ts >= :since")
        params["since"] = since
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = await session.execute(
        text(
            f"SELECT * FROM agent_signals{where} "  # noqa: S608
            "ORDER BY id DESC LIMIT :limit OFFSET :offset",
        ),
        params,
    )
    items = _dict_rows(rows)
    count_row = await session.execute(
        text(f"SELECT COUNT(*) FROM agent_signals{where}"),  # noqa: S608
        {k: v for k, v in params.items() if k not in {"limit", "offset"}},
    )
    total = int(count_row.scalar() or 0)
    return SignalListResponse(items=items, total=total)


@router.get("/queries", response_model=QueryListResponse)
async def list_queries(
    session: Annotated[AsyncSession, DBDep],
    _admin: AdminUserDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    cursor: Annotated[str | None, Query()] = None,
    channel: Annotated[str | None, Query()] = None,
    intent: Annotated[str | None, Query()] = None,
    q: Annotated[
        str | None,
        Query(description="Substring match on text (ILIKE, capped 128 chars)"),
    ] = None,
    since: Annotated[datetime | None, Query()] = None,
    until: Annotated[datetime | None, Query()] = None,
) -> QueryListResponse:
    """Paginated ``agent_queries`` rows, newest first with filters + cursor.

    MT-604: admin-only. ``agent_queries.text`` is a direct intent leak
    — competitor's boolean searches verbatim — and the table has no
    ``user_id`` column.

    Sort order: ``fired_ts DESC, id DESC`` (ticket T-503). The
    ``(fired_ts, id)`` cursor keeps pages stable under insert load —
    ties on ``fired_ts`` are broken deterministically by ``id``, so
    inserting a row between two existing ones never shifts a user's
    "Load older" page window.

    Existing ``limit`` + ``offset`` keep working: when ``cursor`` is
    ``None`` the endpoint degrades to an OFFSET-paged list, preserving
    backwards compatibility with the v1 hook contract.
    """
    clauses: list[str] = []
    params: dict[str, Any] = {"limit": limit}
    if channel:
        clauses.append("channel = :channel")
        params["channel"] = channel
    if intent:
        clauses.append("intent = :intent")
        params["intent"] = intent
    q_clean = _validate_q(q)
    if q_clean is not None:
        # Bind via SQLAlchemy param (never concatenate). The escape step
        # neutralises ILIKE wildcards; the wrapping ``%...%`` makes the
        # match a substring scan.
        clauses.append("text ILIKE :q_pattern ESCAPE '\\'")
        params["q_pattern"] = f"%{_ilike_escape(q_clean)}%"
    if since is not None:
        clauses.append("fired_ts >= :since")
        params["since"] = since
    if until is not None:
        clauses.append("fired_ts <= :until")
        params["until"] = until

    cursor_ts, cursor_id = _decode_cursor(cursor)
    if cursor_ts is not None and cursor_id is not None:
        # ``(fired_ts, id) < (cursor_ts, cursor_id)`` under DESC ordering.
        # NULL ``fired_ts`` rows sort last under ``ORDER BY fired_ts DESC
        # NULLS LAST``; once the cursor's timestamp is non-null, every
        # NULL row trivially lies "after" the cursor — hence the explicit
        # ``IS NOT NULL`` guard so they aren't accidentally re-emitted.
        clauses.append(
            "(fired_ts IS NOT NULL AND "
            "(fired_ts < :cursor_ts "
            "OR (fired_ts = :cursor_ts AND id < :cursor_id)))",
        )
        params["cursor_ts"] = cursor_ts
        params["cursor_id"] = cursor_id

    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    order = "ORDER BY fired_ts DESC NULLS LAST, id DESC"

    # When no cursor is supplied, honour the legacy OFFSET pagination.
    offset_clause = ""
    if cursor_ts is None and offset > 0:
        offset_clause = " OFFSET :offset"
        params["offset"] = offset

    rows = await session.execute(
        text(
            f"SELECT * FROM agent_queries{where} "  # noqa: S608
            f"{order} LIMIT :limit{offset_clause}",
        ),
        params,
    )
    items = _dict_rows(rows)
    count_row = await session.execute(
        text(f"SELECT COUNT(*) FROM agent_queries{where}"),  # noqa: S608
        {k: v for k, v in params.items() if k not in {"limit", "offset"}},
    )
    total = int(count_row.scalar() or 0)

    next_cursor: str | None = None
    if len(items) == limit:
        last = items[-1]
        next_cursor = _encode_cursor(last.get("fired_ts"), last.get("id"))
    return QueryListResponse(
        items=items,
        total=total,
        next_cursor=next_cursor,
    )


@router.get("/probes", response_model=ProbeListResponse)
async def list_probes(
    session: Annotated[AsyncSession, DBDep],
    _admin: AdminUserDep,
    kind: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    cursor: Annotated[str | None, Query()] = None,
    since: Annotated[datetime | None, Query()] = None,
    until: Annotated[datetime | None, Query()] = None,
    model: Annotated[
        str | None, Query(description="Filter on model_used"),
    ] = None,
    verdict_kind: Annotated[
        str | None, Query(description="Filter on output->>'verdict'"),
    ] = None,
) -> ProbeListResponse:
    """Paginated ``agent_probes`` rows with filters + cursor pagination.

    MT-604: admin-only. The JSONB ``output`` column carries LLM
    reasoning over JD bodies attributed to named companies; the table
    has no ``user_id`` column today.

    Sort order: ``ts DESC, id DESC`` — the ``ts`` column plays the role
    of ``created_at`` per ticket T-503 (the schema uses ``ts`` as the
    probe's observation timestamp; no ``created_at`` column exists).

    ``verdict_kind`` filters on ``output->>'verdict'`` — probe outputs
    carry a ``verdict`` string on ``classify_signal`` / ``relevance_gate``
    rows. ``extract_custom_html`` has no verdict, so that filter returns
    zero rows for that kind by design.

    Backwards compat: existing ``kind`` + ``limit`` + ``offset`` params
    keep working verbatim when the new filters are absent.
    """
    clauses: list[str] = []
    params: dict[str, Any] = {"limit": limit}
    if kind:
        clauses.append("kind = :kind")
        params["kind"] = kind
    if model:
        clauses.append("model_used = :model")
        params["model"] = model
    if verdict_kind:
        # JSONB ``->>`` returns TEXT; bind the expected verdict as a
        # parameter (no string concat), so arbitrary user input can't
        # slip through as SQL.
        clauses.append("output->>'verdict' = :verdict_kind")
        params["verdict_kind"] = verdict_kind
    if since is not None:
        clauses.append("ts >= :since")
        params["since"] = since
    if until is not None:
        clauses.append("ts <= :until")
        params["until"] = until

    cursor_ts, cursor_id = _decode_cursor(cursor)
    if cursor_ts is not None and cursor_id is not None:
        clauses.append(
            "(ts < :cursor_ts OR (ts = :cursor_ts AND id < :cursor_id))",
        )
        params["cursor_ts"] = cursor_ts
        params["cursor_id"] = cursor_id

    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    order = "ORDER BY ts DESC, id DESC"

    offset_clause = ""
    if cursor_ts is None and offset > 0:
        offset_clause = " OFFSET :offset"
        params["offset"] = offset

    rows = await session.execute(
        text(
            f"SELECT * FROM agent_probes{where} "  # noqa: S608
            f"{order} LIMIT :limit{offset_clause}",
        ),
        params,
    )
    items = _dict_rows(rows)
    count_row = await session.execute(
        text(f"SELECT COUNT(*) FROM agent_probes{where}"),  # noqa: S608
        {k: v for k, v in params.items() if k not in {"limit", "offset"}},
    )
    total = int(count_row.scalar() or 0)

    next_cursor: str | None = None
    if len(items) == limit:
        last = items[-1]
        next_cursor = _encode_cursor(last.get("ts"), last.get("id"))
    return ProbeListResponse(
        items=items,
        total=total,
        next_cursor=next_cursor,
    )


# --------------------------------------------------------------------------- #
# Facet endpoints — distinct-value dropdowns for the /queries + /probes
# filter row. Capped at 100 entries; see ``_FACET_CAP``.
# --------------------------------------------------------------------------- #


async def _distinct_column(
    session: AsyncSession,
    table: str,
    column: str,
) -> list[str]:
    """Return up to ``_FACET_CAP`` distinct non-null values for a column."""
    if table not in {"agent_queries", "agent_probes"}:
        raise ValueError(f"refusing to facet unknown table: {table!r}")
    if not column.replace("_", "").isalnum():
        raise ValueError(f"refusing non-identifier column: {column!r}")
    rows = await session.execute(
        text(
            f"SELECT DISTINCT {column} AS v FROM {table} "  # noqa: S608
            f"WHERE {column} IS NOT NULL "
            "ORDER BY v ASC LIMIT :cap",
        ),
        {"cap": _FACET_CAP},
    )
    return [str(r["v"]) for r in rows.mappings() if r.get("v") is not None]


@router.get("/queries/facets", response_model=AgentFacetsResponse)
async def list_query_facets(
    session: Annotated[AsyncSession, DBDep],
    _admin: AdminUserDep,
) -> AgentFacetsResponse:
    """Distinct ``channel`` + ``intent`` values for the /queries filter row.

    MT-604: admin-only — see :func:`list_queries`.
    """
    try:
        channels = await _distinct_column(session, "agent_queries", "channel")
        intents = await _distinct_column(session, "agent_queries", "intent")
    except Exception:
        # Fresh DB / missing table: well-shaped empty facets, not 500.
        channels, intents = [], []
    return AgentFacetsResponse(channels=channels, intents=intents)


@router.get("/probes/facets", response_model=AgentFacetsResponse)
async def list_probe_facets(
    session: Annotated[AsyncSession, DBDep],
    _admin: AdminUserDep,
) -> AgentFacetsResponse:
    """Distinct ``kind`` / ``model_used`` / ``verdict`` values for /probes.

    MT-604: admin-only — see :func:`list_probes`.
    """
    try:
        kinds = await _distinct_column(session, "agent_probes", "kind")
        models = await _distinct_column(session, "agent_probes", "model_used")
        # ``verdict`` lives inside the JSONB ``output``; bind the path via
        # a literal (no user input reaches this SQL).
        v_rows = await session.execute(
            text(
                "SELECT DISTINCT output->>'verdict' AS v FROM agent_probes "
                "WHERE output->>'verdict' IS NOT NULL "
                "ORDER BY v ASC LIMIT :cap",
            ),
            {"cap": _FACET_CAP},
        )
        verdicts = [str(r["v"]) for r in v_rows.mappings() if r.get("v") is not None]
    except Exception:
        kinds, models, verdicts = [], [], []
    return AgentFacetsResponse(
        kinds=kinds,
        models=models,
        verdicts=verdicts,
    )


# --------------------------------------------------------------------------- #
# SSE stream + Prometheus.
# --------------------------------------------------------------------------- #


async def _fetch_audit_since(
    session: AsyncSession,
    last_id: int,
) -> list[dict[str, Any]]:
    """Return rows from ``agent_audit_entries`` with ``id > last_id``."""
    rows = await session.execute(
        text(
            "SELECT id, event, ts, ref_ids FROM agent_audit_entries "
            "WHERE id > :last_id ORDER BY id ASC LIMIT 200",
        ),
        {"last_id": last_id},
    )
    return _dict_rows(rows)


async def _sse_event_generator(
    request: Request,
) -> AsyncIterator[bytes]:
    """Yield SSE frames from ``agent_audit_entries`` with a 15 s heartbeat.

    Opens a fresh ``AsyncSession`` per poll iteration so the DB session is
    never held across the ``asyncio.sleep`` — keeps asyncpg's connection
    out of the ``idle_in_transaction_session_timeout`` kill window.
    """
    last_id = 0
    since_heartbeat = 0.0
    while True:
        if await request.is_disconnected():
            return
        async with get_session() as session:
            try:
                rows = await _fetch_audit_since(session, last_id)
            except Exception:
                rows = []
        for row in rows:
            last_id = int(row["id"])
            payload = {
                "event": row["event"],
                "ts": row["ts"].isoformat() if row.get("ts") else None,
                "ref_ids": row.get("ref_ids") or {},
            }
            yield f"data: {json.dumps(payload)}\n\n".encode()
        since_heartbeat += _SSE_POLL_SECONDS
        if not rows and since_heartbeat >= _SSE_HEARTBEAT_SECONDS:
            since_heartbeat = 0.0
            yield b": heartbeat\n\n"
        await asyncio.sleep(_SSE_POLL_SECONDS)


@router.get("/logs/stream")
async def logs_stream(
    request: Request,
    _admin: Annotated[User, Depends(require_admin)],
) -> StreamingResponse:
    """Live SSE tail of ``agent_audit_entries`` rows + 15 s heartbeat.

    MT-601: admin-only. The fan-out tail mixes every tenant's audit
    entries (run lifecycle, probe outputs, classify verdicts, signal
    payloads) into one stream — non-admin callers must use the
    per-run variant ``/agent/runs/{id}/logs/stream`` which already
    verifies ``agent_runs.user_id == caller``.
    """
    return StreamingResponse(
        _sse_event_generator(request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _sse_event_generator_for_run(
    request: Request,
    run_id: str,
) -> AsyncIterator[bytes]:
    """SSE generator scoped to a single ``agent_runs.id``.

    Resumable via ``Last-Event-Id`` (RFC EventSource): when the client
    reconnects with a header value > 0, the stream resumes from
    ``agent_audit_entries.id > Last-Event-Id``. Each frame's ``id:``
    line carries the audit-row id so a reconnect doesn't double-emit.
    The 15 s heartbeat keeps proxies from killing the idle stream.
    """
    last_id_header = request.headers.get("Last-Event-Id", "0")
    try:
        last_id = max(0, int(last_id_header))
    except (TypeError, ValueError):
        last_id = 0
    since_heartbeat = 0.0
    while True:
        if await request.is_disconnected():
            return
        async with get_session() as session:
            try:
                rows = await session.execute(
                    text(
                        "SELECT id, event, ts, ref_ids "
                        "FROM agent_audit_entries "
                        "WHERE id > :last_id "
                        "AND COALESCE(ref_ids->>'run_id', '') = :run_id "
                        "ORDER BY id ASC LIMIT 200",
                    ),
                    {"last_id": last_id, "run_id": run_id},
                )
                fetched = [dict(r) for r in rows.mappings()]
            except Exception:
                fetched = []
        for row in fetched:
            last_id = int(row["id"])
            payload = {
                "event": row["event"],
                "ts": row["ts"].isoformat() if row.get("ts") else None,
                "ref_ids": row.get("ref_ids") or {},
            }
            yield (f"id: {last_id}\ndata: {json.dumps(payload)}\n\n").encode()
        since_heartbeat += _SSE_POLL_SECONDS
        if not fetched and since_heartbeat >= _SSE_HEARTBEAT_SECONDS:
            since_heartbeat = 0.0
            yield b": heartbeat\n\n"
        await asyncio.sleep(_SSE_POLL_SECONDS)


@router.get("/runs/{run_id}/logs/stream")
async def logs_stream_for_run(
    request: Request,
    run_id: UUID,
    user: CurrentUserDep,
    session: Annotated[AsyncSession, DBDep],
) -> StreamingResponse:
    """Per-run SSE tail. Verifies ``agent_runs.user_id == caller`` first.

    The ownership check guards against a Pro user constructing another
    user's UUID — the run id is opaque to the client but the route is
    cheap to enumerate, so the explicit ``user_id`` filter is the
    authorisation boundary.
    """
    row = await session.execute(
        text("SELECT user_id FROM agent_runs WHERE id = :id"),
        {"id": str(run_id)},
    )
    rec = row.first()
    if rec is None or str(rec[0]) != str(user.id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="run not found",
        )
    return StreamingResponse(
        _sse_event_generator_for_run(request, str(run_id)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/tools/tavily/metrics")
async def tavily_tool_metrics(
    request: Request,
    user: CurrentUserDep,
) -> dict[str, Any]:
    """Return the current Tavily tool-metrics hash + config snapshot.

    Shape::

        {
          "name": "tavily",
          "status": "ready" | "not_configured",
          "source": "user" | null,
          "detail": null | "Web search is off: add your own Tavily ...",
          "flags": {
            "tavily_enabled": true,
            "boot_decomp": false,
            "fire_query_augment": false,
            "tick_call_cap": 20
          },
          "metrics": {
            "calls": 0,
            "errors": 0,
            "tokens_out": 0,
            "latency_ms_p50": 0,
            "last_called_at": "2026-04-24T..."
          }
        }

    Status is ``"not_configured"`` when the signed-in user has no
    Tavily key of their own; ``detail`` then says so. There is no
    installation-wide key. The ``metrics`` object is empty when no call
    has landed yet.
    """
    # Lazy import — pulling ``core.agents.tool_metrics`` at module-scope
    # is safe (the module has no DB/LLM deps) but keep it deferred to
    # match the other lazy imports in this router.
    from core.agents.config import TAVILY_NO_USER_KEY_MESSAGE, AgentTools
    from core.agents.tool_metrics import read_metrics

    # Flags come from the live config; the key is the caller's own,
    # re-resolved on every scrape so a freshly-pasted /settings key takes
    # effect without a backend restart.
    try:
        from core.config import _default_user_id, get_settings_for_user

        tools: AgentTools = get_settings_for_user(
            _default_user_id(),
        ).agent_config.tools
    except Exception:
        tools = AgentTools()
    resolved = tools.resolve_tavily_key_with_source(user.id)
    del request  # signature parity
    metrics = await read_metrics("tavily.search")
    return {
        "name": "tavily",
        "status": "ready" if resolved is not None else "not_configured",
        "source": resolved[1] if resolved is not None else None,
        "detail": None if resolved is not None else TAVILY_NO_USER_KEY_MESSAGE,
        "flags": {
            "tavily_enabled": tools.tavily_enabled,
            "boot_decomp": tools.tavily_boot_decomp,
            "fire_query_augment": tools.tavily_fire_query_augment,
            "tick_call_cap": tools.tavily_tick_call_cap,
        },
        "metrics": metrics,
    }


# --------------------------------------------------------------------------- #
# MT-14 — /agent/health + admin unquarantine.
# --------------------------------------------------------------------------- #


def _require_admin_dep() -> Any:
    """Resolve the admin dependency lazily (MT-02 may ship out of order).

    MT-02 introduces ``api.deps.auth.require_admin``. When that file
    isn't on disk yet (parallel-track integration), the route degrades
    to a localhost-only no-op dependency — coding_rules.md notes
    "no auth in v1 (localhost-only)". Once MT-02 lands, the real
    dependency is picked up automatically on the next reload — no
    follow-up code change needed in this router.
    """
    try:
        from api.deps.auth import require_admin

        return require_admin
    except Exception:

        async def _no_admin_dep() -> None:
            return None

        return _no_admin_dep


@router.get("/health")
async def agent_health(
    request: Request,
    session: Annotated[AsyncSession, DBDep],
    _admin: Annotated[Any, Depends(_require_admin_dep())] = None,
) -> dict[str, Any]:
    """Return the per-channel health snapshot (admin-only in v1).

    Shape matches MT-14 §9. The endpoint is admin-only because
    individual ``last_error`` strings can leak upstream auth tokens or
    vendor URL paths.
    """
    from core.agents.health import compute_health_snapshot

    # MT-11: coordinators no longer live in-process — the snapshot is
    # purely DB-derived now. Queue depth lives in the worker process,
    # exposed via the RQ ``rq info`` CLI on the operator side; the
    # API-side health view doesn't read it because /agent/runs is the
    # right surface for "is anything in flight".
    del request  # signature parity with the legacy version
    snap = await compute_health_snapshot(
        session,
        user_id=None,
        queue_depth=0,
        current_task_id=None,
    )
    return snap.model_dump(mode="json")


@router.post("/channels/{kind}/unquarantine")
async def agent_unquarantine_channel(
    kind: str,
    session: Annotated[AsyncSession, DBDep],
    _admin: Annotated[Any, Depends(_require_admin_dep())] = None,
) -> dict[str, Any]:
    """Lift quarantine on ``kind`` (admin-only).

    Resets ``consecutive_failures = 0``, sets ``status = 'active'``,
    and schedules an immediate fire (``next_fire_at = now``). Audit
    row of kind ``channel_unquarantined`` is emitted on success.
    Returns 404 when no channel matches the supplied ``kind``.
    """
    from core.agents.audit import hmac_secret_from_env
    from core.agents.audit_log import AuditLog
    from core.agents.quarantine import unquarantine

    audit = AuditLog(session=session, secret=hmac_secret_from_env())
    affected = await unquarantine(session, kind, audit=audit)
    if not affected:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"channel {kind!r} not found",
        )
    await session.commit()
    return {"status": "active", "kind": kind}


@router.get("/state/{user_id}")
async def agent_state_for_user(
    user_id: UUID,
    session: Annotated[AsyncSession, DBDep],
    _admin: Annotated[Any, Depends(_require_admin_dep())] = None,
) -> dict[str, Any]:
    """Per-user agent surface snapshot (admin-only diagnostic).

    Returns the live shape of three substrates the operator inspects
    when triaging "is X's agent disabled?":

    * ``channels`` — every ``agent_signal_channels`` row owned by the
      user, including ``status``, ``last_status``, ``last_error``,
      ``last_fired_ts``, ``next_fire_at``, ``quarantined_until`` and
      ``consecutive_failures``. Empty list when the user was never
      enrolled (no boot has run yet for them).
    * ``recent_runs`` — last 5 ``agent_runs`` rows so the operator can
      see whether the RQ daemon is still picking up jobs for the user.
    * ``audit`` — last 5 ``agent_audit_entries`` events whose
      ``ref_ids ->> 'user_id'`` matches; surfaces dispatch / quarantine
      events that happened on this user's behalf.

    Read-only — no mutation. Pairs with the existing
    ``POST /agent/channels/{kind}/unquarantine`` for the actual fix.
    """
    rows = await session.execute(
        text(
            "SELECT id, kind, status, last_status, last_error, "
            "last_fired_ts, next_fire_at, quarantined_until, "
            "consecutive_failures, poll_freq_seconds, updated_at "
            "FROM agent_signal_channels "
            "WHERE user_id = CAST(:uid AS uuid) "
            "ORDER BY kind ASC",
        ),
        {"uid": str(user_id)},
    )
    channels = [dict(r) for r in rows.mappings().all()]

    runs_rows = await session.execute(
        text(
            "SELECT id, registry_name, status, created_at, started_at, "
            "finished_at, exit_code, cancel_signaled "
            "FROM agent_runs "
            "WHERE user_id = CAST(:uid AS uuid) "
            "ORDER BY created_at DESC LIMIT 5",
        ),
        {"uid": str(user_id)},
    )
    recent_runs = [dict(r) for r in runs_rows.mappings().all()]

    audit_rows = await session.execute(
        text(
            "SELECT id, ts, event, ref_ids "
            "FROM agent_audit_entries "
            "WHERE ref_ids ->> 'user_id' = :uid "
            "ORDER BY id DESC LIMIT 5",
        ),
        {"uid": str(user_id)},
    )
    audit_recent = [dict(r) for r in audit_rows.mappings().all()]

    enrolled = bool(channels)
    quarantined = [
        c for c in channels
        if c["status"] == "quarantined" or c["quarantined_until"] is not None
    ]
    healthy = enrolled and not quarantined
    return {
        "user_id": str(user_id),
        "enrolled": enrolled,
        "healthy": healthy,
        "quarantined_kinds": [c["kind"] for c in quarantined],
        "channels": channels,
        "recent_runs": recent_runs,
        "audit": audit_recent,
    }


@router.get("/metrics")
async def agent_metrics() -> PlainTextResponse:
    """Prometheus text exposition for :mod:`core.agents.metrics`."""
    # Lazy import — touching ``core.agents.metrics`` triggers the full
    # ``core.agents`` package init (see the module-top circular-import
    # note); delaying keeps module load cheap and stable.
    from core.agents.metrics import (
        agent_companies_dormant,
        agent_companies_tracked,
        get_metrics_registry,
    )

    # Refresh the company gauges from DB on every scrape so Prometheus
    # sees a live snapshot, not a stale coordinator-side cache.
    try:
        async with get_session() as session:
            if agent_companies_tracked is not None:
                agent_companies_tracked.set(
                    await _count_companies_by_status(session, "tracked"),
                )
            if agent_companies_dormant is not None:
                agent_companies_dormant.set(
                    await _count_companies_by_status(session, "dormant"),
                )
    except Exception:  # noqa: S110 — metrics must never 500
        # Stale gauges are preferable to a scrape outage.
        pass
    try:
        from prometheus_client import generate_latest
    except ImportError:
        return PlainTextResponse(
            "prometheus_client not installed",
            media_type="text/plain; version=0.0.4",
        )
    registry = get_metrics_registry()
    body = generate_latest(registry) if registry is not None else b""
    return PlainTextResponse(
        content=body.decode("utf-8") if isinstance(body, bytes) else str(body),
        media_type="text/plain; version=0.0.4",
    )


__all__ = ("router",)
