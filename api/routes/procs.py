"""Routes for managed subprocesses (``ingest``, ``score``) with SSE logs.

Endpoints:

- ``GET /procs`` — statuses for both.
- ``GET /procs/{name}`` — one status.
- ``POST /procs/{name}/action`` — ``start`` / ``stop`` / ``pause`` / ``resume``.
- ``GET /procs/{name}/logs?tail=N`` — last N ring-buffered lines as JSON.
- ``GET /procs/{name}/logs/stream`` — live SSE of new lines + ``:ping`` heartbeat.
- ``GET /procs/{name}/metrics`` — structured session counters (T-505).

Name validation happens at the route boundary; anything outside
``ALLOWED_NAMES`` 404s. Errors match the project's ``{"detail": "..."}`` shape.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from api.deps.auth import admin_identities, require_admin
from core.cache import proc_metrics
from core.config import _default_user_id
from core.db.models import User
from core.llm.errors import LLMBlockedForAdminToolError
from core.llm.impersonation import admin_tool_env, admin_tool_may_use
from core.proc_manager import (
    ALLOWED_NAMES,
    DEFAULT_ARGS,
    LogLine,
    ProcName,
    get_manager,
)

# T-505: procs whose worker writes structured metrics into Redis. Added
# here and only here — ``/procs/{name}/metrics`` returns ``404`` for
# anything outside this set so the frontend feature-detects correctly
# and unmigrated procs (``ingest``, ``verify``) keep using the legacy
# log-parsed ``useLogStats`` path. Extend when T-507 / future tickets
# instrument more workers.
_METRICS_PROCS: frozenset[ProcName] = frozenset({"score"})

router = APIRouter(tags=["procs"], prefix="/procs")


class ProcActionRequest(BaseModel):
    action: Literal["start", "stop", "pause", "resume"]
    args: list[str] | None = Field(default=None, max_length=64)


class ProcStatusOut(BaseModel):
    name: str
    state: Literal["idle", "running", "paused", "exited"]
    pid: int | None
    started_at: float | None
    exit_code: int | None
    args: list[str]


class LogLineOut(BaseModel):
    ts: float
    text: str


class LogsResponse(BaseModel):
    lines: list[LogLineOut]


class ProcCounters(BaseModel):
    """Session-scope counters mirrored from the Redis HASH."""

    fetched: int = 0
    scored: int = 0
    duplicates: int = 0
    off_topic: int = 0
    failed: int = 0
    cycles: int = 0


class ProcOperational(BaseModel):
    """Operational telemetry derived from the counters + latency window."""

    tokens_total: int = 0
    tokens_per_sec_60s: float = 0.0
    retries: int = 0
    errors: int = 0
    avg_row_latency_ms_60s: int = 0


class ProcMetricsOut(BaseModel):
    """Structured metrics for a managed proc (T-505).

    ``started_at`` is epoch seconds stamped at worker boot; null before the
    first session. Counters reset on every ``start`` — this endpoint is
    session-scoped by design (lifetime totals live at ``/stats``).
    """

    process: str
    started_at: float | None = None
    counters: ProcCounters = Field(default_factory=ProcCounters)
    operational: ProcOperational = Field(default_factory=ProcOperational)


def _check(name: str) -> ProcName:
    if name not in ALLOWED_NAMES:
        raise HTTPException(status_code=404, detail=f"unknown proc: {name}")
    return name  # type: ignore[return-value]


_AdminDep = Annotated[User, Depends(require_admin)]


def _calls_model(name: ProcName, args: list[str] | None) -> bool:
    """Whether the proc makes model calls with these arguments."""
    if name == "score":
        return True
    return name == "ingest" and "--prefilter" in (args or DEFAULT_ARGS[name])


def _target_user(args: list[str] | None) -> str:
    """Return the account the proc runs for: ``--user-id`` or the default user."""
    argv = list(args or [])
    for i, arg in enumerate(argv):
        if arg == "--user-id" and i + 1 < len(argv):
            return argv[i + 1]
        if arg.startswith("--user-id="):
            return arg.split("=", 1)[1]
    return _default_user_id()


@router.get("")
async def list_procs(_: _AdminDep) -> list[ProcStatusOut]:
    """List all managed proc statuses. MT-601: admin-only.

    The status payload exposes pid / args / state — operational
    plumbing that no end-user surface ever needed but every signed-in
    user could read (the engine-room observability tab showed it to
    non-admin users).
    """
    return [ProcStatusOut(**s.as_dict()) for s in get_manager().status_all()]


@router.get(
    "/{name}",
    responses={404: {"description": "Unknown proc name"}},
)
async def get_proc(name: str, _: _AdminDep) -> ProcStatusOut:
    """Single proc status. MT-601: admin-only."""
    pname = _check(name)
    return ProcStatusOut(**get_manager().status(pname).as_dict())


@router.post(
    "/{name}/action",
    status_code=202,
    responses={
        404: {"description": "Unknown proc name"},
        409: {"description": "Action conflicts with current proc state"},
    },
)
async def proc_action(
    name: str,
    payload: ProcActionRequest,
    admin: _AdminDep,
) -> ProcStatusOut:
    """Start / stop / pause / resume a managed proc. Admin-only.

    ``start`` of a proc that calls a model (``score``; ``ingest`` with
    ``--prefilter``) runs only for the acting admin's own account: a
    ``--user-id`` naming anyone else, or a default user that is not the
    admin, answers 403 ``llm_blocked_for_admin_tool``. The child process
    inherits the admin-tool marker, so its backend refuses any other
    user's key as well.
    """
    pname = _check(name)
    mgr = get_manager()
    actor = getattr(admin, "_real_user", None) or admin
    identities = admin_identities(actor)
    if payload.action == "start" and _calls_model(pname, payload.args):
        target = _target_user(payload.args)
        if not admin_tool_may_use(target, identities):
            exc = LLMBlockedForAdminToolError(user_id=target, actor_id=actor.id)
            raise HTTPException(
                status_code=403,
                detail={"kind": exc.kind, "detail": str(exc)},
            )
    try:
        if payload.action == "start":
            status = mgr.start(pname, payload.args, env=admin_tool_env(identities))
        elif payload.action == "stop":
            status = mgr.stop(pname)
        elif payload.action == "pause":
            status = mgr.pause(pname)
        else:  # resume
            status = mgr.resume(pname)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ProcStatusOut(**status.as_dict())


@router.get(
    "/{name}/logs",
    responses={404: {"description": "Unknown proc name"}},
)
async def get_logs(
    name: str,
    _: _AdminDep,
    tail: Annotated[int, Query(ge=0, le=500)] = 200,
) -> LogsResponse:
    """Tail of the ring-buffered proc log. MT-601: admin-only.

    The ring buffer carries scrape URLs, OpenRouter model IDs +
    tier-failure reasons, raw JD bodies (prompt-injection echoes),
    candidate profile snippets and transient API keys via 401 echoes.
    None of this can leave the engine room.
    """
    pname = _check(name)
    return LogsResponse(
        lines=[LogLineOut(**ln.as_dict()) for ln in get_manager().tail(pname, tail)],
    )


@router.get(
    "/{name}/logs/stream",
    responses={404: {"description": "Unknown proc name"}},
)
async def stream_logs(name: str, _: _AdminDep) -> StreamingResponse:
    """Live SSE tail of the proc log. MT-601: admin-only.

    Same payload + leak surface as ``GET /logs``; gated identically so
    a non-admin SSE consumer cannot drink from the firehose. Note:
    ``/procs/`` stays exempt from the per-IP rate limiter because the
    new admin gate is the binding authorisation boundary now.
    """
    pname = _check(name)
    mgr = get_manager()

    async def gen() -> AsyncIterator[bytes]:
        q = mgr.subscribe(pname)
        try:
            for ln in mgr.tail(pname, 200):
                yield _sse(ln)
            while True:
                try:
                    ln = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield _sse(ln)
                except TimeoutError:
                    yield b":ping\n\n"
        finally:
            mgr.unsubscribe(pname, q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get(
    "/{name}/metrics",
    responses={
        404: {"description": "Unknown proc name or metrics not available"},
    },
)
async def get_proc_metrics(name: str, _: _AdminDep) -> ProcMetricsOut:
    """Return session-scope metrics for proc ``name`` (T-505).

    Reads the ``hireex:proc:<name>:metrics`` Redis hash populated by the
    worker. Returns all-zeros + ``started_at=null`` when Redis is offline
    or the proc has never run, so the client can render the "awaiting"
    state without bespoke error handling.

    Procs not in ``_METRICS_PROCS`` (the migration allow-list) 404 so the
    frontend falls back to the legacy log-parsed strip; this keeps
    ``/ingest`` / ``/verify`` rendering unchanged until their workers
    gain counter-writing paths.
    """
    pname = _check(name)
    if pname not in _METRICS_PROCS:
        raise HTTPException(
            status_code=404,
            detail=f"metrics not available for proc: {pname}",
        )
    data: dict[str, Any] = await proc_metrics.snapshot(pname)
    return ProcMetricsOut(
        process=pname,
        started_at=data.get("started_at"),
        counters=ProcCounters(**data.get("counters", {})),
        operational=ProcOperational(**data.get("operational", {})),
    )


def _sse(line: LogLine) -> bytes:
    payload = json.dumps({"ts": line.ts, "text": line.text}, ensure_ascii=False)
    return f"data: {payload}\n\n".encode()
