"""Per-user pipeline admin controls (MT-951).

Surfaces a tightly-scoped operator console for one user at a time:

* ``GET  /admin/users/{uid}/pipeline``                — aggregated state.
* ``POST /admin/users/{uid}/scoring/trigger``         — kick a fresh
  ``score.fanout_for_user`` run via the curated dispatch path.
* ``POST /admin/users/{uid}/agent/{action}`` where
  ``action ∈ {pause, resume, tick, quarantine}``.

Hard constraints (carried over from the spec; enforced by tests):

* Read paths never mutate.
* The ``tick`` and ``scoring/trigger`` endpoints INSERT new
  ``agent_runs`` rows via :func:`core.runners.dispatch.dispatch`. They
  must NEVER mutate ``job_scores`` / ``model_calls`` / ``users`` /
  ``wallet_*`` rows.
* ``pause`` / ``resume`` / ``quarantine`` flip
  ``agent_signal_channels`` flags only — the existing per-user reseed
  primitive the coordinator already reads.
* Every state-changing route writes one ``admin_audit`` row with
  ``required=True`` (MT-137 contract) BEFORE the response is sent.

The router is gated by :func:`api.deps.admin.require_ultra_admin` at
the route layer (NOT only at app-mount), matching the
``/admin/maintenance/test-send`` pattern — destructive operator
buttons must not be reachable to a stock admin.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import logging
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from core.admin import write_audit
from core.db.models import User
from core.runners.dispatch import DispatchError, dispatch, signal_cancel

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/users", tags=["admin", "user_pipeline"])


# --------------------------------------------------------------------------- #
# Allowlist for the agent action verb. The Path layer rejects anything not
# on this list with a 422 BEFORE the dispatch hop fires (defence in depth).
# --------------------------------------------------------------------------- #
AgentAction = Literal["pause", "resume", "tick", "quarantine"]

# Registry names used by the dispatch layer (closed set per
# ``core/runners/job_registry.py::JOBS``). Hard-coded here so a typo
# travels via review, not via runtime.
_TICK_REGISTRY: str = "agent.run_user_tick"
_SCORING_REGISTRY: str = "score.fanout_for_user"

# Action slugs landed on every ``admin_audit`` row. Tests pin these
# strings so a refactor that breaks the audit UI fails loudly.
_AUDIT_TRIGGER_SCORING: str = "admin.user_pipeline.scoring_trigger"
_AUDIT_AGENT_ACTION_PREFIX: str = "admin.user_pipeline.agent_"


class _AdminPipelineNote(BaseModel):
    """Body for every state-changing pipeline endpoint."""

    note: str | None = Field(default=None, max_length=500)


class _ScoringEntry(BaseModel):
    """One row in the per-user scoring tail."""

    job_id: int
    role_title: str | None
    company_title: str | None
    unified_score: float | None
    rationale: str | None
    scored_at: str | None


class _AgentRunEntry(BaseModel):
    """One row in the per-user agent_runs tail."""

    id: str
    registry_name: str
    status: str
    created_at: str | None
    started_at: str | None
    finished_at: str | None
    exit_code: int | None


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


async def _resolve_target(session: AsyncSession, user_id: str) -> User:
    """Load the target ``users`` row by UUID; 404 when missing.

    Mirrors :func:`api.routes.admin.users._resolve_target` but kept
    local so the pipeline router has no implicit cross-module
    dependency on the users router internals.
    """
    try:
        uid = UUID(user_id)
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Invalid user id"
        ) from exc
    row_result = await session.execute(
        text(
            "SELECT * FROM users WHERE id = CAST(:uid AS uuid) LIMIT 1",
        ).bindparams(uid=str(uid)),
    )
    row = row_result.mappings().one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    return User(**dict(row))


def _iso(value: Any) -> str | None:
    """Render a ``datetime`` (or ``None``) as an ISO-8601 string."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


