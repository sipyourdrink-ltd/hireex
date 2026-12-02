"""Admin Jobs Browser route — full ``job_listings`` view (MT-806).

The bootstrap admin (``is_admin=true`` OR ``is_ultra_admin=true``) is a
process-control persona, not a tenant. They never get a personal
shortlist; instead they need a flat surface over every row in
``job_listings`` so they can audit ingest output, filter by source /
work_type / posting_date, and drill into any role to see who got it
scored and what each user's unified_score was.

Endpoints:

* ``GET /admin/jobs/browse`` — paginated job listings with aggregated
  score stats (avg/max/count). Supports source/work_type/posted_within/
  min_score/max_score/q filters and posting_date/created_at/match_score
  sort.
* ``GET /admin/jobs/{id}/scores`` — per-user breakdown for a single
  role: ``(user_id, email, plan, unified_score, match_score, scored_at)``.

Both routes are mounted under ``/admin``, which is gated by
``Depends(require_admin)`` at the app-mount layer in :mod:`api.main`,
so an authenticated non-admin gets 403 from the outer dependency. The
inner ``require_engine_room_writes`` check is intentionally NOT used —
this surface is read-only.

Audit: every browse + drill-in writes an ``admin_audit`` row (best-
effort) so an offboarded admin scraping the queue leaves a paper trail.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import CurrentUser
from core.admin import write_audit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/jobs", tags=["admin", "jobs"])


# Sort keys exposed to the frontend → SQL fragment that ORDERs the page.
# All values are LITERAL fragments — never user-supplied — so binding
# them by lookup keeps the route safe from injection (vs. concatenating
# the raw query parameter into the SELECT).
_SORT_FRAGMENTS: Final[dict[str, str]] = {
    "posting_date_desc": "jl.posting_date DESC NULLS LAST, jl.id DESC",
    "posting_date_asc": "jl.posting_date ASC NULLS LAST, jl.id ASC",
    "created_at_desc": "jl.collection_date DESC, jl.id DESC",
    "created_at_asc": "jl.collection_date ASC, jl.id ASC",
    "max_score_desc": "agg.max_unified_score DESC NULLS LAST, jl.id DESC",
    "max_score_asc": "agg.max_unified_score ASC NULLS LAST, jl.id ASC",
    "avg_score_desc": "agg.avg_unified_score DESC NULLS LAST, jl.id DESC",
}

# Posted-within → SQL interval. Mirrors the lazy-user triage chips so
# the operator's mental model matches what users see on /today.
_POSTED_WITHIN_FRAGMENTS: Final[dict[str, str]] = {
    "24h": "1 day",
    "7d": "7 days",
    "30d": "30 days",
}

_WORK_TYPE_WHITELIST: Final[frozenset[str]] = frozenset(
    {"remote", "onsite", "hybrid", "unknown"},
)

# MT-806: cap free-text search input. 128 chars is double the longest
# plausible role title; everything beyond is either an attack or a
# paste accident. Mirrors :mod:`api.routes.admin.users`.
_Q_MAX_LENGTH: Final[int] = 128


def _escape_ilike(term: str) -> str:
    """Escape Postgres ILIKE wildcards inside a user-supplied term.

    Mirrors :func:`api.routes.admin.users._escape_ilike` so an admin
    pasting ``%`` / ``_`` finds those literal characters in role
    titles instead of every row in the table.
    """
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _parse_csv_tokens(raw: str | None, *, lowercase: bool = False) -> list[str] | None:
    """Split a comma-separated query param; ``None``/empty → ``None``.

    Drops empty tokens (from ``?source=,greenhouse,``) and optionally
    lowercases for the work_type case-insensitive match.
    """
    if raw is None or raw == "":
        return None
    tokens = [t.strip() for t in raw.split(",") if t.strip()]
    if lowercase:
        tokens = [t.lower() for t in tokens]
    return tokens or None


@router.get("/browse")
async def jobs_browse(
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
    q: Annotated[
        str | None,
        Query(max_length=_Q_MAX_LENGTH, description="ILIKE on role/company"),
    ] = None,
    source: Annotated[str | None, Query()] = None,
    work_type: Annotated[str | None, Query()] = None,
    posted_within: Annotated[
        str | None,
        Query(pattern="^(24h|7d|30d)$"),
    ] = None,
    min_score: Annotated[float | None, Query(ge=0, le=100)] = None,
    max_score: Annotated[float | None, Query(ge=0, le=100)] = None,
    archived: Annotated[bool | None, Query()] = None,
    sort: Annotated[str, Query()] = "posting_date_desc",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """Return a paginated slice of ``job_listings`` + aggregated scores.

    Aggregates per row:
        * ``scored_users`` — distinct ``user_id`` count from
          ``job_scores`` (ignores rows without a unified_score).
        * ``avg_unified_score`` — float average across users.
        * ``max_unified_score`` — float max across users.

    The aggregate join uses a LEFT JOIN LATERAL so empty / unscored
    rows still surface (just with NULL aggregates). Matches the
    ``LATERAL`` pattern in :mod:`api.routes.admin.users` so the index
    plan stays sane on a 1M-row corpus.

    Args:
        session: Per-request async session.
        actor: Authenticated admin (validated by outer ``require_admin``).
        q: ILIKE substring against ``role_title || company_title``.
        source: Comma-separated list of ``job_listings.source`` values.
        work_type: Comma-separated list of WorkType enum values.
        posted_within: One of ``24h`` / ``7d`` / ``30d``.
        min_score / max_score: Aggregate ``max_unified_score`` bounds.
        archived: When ``False``, filter rows where every score row is
            archived; ``None`` returns everything (default).
        sort: Key in :data:`_SORT_FRAGMENTS`.
        limit / offset: Pagination — caller draws ``has_more`` from the
            ``len == limit`` heuristic (cheap; matches /admin/users).

    Raises:
        HTTPException: 400 on an invalid sort key or out-of-whitelist
            work_type value.

    Returns:
        ``{"jobs": [...], "limit": N, "offset": N, "has_more": bool}``.
    """
    if sort not in _SORT_FRAGMENTS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"invalid sort: {sort}",
        )
    work_types = _parse_csv_tokens(work_type, lowercase=True)
    if work_types is not None:
        invalid = [w for w in work_types if w not in _WORK_TYPE_WHITELIST]
        if invalid:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail=f"invalid work_type value(s): {','.join(invalid)}",
            )
    sources = _parse_csv_tokens(source)

    where_clauses: list[str] = []
    params: dict[str, Any] = {"lim": int(limit), "off": int(offset)}
    if q:
        where_clauses.append(
            "(jl.role_title ILIKE :q_pattern ESCAPE '\\' "
            "OR jl.company_title ILIKE :q_pattern ESCAPE '\\')",
        )
        params["q_pattern"] = f"%{_escape_ilike(q)}%"
    if sources:
        where_clauses.append("jl.source = ANY(:sources)")
        params["sources"] = sources
    if work_types:
        where_clauses.append("LOWER(jl.work_type::text) = ANY(:work_types)")
        params["work_types"] = work_types
    if posted_within is not None:
        # Map to a literal interval string; the dict lookup means the
        # value is never user-supplied at the SQL layer.
        interval = _POSTED_WITHIN_FRAGMENTS[posted_within]
        where_clauses.append(
            f"jl.posting_date >= now() - INTERVAL '{interval}'",
        )
    if archived is False:
        # Show non-archived rows: include unscored rows (no js row at
        # all) AND rows where at least one score is non-archived.
        where_clauses.append(
            "(NOT EXISTS ("
            "  SELECT 1 FROM job_scores js2 "
            "   WHERE js2.job_id = jl.id AND js2.is_archived = TRUE"
            ") OR EXISTS ("
            "  SELECT 1 FROM job_scores js3 "
            "   WHERE js3.job_id = jl.id AND js3.is_archived = FALSE"
            "))",
        )
    if min_score is not None:
        where_clauses.append("agg.max_unified_score >= :min_score")
        params["min_score"] = float(min_score)
    if max_score is not None:
        where_clauses.append("agg.max_unified_score <= :max_score")
        params["max_score"] = float(max_score)

    where_sql = "WHERE " + " AND ".join(where_clauses) if where_clauses else ""
    order_sql = _SORT_FRAGMENTS[sort]
    sql = f"""
        SELECT jl.id,
               jl.uuid::text AS uuid,
               jl.source,
               jl.external_id,
               jl.role_title,
               jl.company_title,
               jl.role_location,
               jl.work_type::text AS work_type,
               jl.job_posting_url,
               jl.posting_date,
               jl.collection_date,
               jl.application_status,
               COALESCE(agg.scored_users, 0)::int AS scored_users,
               agg.avg_unified_score,
               agg.max_unified_score
          FROM job_listings jl
          LEFT JOIN LATERAL (
                SELECT COUNT(DISTINCT js.user_id) AS scored_users,
                       AVG(js.unified_score)      AS avg_unified_score,
                       MAX(js.unified_score)      AS max_unified_score
                  FROM job_scores js
                 WHERE js.job_id = jl.id
                   AND js.unified_score IS NOT NULL
               ) AS agg ON TRUE
        {where_sql}
         ORDER BY {order_sql}
         LIMIT :lim OFFSET :off
    """
    result = await session.execute(text(sql), params)
    rows: list[dict[str, Any]] = []
    for row in result.mappings().all():
        d = dict(row)
        for k in ("posting_date", "collection_date"):
            if d.get(k) is not None:
                d[k] = d[k].isoformat()
        if d.get("avg_unified_score") is not None:
            d["avg_unified_score"] = float(d["avg_unified_score"])
        if d.get("max_unified_score") is not None:
            d["max_unified_score"] = float(d["max_unified_score"])
        rows.append(d)

    # Best-effort audit: who's browsing what filters? Mirrors the audit
    # row shape used by :func:`api.routes.admin.users.users_list`. DB
    # blip on the audit table never 500s the read view.
    try:
        await write_audit(
            session,
            actor_user_id=str(actor.id),
            actor_email=actor.email,
            action="admin_jobs_browse",
            target=None,
            payload={
                "filters": {
                    "q": q,
                    "source": sources,
                    "work_type": work_types,
                    "posted_within": posted_within,
                    "min_score": min_score,
                    "max_score": max_score,
                    "archived": archived,
                },
                "sort": sort,
                "limit": limit,
                "offset": offset,
                "result_count": len(rows),
            },
        )
        await session.commit()
    except Exception:
        logger.exception("admin_jobs_browse_audit_failed")

    has_more = len(rows) == limit
    return {
        "jobs": rows,
        "limit": limit,
        "offset": offset,
        "has_more": has_more,
        "sort": sort,
    }


@router.get("/{job_id}/scores")
async def jobs_score_breakdown(
    job_id: int,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
) -> dict[str, Any]:
    """Return every ``(user, score)`` pair for a single ``job_listings`` row.

    Used by the Jobs Browser drawer so the admin can see, for one role,
    which users have a score and what each unified_score was. Soft-
    deleted users are excluded; the row order is ``unified_score DESC``
    so the strongest match is first.

    Args:
        job_id: Primary key of ``job_listings`` row.
        session: Per-request async session.
        actor: Authenticated admin (validated by outer ``require_admin``).

    Raises:
        HTTPException: 404 when the row does not exist.

    Returns:
        ``{"job_id": id, "scores": [{"user_id", "email", "plan",
        "unified_score", "match_score", "scored_at"}, ...]}``.
    """
    # Confirm the row exists first so we 404 cleanly instead of
    # returning ``scores: []`` for an unknown id.
    head = await session.execute(
        text(
            "SELECT id, role_title, company_title FROM job_listings "
            "WHERE id = :jid LIMIT 1",
        ),
        {"jid": int(job_id)},
    )
    head_row = head.first()
    if head_row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")

    result = await session.execute(
        text(
            """
            SELECT u.id::text AS user_id,
                   u.email,
                   u.plan,
                   u.is_admin,
                   js.unified_score,
                   js.match_score,
                   js.user_action,
                   js.is_archived,
                   js.score_origin,
                   js.created_at AS scored_at,
                   js.updated_at AS updated_at
              FROM job_scores js
              JOIN users u ON u.id = js.user_id
             WHERE js.job_id = :jid
               AND u.deleted_at IS NULL
             ORDER BY js.unified_score DESC NULLS LAST, js.id DESC
            """,
        ),
        {"jid": int(job_id)},
    )
    rows: list[dict[str, Any]] = []
    for row in result.mappings().all():
        d = dict(row)
        for k in ("scored_at", "updated_at"):
            if d.get(k) is not None:
                d[k] = d[k].isoformat()
        if d.get("unified_score") is not None:
            d["unified_score"] = float(d["unified_score"])
        if d.get("match_score") is not None:
            d["match_score"] = float(d["match_score"])
        rows.append(d)

    try:
        await write_audit(
            session,
            actor_user_id=str(actor.id),
            actor_email=actor.email,
            action="admin_jobs_score_breakdown",
            target=str(job_id),
            payload={"result_count": len(rows)},
        )
        await session.commit()
    except Exception:
        logger.exception("admin_jobs_score_breakdown_audit_failed")

    return {
        "job_id": int(job_id),
        "role_title": head_row[1],
        "company_title": head_row[2],
        "scores": rows,
    }
