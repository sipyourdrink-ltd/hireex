"""Admin monitoring route — overview + percentile history + SLO panel.

* ``GET /admin/monitoring/overview`` — five surfaces in one snapshot (MT-45).
* ``GET /admin/monitoring/history``  — per-surface p50/p95/p99 over a
  rolling sliding window (MT-197).
* ``GET /admin/monitoring/slos``     — codified SLO targets (MT-198).
* ``GET /admin/monitoring/pipeline-activity`` — per-source inserts/hour
  for the last 48 h plus 24 h totals (MT-803).
* ``GET /admin/monitoring/supervisor-activity`` — time-since-last
  ingest/score start + exit derived from ``maintenance_runs``
  (MT-800). The card is the operator's first signal that the
  supervisor stopped emitting cycles, even when the percentile
  panels look quiet. Distinct from the MT-803 per-source ingest
  rollup because it tracks the SUPERVISOR heart-beat, not the
  source-level INSERT signal.

All routes are gated by ``Depends(require_admin)`` at the mount level in
:mod:`api.routes.admin`. Read-only — no mutations.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from core.admin.monitoring import MonitoringOverview, get_monitoring_overview
from core.observability.percentiles import (
    PercentileSnapshot,
    get_all_snapshots,
    get_snapshot,
)
from core.observability.slos import slos_as_dicts

log = logging.getLogger(__name__)

router = APIRouter(prefix="/monitoring", tags=["admin", "monitoring"])


class HistoryEntry(BaseModel):
    """One line in :class:`HistoryResponse` — per-surface percentiles."""

    surface: str
    p50_ms: float
    p95_ms: float
    p99_ms: float
    samples: int
    window_seconds: int


class HistoryResponse(BaseModel):
    """Aggregate response for ``GET /admin/monitoring/history``."""

    surfaces: list[HistoryEntry]


def _entry(surface: str, snap: PercentileSnapshot) -> HistoryEntry:
    return HistoryEntry(
        surface=surface,
        p50_ms=round(snap.p50, 2),
        p95_ms=round(snap.p95, 2),
        p99_ms=round(snap.p99, 2),
        samples=snap.count,
        window_seconds=snap.window_seconds,
    )


@router.get("/overview", response_model=MonitoringOverview)
async def monitoring_overview(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> Any:
    """Return all five health-check surfaces in one on-demand snapshot."""
    return await get_monitoring_overview(session)


@router.get("/history")
async def monitoring_history(
    surface: Annotated[
        str | None,
        Query(description="Limit to one surface; defaults to all."),
    ] = None,
) -> HistoryResponse:
    """Return per-surface p50/p95/p99 from the in-process sliding window.

    The percentile store is populated by ``TraceIdMiddleware`` on every
    HTTP request and by the maintenance scheduler on each tick. Empty
    surfaces (no recent samples) collapse to zero values.
    """
    if surface:
        return HistoryResponse(surfaces=[_entry(surface, get_snapshot(surface))])
    snaps = get_all_snapshots()
    return HistoryResponse(
        surfaces=[_entry(name, snap) for name, snap in sorted(snaps.items())],
    )


@router.get("/slos")
async def monitoring_slos() -> dict[str, Any]:
    """Return the codified SLO targets — see ``core/observability/slos.py``."""
    return {"slos": slos_as_dicts()}


# --------------------------------------------------------------------------- #
# MT-803 — per-source pipeline-activity tile.
# --------------------------------------------------------------------------- #


class SourceActivity(BaseModel):
    """One source's recent ingest signal.

    ``hourly_buckets`` is the dense 48-element vector (oldest first)
    that the admin sparkline renders directly — missing hours are
    backfilled with zero so the curve stays time-aligned, mirroring
    the pattern in ``web/src/components/stats/recency-sparkline.tsx``.
    """

    source: str
    last_insert_at: datetime | None = None
    inserts_24h: int = 0
    hourly_buckets: list[int] = Field(default_factory=list)


class PipelineActivityResponse(BaseModel):
    """Aggregate body for ``GET /admin/monitoring/pipeline-activity``."""

    window_hours: int
    sources: list[SourceActivity]


@router.get("/pipeline-activity")
async def pipeline_activity(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> PipelineActivityResponse:
    """Per-source inserts/hour for the last 48 h + 24 h totals (MT-803).

    Output is dense — every source gets exactly 48 hourly buckets so
    the admin sparkline does not have to backfill on the client. The
    ``inserts_24h`` figure mirrors the rolling-24-h column on the
    user-facing pipeline-status pill, so the operator can verify
    parity at a glance.
    """
    window_hours = 48
    now = datetime.now(UTC)
    cutoff = now - timedelta(hours=window_hours)

    try:
        result = await session.execute(
            text(
                """
                SELECT source,
                       date_trunc('hour', created_at) AS bucket,
                       COUNT(*) AS n
                  FROM job_listings
                 WHERE created_at >= :cutoff AND source IS NOT NULL
                 GROUP BY source, bucket
                 ORDER BY source, bucket
                """,
            ),
            {"cutoff": cutoff},
        )
        rows = list(result.mappings().all())
    except Exception as exc:
        log.info("monitoring.pipeline_activity_query_failed err=%s", exc)
        rows = []

    # Bucket index 0 = oldest hour (cutoff..cutoff+1h);
    # bucket index 47 = current hour. Aligning by the floor of ``now``
    # keeps the rendered sparkline calibrated to wall-clock time even
    # mid-hour.
    last_bucket_start = now.replace(minute=0, second=0, microsecond=0)
    first_bucket_start = last_bucket_start - timedelta(
        hours=window_hours - 1,
    )
    sources: dict[str, SourceActivity] = {}
    for row in rows:
        source = str(row["source"])
        bucket_dt = row["bucket"]
        if bucket_dt is None:
            continue
        if bucket_dt.tzinfo is None:
            bucket_dt = bucket_dt.replace(tzinfo=UTC)
        idx = int(
            (bucket_dt - first_bucket_start).total_seconds() // 3600,
        )
        if idx < 0 or idx >= window_hours:
            continue
        activity = sources.setdefault(
            source,
            SourceActivity(
                source=source,
                hourly_buckets=[0] * window_hours,
            ),
        )
        count = int(row["n"] or 0)
        activity.hourly_buckets[idx] += count
        # 24 h total is the right-half of the buckets; aggregate
        # afterwards so a per-row branch stays out of the inner loop.

    twenty_four_cutoff_idx = window_hours // 2
    for activity in sources.values():
        activity.inserts_24h = sum(
            activity.hourly_buckets[twenty_four_cutoff_idx:],
        )

    # Pull the most-recent insert per source in one extra round trip.
    try:
        last_rows = await session.execute(
            text(
                "SELECT source, MAX(created_at) AS last_at "
                "FROM job_listings WHERE source IS NOT NULL "
                "GROUP BY source",
            ),
        )
        for row in last_rows.mappings().all():
            source = str(row["source"])
            ts = row["last_at"]
            if ts is None:
                continue
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            sources.setdefault(
                source,
                SourceActivity(
                    source=source,
                    hourly_buckets=[0] * window_hours,
                ),
            ).last_insert_at = ts
    except Exception as exc:
        log.info("monitoring.pipeline_activity_last_failed err=%s", exc)

    sorted_sources = sorted(sources.values(), key=lambda s: s.source)
    return PipelineActivityResponse(
        window_hours=window_hours,
        sources=sorted_sources,
    )


# ---------------------------------------------------------------------------
# MT-800 — Supervisor activity tile.
# ---------------------------------------------------------------------------
# The supervisor writes one ``maintenance_runs`` row per cycle:
#   * ``name = auto_pipeline_<proc>``  (e.g. ``auto_pipeline_ingest``).
#   * ``started_at``  set on row insert (cycle start).
#   * ``finished_at`` updated on cycle exit; ``ok`` = rc in (None, 0).
#
# A ``time_since_last_*_start`` value climbing past the configured
# interval (1800s ingest / 300s score) means either the supervisor
# task crashed silently — the prod failure mode that lost 5 days of
# ingest before MT-800 — or the cycle is stuck in the inner poll. The
# operator-visible age is the panel's whole point: a frozen number IS
# the alert. Distinct from MT-803's ``/pipeline-activity`` which
# tracks per-source insert signal — this one tracks the SUPERVISOR
# heart-beat, regardless of whether any rows actually landed.
_SUPERVISOR_PROCS: tuple[str, ...] = ("ingest", "score")


class SupervisorActivityEntry(BaseModel):
    """Per-proc supervisor heart-beat for the /admin/monitoring tile."""

    proc: str
    last_start_at: str | None
    last_exit_at: str | None
    time_since_last_start_s: float | None
    time_since_last_exit_s: float | None


class SupervisorActivityResponse(BaseModel):
    """Aggregate response for ``GET /admin/monitoring/supervisor-activity``."""

    procs: list[SupervisorActivityEntry]
    generated_at: str


@router.get("/supervisor-activity")
async def monitoring_supervisor_activity(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> SupervisorActivityResponse:
    """Return time-since-last start/exit per supervisor-managed proc.

    Reads ``maintenance_runs`` rows where ``name = 'auto_pipeline_<proc>'``
    and computes ``now - max(started_at)`` / ``now - max(finished_at)``
    in seconds. ``None`` when the supervisor has never written a row
    (cold container, table missing, DB blip — all valid degraded
    states; the UI shows "—" without breaking the page).

    On a DB error (engine not booted, ``maintenance_runs`` not yet
    migrated) we degrade to a payload of empty rows so the panel
    renders "—" instead of erroring the whole monitoring page out.
    """
    now = datetime.now(UTC)
    entries: list[SupervisorActivityEntry] = []
    try:
        rows = await session.execute(
            text(
                "SELECT name, MAX(started_at) AS last_start, "
                "       MAX(finished_at) AS last_finished "
                "FROM maintenance_runs "
                "WHERE name = ANY(:names) "
                "GROUP BY name",
            ),
            {"names": [f"auto_pipeline_{p}" for p in _SUPERVISOR_PROCS]},
        )
        by_name: dict[str, tuple[Any, Any]] = {
            r["name"]: (r["last_start"], r["last_finished"])
            for r in rows.mappings().all()
        }
    except Exception as exc:
        log.warning(
            "monitoring.supervisor_activity_query_failed err=%s",
            exc,
        )
        by_name = {}

    for proc in _SUPERVISOR_PROCS:
        last_start, last_exit = by_name.get(f"auto_pipeline_{proc}", (None, None))
        entries.append(
            SupervisorActivityEntry(
                proc=proc,
                last_start_at=_iso(last_start),
                last_exit_at=_iso(last_exit),
                time_since_last_start_s=_age_s(now, last_start),
                time_since_last_exit_s=_age_s(now, last_exit),
            ),
        )
    return SupervisorActivityResponse(
        procs=entries,
        generated_at=now.isoformat(),
    )


def _iso(value: Any) -> str | None:
    """Stringify a tz-aware datetime to ISO-8601, normalising naive→UTC."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()
    return str(value)


def _age_s(now: datetime, value: Any) -> float | None:
    """Return seconds between ``value`` and ``now``; ``None`` when unset."""
    if value is None:
        return None
    if isinstance(value, datetime):
        ts = value if value.tzinfo else value.replace(tzinfo=UTC)
        return max(0.0, (now - ts).total_seconds())
    return None