async def _fetch_scoring_state(
    session: AsyncSession, user_uuid: str
) -> dict[str, Any]:
    """Aggregate per-user scoring state.

    Reads ``job_scores`` (counts + 10 latest rows joined with
    ``job_listings``). Read-only.
    """
    counts_result = await session.execute(
        text(
            "SELECT "
            "  COUNT(*) FILTER (WHERE created_at >= now() - INTERVAL '24 hours') "
            "    AS last_24h, "
            "  COUNT(*) FILTER (WHERE created_at >= now() - INTERVAL '7 days') "
            "    AS last_7d, "
            "  COUNT(*) FILTER (WHERE created_at >= now() - INTERVAL '30 days') "
            "    AS last_30d "
            "FROM job_scores "
            "WHERE user_id = CAST(:uid AS uuid)",
        ).bindparams(uid=user_uuid),
    )
    counts: dict[str, Any] = dict(counts_result.mappings().one_or_none() or {})
    latest_result = await session.execute(
        text(
            "SELECT s.job_id, j.role_title, j.company_title, "
            "       s.unified_score, s.rationale, s.created_at AS scored_at "
            "  FROM job_scores s "
            "  LEFT JOIN job_listings j ON j.id = s.job_id "
            " WHERE s.user_id = CAST(:uid AS uuid) "
            " ORDER BY s.created_at DESC NULLS LAST "
            " LIMIT 10",
        ).bindparams(uid=user_uuid),
    )
    latest = [
        {
            "job_id": int(r["job_id"]),
            "role_title": r["role_title"],
            "company_title": r["company_title"],
            "unified_score": (
                float(r["unified_score"])
                if r["unified_score"] is not None
                else None
            ),
            "rationale": r["rationale"],
            "scored_at": _iso(r["scored_at"]),
        }
        for r in latest_result.mappings().all()
    ]
    return {
        "last_24h": int(counts.get("last_24h") or 0),
        "last_7d": int(counts.get("last_7d") or 0),
        "last_30d": int(counts.get("last_30d") or 0),
        "latest": latest,
    }


async def _fetch_agent_state(
    session: AsyncSession, user_uuid: str
) -> dict[str, Any]:
    """Aggregate per-user agent state.

    Pulls the latest 10 ``agent_runs`` rows + the per-channel pause /
    quarantine flags from ``agent_signal_channels``. Derives a single
    ``state`` enum so the UI does not have to recompute it.
    """
    runs_result = await session.execute(
        text(
            "SELECT id, registry_name, status, created_at, started_at, "
            "       finished_at, exit_code "
            "  FROM agent_runs "
            " WHERE user_id = CAST(:uid AS uuid) "
            " ORDER BY created_at DESC "
            " LIMIT 10",
        ).bindparams(uid=user_uuid),
    )
    runs = [
        {
            "id": str(r["id"]),
            "registry_name": r["registry_name"],
            "status": r["status"],
            "created_at": _iso(r["created_at"]),
            "started_at": _iso(r["started_at"]),
            "finished_at": _iso(r["finished_at"]),
            "exit_code": (
                int(r["exit_code"]) if r["exit_code"] is not None else None
            ),
        }
        for r in runs_result.mappings().all()
    ]
    channels_result = await session.execute(
        text(
            "SELECT "
            "  COUNT(*) AS total, "
            "  COUNT(*) FILTER (WHERE enabled = TRUE) AS enabled, "
            "  COUNT(*) FILTER (WHERE quarantined_until IS NOT NULL "
            "                   AND quarantined_until > now()) "
            "    AS quarantined, "
            "  MAX(quarantined_until) AS quarantined_until "
            "FROM agent_signal_channels "
            "WHERE user_id = CAST(:uid AS uuid)",
        ).bindparams(uid=user_uuid),
    )
    ch: dict[str, Any] = dict(channels_result.mappings().one_or_none() or {})
    enabled = int(ch.get("enabled") or 0)
    quarantined = int(ch.get("quarantined") or 0)
    total = int(ch.get("total") or 0)
    has_running = any(r["status"] in ("queued", "running") for r in runs)
    if quarantined > 0:
        state = "quarantined"
    elif total > 0 and enabled == 0:
        state = "paused"
    elif has_running:
        state = "running"
    else:
        state = "idle"
    return {
        "state": state,
        "channels_total": total,
        "channels_enabled": enabled,
        "channels_quarantined": quarantined,
        "quarantined_until": _iso(ch.get("quarantined_until")),
        "runs": runs,
    }


async def _fetch_ingest_breadcrumbs(
    session: AsyncSession, user_uuid: str
) -> list[dict[str, Any]]:
    """Return the user's most recent first-run / onboarding history.

    System-wide ingest events have no per-user pivot today (the spec
    flagged this); the closest user-scoped surrogate is the
    ``onboarding.first_run`` ``agent_runs`` row, which fires when a new
    profile lands and triggers a fresh ingest fan-out for that user's
    interests.
    """
    result = await session.execute(
        text(
            "SELECT id, registry_name, status, created_at, finished_at, "
            "       exit_code "
            "  FROM agent_runs "
            " WHERE user_id = CAST(:uid AS uuid) "
            "   AND registry_name = 'onboarding.first_run' "
            " ORDER BY created_at DESC "
            " LIMIT 5",
        ).bindparams(uid=user_uuid),
    )
    return [
        {
            "id": str(r["id"]),
            "registry_name": r["registry_name"],
            "status": r["status"],
            "created_at": _iso(r["created_at"]),
            "finished_at": _iso(r["finished_at"]),
            "exit_code": (
                int(r["exit_code"]) if r["exit_code"] is not None else None
            ),
        }
        for r in result.mappings().all()
    ]


async def _latest_active_tick_id(
    session: AsyncSession, user_uuid: str
) -> str | None:
    """Return the latest non-terminal ``agent.run_user_tick`` run id."""
    result = await session.execute(
        text(
            "SELECT id FROM agent_runs "
            "WHERE user_id = CAST(:uid AS uuid) "
            "  AND registry_name = :name "
            "  AND status IN ('queued', 'running') "
            "ORDER BY created_at DESC LIMIT 1",
        ).bindparams(uid=user_uuid, name=_TICK_REGISTRY),
    )
    row = result.first()
    if row is None:
        return None
    return str(row[0])


async def _disable_user_channels(
    session: AsyncSession, user_uuid: str
) -> int:
    """Flip ``enabled = FALSE`` on every signal channel owned by the user.

    Returns the row count touched. Idempotent — running it twice still
    yields zero changes the second time.
    """
    result = await session.execute(
        text(
            "UPDATE agent_signal_channels "
            "   SET enabled = FALSE, updated_at = now() "
            " WHERE user_id = CAST(:uid AS uuid) "
            "   AND enabled = TRUE",
        ).bindparams(uid=user_uuid),
    )
    rowcount = getattr(result, "rowcount", 0) or 0
    return int(rowcount)


async def _enable_user_channels(
    session: AsyncSession, user_uuid: str
) -> int:
    """Flip ``enabled = TRUE`` and clear ``quarantined_until`` for the user.

    Returns the row count touched. Idempotent.
    """
    result = await session.execute(
        text(
            "UPDATE agent_signal_channels "
            "   SET enabled = TRUE, "
            "       quarantined_until = NULL, "
            "       consecutive_failures = 0, "
            "       updated_at = now() "
            " WHERE user_id = CAST(:uid AS uuid) "
            "   AND (enabled = FALSE OR quarantined_until IS NOT NULL)",
        ).bindparams(uid=user_uuid),
    )
    rowcount = getattr(result, "rowcount", 0) or 0
    return int(rowcount)


async def _quarantine_user_channels(
    session: AsyncSession, user_uuid: str, hours: int = 24
) -> int:
    """Stamp a 24h quarantine + disable every signal channel for the user.

    Returns the row count touched. Idempotent — extending an existing
    quarantine is intentional, since the operator's click means "the
    24h window restarts now".
    """
    result = await session.execute(
        text(
            "UPDATE agent_signal_channels "
            "   SET enabled = FALSE, "
            "       quarantined_until = now() + (:hours || ' hours')::interval, "
            "       updated_at = now() "
            " WHERE user_id = CAST(:uid AS uuid)",
        ).bindparams(uid=user_uuid, hours=str(hours)),
    )
    rowcount = getattr(result, "rowcount", 0) or 0
    return int(rowcount)


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #


@router.get("/{user_id}/pipeline")
async def get_user_pipeline(
    user_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Return aggregated per-user pipeline state.

    Read-only. Surfaces three sections (ingest breadcrumbs, scoring
    counters + tail, agent runs + channel flags) in one payload so the
    operator UI renders without a fan-out.
    """
    target = await _resolve_target(session, user_id)
    user_uuid = str(target.id)
    scoring = await _fetch_scoring_state(session, user_uuid)
    agent = await _fetch_agent_state(session, user_uuid)
    ingest = await _fetch_ingest_breadcrumbs(session, user_uuid)
    logger.info(
        "admin.user_pipeline.get actor_id=%s target_id=%s state=%s",
        actor.id,
        target.id,
        agent["state"],
    )
    return {
        "user_id": user_uuid,
        "email": target.email,
        "plan": target.plan,
        "is_admin": target.is_admin,
        "wallet_balance_cents": target.wallet_balance_cents,
        "agent": agent,
        "scoring": scoring,
        "ingest": ingest,
    }


@router.post("/{user_id}/scoring/trigger")
async def trigger_user_scoring(
    user_id: str,
    payload: _AdminPipelineNote,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Enqueue a fresh ``score.fanout_for_user`` run for the target.

    Returns ``{run_id, registry_name, dispatched_at}``. Fully idempotent
    in the sense that the underlying score flow upserts on
    ``(user_id, job_id)``; the dispatch layer DOES insert a new
    ``agent_runs`` row per call (non-singleton), which is the audit
    trail the operator needs.
    """
    target = await _resolve_target(session, user_id)
    user_uuid = str(target.id)
    try:
        run_id = await asyncio.to_thread(
            dispatch, _SCORING_REGISTRY, target.id, None
        )
    except DispatchError as exc:
        logger.exception(
            "admin.user_pipeline.scoring_trigger.dispatch_failed "
            "actor_id=%s target_id=%s",
            actor.id,
            target.id,
        )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "scoring dispatch failed; retry shortly.",
        ) from exc
    dispatched_at = datetime.now(tz=UTC).isoformat()
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action=_AUDIT_TRIGGER_SCORING,
        target=target.email,
        payload={
            "target_id": user_uuid,
            "run_id": run_id,
            "registry_name": _SCORING_REGISTRY,
            "note": payload.note,
        },
        required=True,
    )
    await session.commit()
    logger.info(
        "admin.user_pipeline.scoring_trigger actor_id=%s target_id=%s "
        "run_id=%s",
        actor.id,
        target.id,
        run_id,
    )
    return {
        "run_id": run_id,
        "registry_name": _SCORING_REGISTRY,
        "dispatched_at": dispatched_at,
    }


@router.post("/{user_id}/agent/{action}")
async def control_user_agent(
    user_id: str,
    action: AgentAction,
    payload: _AdminPipelineNote,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Idempotent per-user agent control.

    The four verbs map to the existing pause / resume primitives:

    * ``pause``      — disable the user's signal channels + cancel the
      running tick (if any).
    * ``resume``     — re-enable the user's signal channels (operator
      can click ``tick`` after to actually re-enqueue).
    * ``tick``       — ``dispatch("agent.run_user_tick", uid)``;
      idempotent (singleton — returns existing run_id when one is in
      flight).
    * ``quarantine`` — 24h quarantine on every signal channel + cancel
      the running tick.
    """
    target = await _resolve_target(session, user_id)
    user_uuid = str(target.id)
    audit_action = f"{_AUDIT_AGENT_ACTION_PREFIX}{action}"
    audit_payload: dict[str, Any] = {
        "target_id": user_uuid,
        "note": payload.note,
    }
    response: dict[str, Any] = {"action": action}

    if action == "pause":
        cancelled = await _cancel_running_tick(session, user_uuid, target.id)
        rows = await _disable_user_channels(session, user_uuid)
        audit_payload.update(
            {"channels_disabled": rows, "cancelled_run_id": cancelled}
        )
        response.update(
            {"channels_disabled": rows, "cancelled_run_id": cancelled}
        )
    elif action == "resume":
        rows = await _enable_user_channels(session, user_uuid)
        audit_payload.update({"channels_enabled": rows})
        response.update({"channels_enabled": rows})
    elif action == "tick":
        try:
            run_id = await asyncio.to_thread(
                dispatch, _TICK_REGISTRY, target.id, None
            )
        except DispatchError as exc:
            logger.exception(
                "admin.user_pipeline.agent_tick.dispatch_failed "
                "actor_id=%s target_id=%s",
                actor.id,
                target.id,
            )
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "agent dispatch failed; retry shortly.",
            ) from exc
        audit_payload.update(
            {"run_id": run_id, "registry_name": _TICK_REGISTRY}
        )
        response.update({"run_id": run_id, "registry_name": _TICK_REGISTRY})
    elif action == "quarantine":
        cancelled = await _cancel_running_tick(session, user_uuid, target.id)
        rows = await _quarantine_user_channels(session, user_uuid)
        audit_payload.update(
            {"channels_quarantined": rows, "cancelled_run_id": cancelled}
        )
        response.update(
            {"channels_quarantined": rows, "cancelled_run_id": cancelled}
        )
    else:  # pragma: no cover — Path Literal closes this branch upstream.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Unknown action")

    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action=audit_action,
        target=target.email,
        payload=audit_payload,
        required=True,
    )
    await session.commit()
    logger.info(
        "admin.user_pipeline.agent_action actor_id=%s target_id=%s "
        "action=%s response=%s",
        actor.id,
        target.id,
        action,
        response,
    )
    return response


async def _cancel_running_tick(
    session: AsyncSession, user_uuid: str, user_id: UUID
) -> str | None:
    """Best-effort cancel of the latest non-terminal tick for the user.

    Returns the cancelled run_id when one was in flight; ``None`` when
    the user had no active tick. The pub/sub failure mode in
    :func:`signal_cancel` is already swallowed inside that helper, so
    the outer route stays green even when Redis flaps.
    """
    run_id = await _latest_active_tick_id(session, user_uuid)
    if run_id is None:
        return None
    try:
        await asyncio.to_thread(signal_cancel, user_id, run_id)
    except Exception:  # pragma: no cover — signal_cancel swallows internally
        logger.exception(
            "admin.user_pipeline.cancel_running_tick.failed "
            "user_id=%s run_id=%s",
            user_uuid,
            run_id,
        )
    return run_id


__all__ = ["router"]
