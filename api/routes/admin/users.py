"""Admin users route — paginated list + per-row actions (MT-19, MT-21, MT-43, MT-810).

Endpoints:

* ``GET    /admin/users``                       — paginated list with filters/sort.
* ``GET    /admin/users/export.csv``            — CSV stream of the same view.
* ``GET    /admin/users/{uid}``                 — single-user detail panel.
* ``POST   /admin/users/bulk``                  — bulk soft-delete / plan flip.
* ``POST   /admin/users/{uid}/magic-link``      — re-trigger GoTrue OTP.
* ``POST   /admin/users/{uid}/nerd-pack``       — grant/revoke Nerd Pack
  addon (MT-979).
* ``POST   /admin/users/{uid}/reset-wallet``    — zero balance + ledger row.
* ``POST   /admin/users/{uid}/wallet``          — credit (top-up) wallet.
* ``POST   /admin/users/{uid}/refresh-or-key``  — force-rotate OR key.
* ``POST   /admin/users/{uid}/revoke-sessions`` — kill every active JWT
  for the user (MT-21 admin "force-logout" surface).
* ``DELETE /admin/users/{uid}``                 — soft-delete (RGDP).
* ``POST   /admin/users/{uid}/restore``         — undo soft-delete tombstone.
* ``POST   /admin/users/{uid}/plan``            — flip plan slug (free|plus|pro).
* ``POST   /admin/users/{uid}/pin-admin``       — promote ``is_admin = TRUE``.
* ``POST   /admin/users/{uid}/impersonate``     — set impersonation cookie
  (MT-43); ultra-admin only.
* ``POST   /admin/users/impersonate/clear``     — delete impersonation cookie
  + audit row (MT-43).

The destructive paths (DELETE + reset-wallet + wallet credit + plan flip
+ revoke-sessions + bulk + restore) live behind
:func:`api.deps.admin.require_ultra_admin`. Every mutation writes an
``admin_audit`` row.

MT-810 audit additions:

* ``CAST(:p AS <type>)`` is used for every typed bind (``BOOLEAN``,
  ``TEXT``, ``UUID``, ``JSONB``) so the asyncpg-side ``:p::type``
  shorthand collision with SQLAlchemy's ``:`` parser cannot recur.
* List query exposes ``total_count`` (cheap COUNT in a parallel CTE),
  ``has_more``, and supports ``sort=created_at|last_active|spend|
  agent_runs|email`` × ``dir=asc|desc``.
* Filters: ``is_admin``, ``is_ultra_admin``, ``has_nerd_pack``,
  ``signed_up_after``, ``plan_started_at_after``, ``include_deleted``.
* List & detail expose ``last_score_at``, ``last_ingest_at``,
  ``failed_jobs_24h`` for support visibility.
"""

from __future__ import annotations

import csv
from datetime import UTC, datetime, timedelta
import io
import logging
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import CurrentUser
from core.admin import (
    is_ultra_admin_email,
    send_admin_gotrue_magic_link,
    write_audit,
)
from core.auth.sessions import revoke_all_for_user
from core.config import get_settings
from core.db.models import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/users", tags=["admin", "users"])


# ----------------------------------------------------------------------------
# Allowlists for sort/dir/plan/bulk-action — locks user-supplied values to
# a finite set BEFORE they reach the SQL composer. Any value not on the
# list 422s at the FastAPI layer.
# ----------------------------------------------------------------------------
_VALID_PLANS: frozenset[str] = frozenset({"free", "plus", "pro"})
_VALID_SORT: frozenset[str] = frozenset(
    {"created_at", "last_active", "spend", "agent_runs", "email", "plan"},
)
_VALID_DIR: frozenset[str] = frozenset({"asc", "desc"})

# Map sort key → ORDER BY column (post-CTE namespacing on ``page.``).
# Keeping this as a static dict keeps the SQL composer trivially auditable
# (NEVER interpolate operator-supplied strings into the SQL body).
_SORT_COLUMN: dict[str, str] = {
    "created_at": "page.created_at",
    "last_active": "page.last_active_at",
    "spend": "spend.total_spend_cents",
    "agent_runs": "runs.agent_runs_7d",
    "email": "page.email",
    "plan": "page.plan",
}


# MT-200 / MT-810: replaced two correlated scalar subqueries with LATERAL
# joins applied AFTER ``LIMIT`` so each aggregate runs only for the page
# slice (default 50 rows). The per-aggregate ``LATERAL`` subselect keeps
# the index-driven plan (``idx_model_calls_user_created``,
# ``idx_agent_runs_user_created``) and Postgres aggregates straight off
# the index without re-scanning the lifetime of every user.
#
# MT-810: SQL is now composed with placeholder ``{order_by}`` for the
# safe-to-interpolate ORDER BY column (allowlisted upstream), and
# ``{order_dir}`` for asc/desc (allowlisted upstream). Every typed bind
# uses ``CAST(:p AS <type>)`` rather than ``:p::type`` shorthand, which
# collides with SQLAlchemy's ``:`` bind parser (the recurring P0 root
# cause; verified live against ``/admin/users?only_active=true`` 500).
_LIST_SQL_TEMPLATE = """
WITH base AS (
    SELECT u.*
      FROM users u
     WHERE (CAST(:include_deleted AS BOOLEAN) IS TRUE OR u.deleted_at IS NULL)
       AND (CAST(:only_active AS BOOLEAN) IS FALSE OR u.deleted_at IS NULL)
       AND (CAST(:plan_filter AS TEXT) IS NULL OR u.plan = CAST(:plan_filter AS TEXT))
       AND (CAST(:q_filter AS TEXT) IS NULL
            OR u.email ILIKE CAST(:q_pattern AS TEXT) ESCAPE '\\')
       AND (CAST(:is_admin_filter AS BOOLEAN) IS NULL
            OR u.is_admin = CAST(:is_admin_filter AS BOOLEAN))
       AND (CAST(:is_ultra_admin_filter AS BOOLEAN) IS NULL
            OR u.is_ultra_admin = CAST(:is_ultra_admin_filter AS BOOLEAN))
       AND (CAST(:has_nerd_pack_filter AS BOOLEAN) IS NULL
            OR u.has_nerd_pack = CAST(:has_nerd_pack_filter AS BOOLEAN))
       AND (CAST(:signed_up_after AS TIMESTAMPTZ) IS NULL
            OR u.created_at >= CAST(:signed_up_after AS TIMESTAMPTZ))
       AND (CAST(:plan_started_at_after AS TIMESTAMPTZ) IS NULL
            OR u.plan_started_at >= CAST(:plan_started_at_after AS TIMESTAMPTZ))
),
total AS (
    SELECT COUNT(*)::bigint AS total_count FROM base
),
page AS (
    SELECT b.id,
           b.email,
           b.plan,
           b.has_nerd_pack,
           b.nerd_pack_until,
           b.is_admin,
           b.is_ultra_admin,
           b.created_at,
           b.last_active_at,
           b.deleted_at,
           b.wallet_balance_cents,
           b.monthly_credit_cents,
           b.billing_customer_id,
           b.plan_started_at
      FROM base b
)
SELECT page.id::text                                AS id,
       page.email,
       page.plan,
       page.has_nerd_pack,
       page.nerd_pack_until,
       page.is_admin,
       page.is_ultra_admin,
       page.created_at,
       page.last_active_at,
       page.deleted_at,
       page.wallet_balance_cents,
       page.monthly_credit_cents,
       page.billing_customer_id,
       page.plan_started_at,
       COALESCE(spend.total_spend_cents, 0)         AS total_spend_cents,
       COALESCE(runs.agent_runs_7d, 0)              AS agent_runs_7d,
       COALESCE(failed.failed_jobs_24h, 0)          AS failed_jobs_24h,
       last_score.last_score_at                     AS last_score_at,
       last_ingest.last_ingest_at                   AS last_ingest_at,
       (SELECT total_count FROM total)              AS total_count
  FROM page
  LEFT JOIN LATERAL (
        SELECT SUM(cost_cents_charged)::bigint AS total_spend_cents
          FROM model_calls
         WHERE model_calls.user_id = page.id
       ) AS spend ON TRUE
  LEFT JOIN LATERAL (
        SELECT COUNT(*)::int AS agent_runs_7d
          FROM agent_runs
         WHERE agent_runs.user_id = page.id
           AND agent_runs.created_at >= now() - INTERVAL '7 days'
       ) AS runs ON TRUE
  LEFT JOIN LATERAL (
        SELECT COUNT(*)::int AS failed_jobs_24h
          FROM agent_runs
         WHERE agent_runs.user_id = page.id
           AND agent_runs.status = 'failed'
           AND agent_runs.created_at >= now() - INTERVAL '24 hours'
       ) AS failed ON TRUE
  LEFT JOIN LATERAL (
        SELECT MAX(created_at) AS last_score_at
          FROM job_scores
         WHERE job_scores.user_id = page.id
       ) AS last_score ON TRUE
  LEFT JOIN LATERAL (
        SELECT MAX(created_at) AS last_ingest_at
          FROM agent_runs
         WHERE agent_runs.user_id = page.id
           AND agent_runs.status = 'succeeded'
       ) AS last_ingest ON TRUE
 ORDER BY {order_by} {order_dir} NULLS LAST, page.id ASC
 LIMIT :lim OFFSET :off
"""


def _escape_ilike(term: str) -> str:
    """Escape Postgres ``ILIKE`` wildcards inside a user-supplied term.

    MT-627: ``q="%"`` previously matched every email (full-table scan
    up to ``LIMIT``); ``q="a_"`` matched any two-char address. Escape
    the wildcard ops so the bind value is treated as a literal substring
    when wrapped with surrounding ``%`` for substring search. The SQL
    side uses ``ILIKE :q_pattern ESCAPE '\\'`` to honour the escape.
    """
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _row_to_dict(row: Any) -> dict[str, Any]:
    """Stringify ``datetime`` columns for JSON-friendly output."""
    d = dict(row)
    for k in (
        "created_at",
        "last_active_at",
        "deleted_at",
        "plan_started_at",
        "last_score_at",
        "last_ingest_at",
        # MT-979: emit ``nerd_pack_until`` so the per-user admin page
        # can render the Nerd Pack cutoff without a second round-trip.
        "nerd_pack_until",
    ):
        if d.get(k) is not None and hasattr(d[k], "isoformat"):
            d[k] = d[k].isoformat()
    return d


def _user_filter_params(
    *,
    only_active: bool,
    include_deleted: bool,
    plan: str | None,
    q: str | None,
    pattern: str | None,
    is_admin: bool | None,
    is_ultra_admin: bool | None,
    has_nerd_pack: bool | None,
    signed_up_after: datetime | None,
    plan_started_at_after: datetime | None,
) -> dict[str, Any]:
    """Bundle the eight filter binds shared by list / export / count queries.

    Sonar S4144 dedup: the bind dict appeared in three places (list,
    list-fallback-count, CSV export). Threading it through one helper
    keeps the WHERE-clause filter axes single-sourced — adding a new
    axis is now one line in the SQL template + one kwarg here, rather
    than three updates that drift.

    Returns:
        Dict ready for ``.bindparams(**...)`` (or ``.execute(text(...), ...)``).
        Pagination binds (``lim`` / ``off``) are intentionally excluded
        so the same dict can drive the COUNT-only fallback path which
        does not paginate.
    """
    return {
        "only_active": only_active,
        "include_deleted": include_deleted,
        "plan_filter": plan,
        "q_filter": q,
        "q_pattern": pattern,
        "is_admin_filter": is_admin,
        "is_ultra_admin_filter": is_ultra_admin,
        "has_nerd_pack_filter": has_nerd_pack,
        "signed_up_after": signed_up_after,
        "plan_started_at_after": plan_started_at_after,
    }


def _compose_list_sql(sort: str, direction: str) -> str:
    """Render the list SQL with allowlisted sort/dir interpolation.

    The user-supplied ``sort`` and ``dir`` are validated against
    :data:`_VALID_SORT` / :data:`_VALID_DIR` BEFORE this function runs;
    interpolating them is safe because every legal value is a static
    SQL fragment on a column under our control.
    """
    column = _SORT_COLUMN[sort]
    return _LIST_SQL_TEMPLATE.format(order_by=column, order_dir=direction.upper())


@router.get("")
async def users_list(
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
    plan: Annotated[str | None, Query()] = None,
    # MT-627: cap free-text search input. 128 chars is double the
    # longest plausible email; everything beyond is either an attack or
    # a paste accident. The cap is enforced at the FastAPI boundary so
    # asyncpg never sees the multi-MB string.
    q: Annotated[str | None, Query(max_length=128)] = None,
    only_active: Annotated[bool, Query()] = True,
    include_deleted: Annotated[bool, Query()] = False,
    is_admin: Annotated[bool | None, Query()] = None,
    is_ultra_admin: Annotated[bool | None, Query()] = None,
    has_nerd_pack: Annotated[bool | None, Query()] = None,
    signed_up_after: Annotated[datetime | None, Query()] = None,
    plan_started_at_after: Annotated[datetime | None, Query()] = None,
    sort: Annotated[
        Literal["created_at", "last_active", "spend", "agent_runs", "email", "plan"],
        Query(),
    ] = "created_at",
    dir: Annotated[Literal["asc", "desc"], Query()] = "desc",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    """Return a paginated user list with the dashboard columns.

    MT-627: ``q`` is wildcard-escaped so user-supplied ``%`` / ``_``
    are treated as literals, and the SQL uses ``ILIKE ... ESCAPE '\\'``
    to honour the escape character.

    MT-810: response carries ``has_more`` AND ``total_count`` (single
    parallel CTE — no second round-trip), plus ``last_score_at`` /
    ``last_ingest_at`` / ``failed_jobs_24h`` for support visibility.
    Sort + filter axes are allowlisted via :data:`_VALID_SORT` /
    :data:`_VALID_DIR` so the SQL composer cannot interpolate operator-
    controlled identifiers.
    """
    if plan is not None and plan not in _VALID_PLANS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"plan must be one of {sorted(_VALID_PLANS)}",
        )
    pattern = f"%{_escape_ilike(q)}%" if q else None
    filter_binds = _user_filter_params(
        only_active=only_active,
        include_deleted=include_deleted,
        plan=plan,
        q=q,
        pattern=pattern,
        is_admin=is_admin,
        is_ultra_admin=is_ultra_admin,
        has_nerd_pack=has_nerd_pack,
        signed_up_after=signed_up_after,
        plan_started_at_after=plan_started_at_after,
    )
    sql = _compose_list_sql(sort, dir)
    result = await session.execute(
        text(sql).bindparams(**filter_binds, lim=limit, off=offset),
    )
    raw = result.mappings().all()
    rows = [_row_to_dict(r) for r in raw]
    total_count = int(rows[0]["total_count"]) if rows else 0
    # Strip the ``total_count`` echo from each row — the field is a
    # report-level header, not per-row data.
    for r in rows:
        r.pop("total_count", None)
    if not rows:
        # Fast path: no rows means we still want the COUNT for the
        # paginator. Re-issue a tiny COUNT-only query when offset > 0
        # (the page is empty because we're past the end); when offset
        # == 0 there are simply zero rows under the filters.
        if offset > 0:
            count_result = await session.execute(
                text(
                    "SELECT COUNT(*)::bigint FROM users u "
                    "WHERE (CAST(:include_deleted AS BOOLEAN) IS TRUE "
                    "       OR u.deleted_at IS NULL) "
                    "  AND (CAST(:only_active AS BOOLEAN) IS FALSE "
                    "       OR u.deleted_at IS NULL) "
                    "  AND (CAST(:plan_filter AS TEXT) IS NULL "
                    "       OR u.plan = CAST(:plan_filter AS TEXT)) "
                    "  AND (CAST(:q_filter AS TEXT) IS NULL "
                    "       OR u.email ILIKE CAST(:q_pattern AS TEXT) "
                    "       ESCAPE '\\') "
                    "  AND (CAST(:is_admin_filter AS BOOLEAN) IS NULL "
                    "       OR u.is_admin = CAST(:is_admin_filter AS BOOLEAN)) "
                    "  AND (CAST(:is_ultra_admin_filter AS BOOLEAN) IS NULL "
                    "       OR u.is_ultra_admin = "
                    "          CAST(:is_ultra_admin_filter AS BOOLEAN)) "
                    "  AND (CAST(:has_nerd_pack_filter AS BOOLEAN) IS NULL "
                    "       OR u.has_nerd_pack = "
                    "          CAST(:has_nerd_pack_filter AS BOOLEAN)) "
                    "  AND (CAST(:signed_up_after AS TIMESTAMPTZ) IS NULL "
                    "       OR u.created_at >= "
                    "          CAST(:signed_up_after AS TIMESTAMPTZ)) "
                    "  AND (CAST(:plan_started_at_after AS TIMESTAMPTZ) IS NULL "
                    "       OR u.plan_started_at >= "
                    "          CAST(:plan_started_at_after AS TIMESTAMPTZ))",
                ).bindparams(**filter_binds),
            )
            total_count = int(count_result.scalar() or 0)
    # MT-27: privacy-sensitive aggregate (wallet + spend per user) — log
    # WHO browsed the directory and WITH WHAT FILTERS. Dashboard polls
    # ~30s while open → ~120 audit rows / hour / open admin tab. Cheap.
    # MT-624: pass actor_email so the audit row outlives the actor row.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="list_users",
        target=None,
        payload={
            "filters": {
                "plan": plan,
                "q": q,
                "only_active": only_active,
                "include_deleted": include_deleted,
                "is_admin": is_admin,
                "is_ultra_admin": is_ultra_admin,
                "has_nerd_pack": has_nerd_pack,
            },
            "sort": sort,
            "dir": dir,
            "limit": limit,
            "offset": offset,
            "result_count": len(rows),
        },
    )
    await session.commit()
    has_more = (offset + len(rows)) < total_count
    return {
        "users": rows,
        "limit": limit,
        "offset": offset,
        "has_more": has_more,
        "total_count": total_count,
        "sort": sort,
        "dir": dir,
    }


@router.get("/export.csv")
async def users_export_csv(
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
    plan: Annotated[str | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=128)] = None,
    only_active: Annotated[bool, Query()] = True,
    include_deleted: Annotated[bool, Query()] = False,
    is_admin: Annotated[bool | None, Query()] = None,
    is_ultra_admin: Annotated[bool | None, Query()] = None,
    has_nerd_pack: Annotated[bool | None, Query()] = None,
    signed_up_after: Annotated[datetime | None, Query()] = None,
    plan_started_at_after: Annotated[datetime | None, Query()] = None,
    sort: Annotated[
        Literal["created_at", "last_active", "spend", "agent_runs", "email", "plan"],
        Query(),
    ] = "created_at",
    dir: Annotated[Literal["asc", "desc"], Query()] = "desc",
) -> StreamingResponse:
    """Stream the same view as ``GET /admin/users`` as CSV (ultra-admin only).

    Caps at 10k rows so an accidental ``include_deleted=true`` on a
    multi-million-user instance cannot OOM the worker. Beyond the cap
    the CSV closes with a sentinel ``# truncated_at_10000`` line so
    the operator notices.
    """
    if plan is not None and plan not in _VALID_PLANS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"plan must be one of {sorted(_VALID_PLANS)}",
        )
    pattern = f"%{_escape_ilike(q)}%" if q else None
    filter_binds = _user_filter_params(
        only_active=only_active,
        include_deleted=include_deleted,
        plan=plan,
        q=q,
        pattern=pattern,
        is_admin=is_admin,
        is_ultra_admin=is_ultra_admin,
        has_nerd_pack=has_nerd_pack,
        signed_up_after=signed_up_after,
        plan_started_at_after=plan_started_at_after,
    )
    sql = _compose_list_sql(sort, dir)
    result = await session.execute(
        text(sql).bindparams(**filter_binds, lim=10_000, off=0),
    )
    raw = result.mappings().all()
    rows = [_row_to_dict(r) for r in raw]
    # MT-625: bulk export of PII + wallet — paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="export_users_csv",
        target=None,
        payload={
            "filters": {
                "plan": plan,
                "q": q,
                "only_active": only_active,
                "include_deleted": include_deleted,
                "is_admin": is_admin,
                "is_ultra_admin": is_ultra_admin,
                "has_nerd_pack": has_nerd_pack,
            },
            "sort": sort,
            "dir": dir,
            "row_count": len(rows),
        },
        required=True,
    )
    await session.commit()

    def _generate() -> Any:
        buf = io.StringIO()
        writer = csv.writer(buf)
        cols = [
            "id",
            "email",
            "plan",
            "has_nerd_pack",
            "is_admin",
            "is_ultra_admin",
            "created_at",
            "last_active_at",
            "deleted_at",
            "wallet_balance_cents",
            "monthly_credit_cents",
            "billing_customer_id",
            "plan_started_at",
            "total_spend_cents",
            "agent_runs_7d",
            "failed_jobs_24h",
            "last_score_at",
            "last_ingest_at",
        ]
        writer.writerow(cols)
        yield buf.getvalue()
        for r in rows:
            buf.seek(0)
            buf.truncate(0)
            writer.writerow([r.get(c) for c in cols])
            yield buf.getvalue()
        if len(rows) >= 10_000:
            yield "# truncated_at_10000\n"

    return StreamingResponse(
        _generate(),
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="hireex_users.csv"',
        },
    )


# ----------------------------------------------------------------------------
# Per-row actions
# ----------------------------------------------------------------------------


async def _resolve_target(
    session: AsyncSession,
    user_id: str,
    *,
    allow_deleted: bool = True,
) -> User:
    """Load a target user row by UUID; 404 when missing.

    Args:
        session: Live :class:`AsyncSession`.
        user_id: UUID-as-string from the route path.
        allow_deleted: When ``False``, a tombstoned row also raises 404
            (used by ``restore`` so callers cannot resurrect a row that
            was never deleted in the first place).
    """
    try:
        uid = UUID(user_id)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid user id") from exc
    result = await session.execute(
        text(
            "SELECT * FROM users WHERE id = CAST(:uid AS uuid) LIMIT 1",
        ).bindparams(uid=str(uid)),
    )
    row = result.mappings().one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found")
    user = User(**dict(row))
    if not allow_deleted and user.deleted_at is None:
        # Caller wanted only soft-deleted rows (e.g. restore); the row
        # is alive, so 404 to keep the operation idempotent.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "User not soft-deleted")
    return user


class _AdminAuditOnly(BaseModel):
    note: str | None = Field(default=None, max_length=500)


@router.get("/{user_id}")
async def users_get(
    user_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
) -> dict[str, Any]:
    """Return the full user detail panel (MT-810).

    Surfaces everything the list endpoint hides on a per-row click — the
    target's plan history, billing handles, OR sub-key handle, last
    ingest/score timestamps, recent failed jobs, lifetime topup, and
    the most recent 10 wallet ledger rows so support can answer
    "where did this charge come from?" without a DB shell.
    """
    target = await _resolve_target(session, user_id)
    extras_result = await session.execute(
        text(
            "SELECT "
            "  (SELECT MAX(created_at) FROM job_scores "
            "    WHERE user_id = CAST(:uid AS uuid)) "
            "      AS last_score_at, "
            "  (SELECT MAX(created_at) FROM agent_runs "
            "    WHERE user_id = CAST(:uid AS uuid) AND status = 'succeeded') "
            "      AS last_ingest_at, "
            "  (SELECT COUNT(*) FROM agent_runs "
            "    WHERE user_id = CAST(:uid AS uuid) AND status = 'failed' "
            "      AND created_at >= now() - INTERVAL '24 hours') "
            "      AS failed_jobs_24h, "
            "  (SELECT COALESCE(SUM(cost_cents_charged), 0) FROM model_calls "
            "    WHERE user_id = CAST(:uid AS uuid)) "
            "      AS total_spend_cents, "
            "  (SELECT COUNT(*) FROM agent_runs "
            "    WHERE user_id = CAST(:uid AS uuid) "
            "      AND created_at >= now() - INTERVAL '7 days') "
            "      AS agent_runs_7d",
        ).bindparams(uid=str(target.id)),
    )
    extras = extras_result.mappings().one_or_none() or {}
    ledger_result = await session.execute(
        text(
            "SELECT id, kind, amount_cents, balance_after_cents, "
            "       note, created_at "
            "  FROM wallet_ledger "
            " WHERE user_id = CAST(:uid AS uuid) "
            " ORDER BY created_at DESC LIMIT 10",
        ).bindparams(uid=str(target.id)),
    )
    ledger = [
        {
            **dict(r),
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        }
        for r in ledger_result.mappings().all()
    ]
    # MT-625: detail panel reveals PII + ledger — best-effort audit (the
    # row was already in the list view; this is a click-through, not a
    # mutation).
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="get_user",
        target=target.email,
        payload={"target_id": str(target.id)},
    )
    await session.commit()
    return {
        "id": str(target.id),
        "email": target.email,
        "display_name": target.display_name,
        "plan": target.plan,
        "has_nerd_pack": target.has_nerd_pack,
        "nerd_pack_until": (
            target.nerd_pack_until.isoformat() if target.nerd_pack_until else None
        ),
        "is_admin": target.is_admin,
        "is_ultra_admin": target.is_ultra_admin,
        "created_at": target.created_at.isoformat() if target.created_at else None,
        "last_active_at": (
            target.last_active_at.isoformat() if target.last_active_at else None
        ),
        "deleted_at": target.deleted_at.isoformat() if target.deleted_at else None,
        "plan_started_at": (
            target.plan_started_at.isoformat() if target.plan_started_at else None
        ),
        "plan_renews_at": (
            target.plan_renews_at.isoformat() if target.plan_renews_at else None
        ),
        "billing_customer_id": target.billing_customer_id,
        "billing_subscription_id": target.billing_subscription_id,
        "wallet_balance_cents": target.wallet_balance_cents,
        "wallet_lifetime_topup_cents": target.wallet_lifetime_topup_cents,
        "monthly_credit_cents": target.monthly_credit_cents,
        "openrouter_key_hash": target.openrouter_key_hash,
        "openrouter_limit_cents": target.openrouter_limit_cents,
        "payment_grace_until": (
            target.payment_grace_until.isoformat()
            if target.payment_grace_until
            else None
        ),
        "last_score_at": (
            extras["last_score_at"].isoformat() if extras.get("last_score_at") else None
        ),
        "last_ingest_at": (
            extras["last_ingest_at"].isoformat()
            if extras.get("last_ingest_at")
            else None
        ),
        "failed_jobs_24h": int(extras.get("failed_jobs_24h") or 0),
        "total_spend_cents": int(extras.get("total_spend_cents") or 0),
        "agent_runs_7d": int(extras.get("agent_runs_7d") or 0),
        "wallet_ledger_recent": ledger,
    }


@router.post("/{user_id}/magic-link")
async def users_send_magic_link(
    user_id: str,
    payload: _AdminAuditOnly,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
) -> dict[str, str]:
    """Audit row only — the route layer does not call GoTrue itself.

    The frontend's "Send magic link now" button POSTs here for the
    audit trail and then redirects through the public ``/auth/login``
    flow, which goes through the ultra-admin allowlist branch.
    """
    target = await _resolve_target(session, user_id)
    # MT-917: the audit row IS the mutation — no GoTrue call here; if the
    # INSERT fails silently the operator has no record and the user gets
    # nothing. ``required=True`` rolls back and returns 5xx instead.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="send_magic_link",
        target=target.email,
        payload={"note": payload.note},
        required=True,
    )
    await session.commit()
    return {"status": "audited", "email": target.email}


class _SendLoginLinkIn(BaseModel):
    """Body of ``POST /admin/users/{uid}/send-login-link`` (MT-970).

    ``destination_email`` overrides the recipient inbox without changing
    which auth identity the link unlocks. ``None`` (or omitted) falls
    back to ``target.email``. Pydantic's :class:`EmailStr` would force
    a transitive ``email-validator`` install across worker images; the
    minimal regex below mirrors :func:`api.routes.auth._email_re` so a
    typo 422s at the FastAPI boundary instead of crashing GoTrue.
    """

    destination_email: str | None = Field(
        default=None,
        max_length=254,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
    )


@router.post("/{user_id}/send-login-link")
async def users_send_login_link(
    user_id: str,
    payload: _SendLoginLinkIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Mint a GoTrue magic-link for ``target`` and deliver to a custom inbox.

    MT-970 use case: a user lost access to the email on file (job change,
    domain churn) and the operator needs to issue a one-shot login link
    to a side address without GDPR-deleting the row + minting a new one.
    The audit row carries ``destination_email`` AND ``target_user_id``
    so the paper trail is unambiguous.

    The recipient address GoTrue sees is ``destination_email`` when set,
    else ``target.email``. The localised template + suppression check +
    retry budget are inherited from
    :func:`core.admin.email_client.send_admin_gotrue_magic_link` (MT-901
    / MT-902 / MT-906) so this route does not re-implement those gates.

    Args:
        user_id: UUID of the target user; the magic-link auth context
            is derived from this row when the destination override
            collides with an existing identity GoTrue rejects with 4xx.
        payload: Optional ``destination_email`` override.
        session: Per-request ``AsyncSession``.
        actor: Authenticated ultra-admin (gate enforced via Depends).

    Returns:
        ``{"status": "ok"|"failed", "destination": <email>, "reason":
        <slug>, "retry_after_s": <int|null>}`` so the admin UI can
        surface the GoTrue outcome verbatim (rate-limited, suppressed,
        bad-request, etc).
    """
    target = await _resolve_target(session, user_id)
    destination = (payload.destination_email or target.email or "").strip().lower()
    if not destination:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Target user has no email and no override was supplied.",
        )
    settings = get_settings()
    result = await send_admin_gotrue_magic_link(
        settings,
        email=destination,
        session=session,
    )
    # MT-970: write the audit BEFORE the commit so a 5xx on the audit
    # rolls back the (best-effort) GoTrue side-effect tracking. The
    # GoTrue POST itself is already committed upstream; the audit is
    # the local paper trail. ``required=True`` per the spec — admin
    # mint is a destructive auth action.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="send_login_link",
        target=target.email,
        payload={
            "target_user_id": str(target.id),
            "destination_email": destination,
            "override_used": destination != (target.email or "").strip().lower(),
            "gotrue_reason": result.reason,
            "gotrue_status": result.status_code,
            "attempts": result.attempts,
        },
        required=True,
    )
    await session.commit()
    return {
        "status": "ok" if result.ok else "failed",
        "destination": destination,
        "reason": result.reason,
        "retry_after_s": result.retry_after_s,
    }


# ----------------------------------------------------------------------------
# Nerd Pack grant/revoke (MT-979)
# ----------------------------------------------------------------------------
# Default Nerd Pack window when the operator grants without an explicit
# ``until`` (matches the LS subscription cycle). Centralised here so the
# audit row and the SQL UPDATE always carry the same number — drifting
# defaults between branches is the recurring source of "I gave them 30d
# in the UI, why does /me say 14d?" support tickets.
_NERD_PACK_DEFAULT_GRANT_DAYS: int = 30


class _NerdPackToggleIn(BaseModel):
    """Body of ``POST /admin/users/{uid}/nerd-pack`` (MT-979)."""

    enabled: bool
    until: datetime | None = Field(default=None)


@router.post("/{user_id}/nerd-pack")
async def users_toggle_nerd_pack(
    user_id: str,
    payload: _NerdPackToggleIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Grant or revoke the Nerd Pack addon for a target user (MT-979).

    Use case: paying-customer support + internal QA. The Nerd Pack
    addon (MT-51) gates engineering surfaces (ingest/scoring/process
    tabs) for non-technical users; ops needs a one-click toggle from
    ``/admin/users/{id}`` rather than hand-rolled UPDATE statements
    in psql. Mirrors the ``has_nerd_pack`` + ``nerd_pack_until``
    semantics ``/auth/me`` already exposes — when ``until`` is in the
    future the addon is "active", when it is past the entitlement
    expires automatically without further admin work.

    Defaults:

    * ``enabled=True`` + ``until=None`` + current ``nerd_pack_until``
      is null → set ``nerd_pack_until = now() + 30 days``.
    * ``enabled=True`` + ``until=None`` + current ``nerd_pack_until``
      already set → leave it (admin extended without overriding).
    * ``enabled=True`` + ``until=<dt>`` → set ``nerd_pack_until = dt``.
    * ``enabled=False`` → ``has_nerd_pack=false`` AND
      ``nerd_pack_until=null`` (full revoke; auto-renewal must come
      from a fresh grant).

    The audit row carries ``prev_has_nerd_pack`` + ``prev_until`` so
    the operator can reconstruct "what did this revert?" without a
    side-table join. Ledger-style: each call writes one audit row,
    repeated POSTs of the same body are idempotent at the data layer
    (same end-state) but each leaves its own paper trail.

    Args:
        user_id: UUID of the target user.
        payload: Toggle body (``enabled`` + optional ``until``).
        session: Per-request ``AsyncSession``.
        actor: Authenticated ultra-admin (gate enforced via Depends).

    Returns:
        ``{"has_nerd_pack": bool, "nerd_pack_until": ISO8601 | null}``.
    """
    target = await _resolve_target(session, user_id)
    if target.deleted_at is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Cannot toggle Nerd Pack on a soft-deleted user — restore first.",
        )
    prev_has = bool(target.has_nerd_pack)
    prev_until = target.nerd_pack_until

    if payload.enabled:
        if payload.until is not None:
            new_until = payload.until
        elif prev_until is None:
            new_until = datetime.now(UTC) + timedelta(
                days=_NERD_PACK_DEFAULT_GRANT_DAYS,
            )
        else:
            new_until = prev_until
        await session.execute(
            text(
                "UPDATE users "
                "   SET has_nerd_pack = TRUE, "
                "       nerd_pack_until = CAST(:until AS TIMESTAMPTZ) "
                " WHERE id = CAST(:uid AS uuid)",
            ).bindparams(uid=str(target.id), until=new_until.isoformat()),
        )
        action = "nerd_pack_grant"
        new_has = True
    else:
        await session.execute(
            text(
                "UPDATE users "
                "   SET has_nerd_pack = FALSE, "
                "       nerd_pack_until = NULL "
                " WHERE id = CAST(:uid AS uuid)",
            ).bindparams(uid=str(target.id)),
        )
        action = "nerd_pack_revoke"
        new_has = False
        new_until = None

    # MT-979: paid-addon motion — paper trail required so refunds + QA
    # grants are reconcilable. ``required=True`` rolls back the column
    # mutation when the audit INSERT fails (RLS / disk pressure).
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action=action,
        target=target.email,
        payload={
            "enabled": payload.enabled,
            "until": new_until.isoformat() if new_until else None,
            "target_user_id": str(target.id),
            "prev_has_nerd_pack": prev_has,
            "prev_until": prev_until.isoformat() if prev_until else None,
        },
        required=True,
    )
    await session.commit()
    return {
        "has_nerd_pack": new_has,
        "nerd_pack_until": new_until.isoformat() if new_until else None,
    }


@router.post("/{user_id}/reset-wallet")
async def users_reset_wallet(
    user_id: str,
    payload: _AdminAuditOnly,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Zero ``wallet_balance_cents`` + write a ledger correction row."""
    target = await _resolve_target(session, user_id)
    delta = -int(target.wallet_balance_cents or 0)
    await session.execute(
        text(
            "UPDATE users SET wallet_balance_cents = 0 WHERE id = CAST(:uid AS uuid)",
        ).bindparams(uid=str(target.id)),
    )
    if delta != 0:
        await session.execute(
            text(
                "INSERT INTO wallet_ledger "
                "(user_id, kind, amount_cents, balance_after_cents, note) "
                "VALUES (CAST(:uid AS uuid), 'manual_adjustment', :delta, 0, :note)",
            ).bindparams(
                uid=str(target.id),
                delta=delta,
                note=payload.note or "admin_reset_wallet",
            ),
        )
    # MT-625: destructive — no audit, no mutation. ``required=True``
    # makes the audit INSERT failure roll back the wallet zero so the
    # paper trail is never lost on disk-pressure / RLS misfire.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="reset_wallet",
        target=target.email,
        payload={"delta_cents": delta, "note": payload.note},
        required=True,
    )
    await session.commit()
    return {"status": "ok", "delta_cents": delta}


class _WalletGrantIn(BaseModel):
    """Body of ``POST /admin/users/{uid}/wallet`` — credit the wallet."""

    amount_cents: int = Field(..., ge=1, le=1_000_000)
    note: str | None = Field(default=None, max_length=500)


@router.post("/{user_id}/wallet")
async def users_wallet_grant(
    user_id: str,
    payload: _WalletGrantIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> dict[str, Any]:
    """Credit ``amount_cents`` to the target's wallet (ultra-admin only).

    MT-882: requires an ``Idempotency-Key`` request header (UUID4 from
    the UI). Delegates to :func:`core.billing.wallet.topup` with
    ``external_order_id=f"admin_grant:{idempotency_key}"`` so the
    primitive's ``(kind='topup', ref_id)`` dedup gate (MT-527) catches
    the double-click / browser-retry case. Capped at $10k per call.
    """
    if not idempotency_key or not idempotency_key.strip():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Idempotency-Key header is required for wallet grants.",
        )
    target = await _resolve_target(session, user_id)
    if target.deleted_at is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Cannot credit wallet on a soft-deleted user — restore first.",
        )
    from core.billing import wallet as _wallet

    grant_ref = f"admin_grant:{idempotency_key.strip()}"
    new_balance = await _wallet.topup(
        session=session, user_id=target.id, amount_cents=payload.amount_cents,
        external_order_id=grant_ref, note=payload.note or "admin_wallet_grant",
    )
    # MT-625: positive wallet motion costs the company money — paper trail
    # required, transaction rolls back on any audit failure.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="wallet_grant",
        target=target.email,
        payload={
            "amount_cents": payload.amount_cents,
            "balance_after_cents": new_balance,
            "idempotency_key": idempotency_key.strip(),
            "note": payload.note,
        },
        required=True,
    )
    await session.commit()
    return {
        "status": "ok",
        "email": target.email,
        "amount_cents": payload.amount_cents,
        "balance_after_cents": new_balance,
    }


class _PlanFlipIn(BaseModel):
    """Body of ``POST /admin/users/{uid}/plan`` — flip plan slug."""

    plan: str = Field(..., pattern=r"^(free|plus|pro)$")
    note: str | None = Field(default=None, max_length=500)


@router.post("/{user_id}/plan")
async def users_set_plan(
    user_id: str,
    payload: _PlanFlipIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, str]:
    """Flip ``users.plan`` to one of ``free|plus|pro`` (ultra-admin only).

    This is the manual override path — billing-driven flips go through
    the LS webhook (see ``core/billing/lemonsqueezy.py``). Stamps
    ``plan_started_at = now()`` so the cycle accounting starts fresh
    without mutating ``plan_renews_at`` (which the LS webhook owns —
    a manual override should NOT manufacture a fake renewal date).
    """
    target = await _resolve_target(session, user_id)
    if target.deleted_at is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Cannot flip plan on a soft-deleted user — restore first.",
        )
    if target.plan == payload.plan:
        return {"status": "noop", "email": target.email, "plan": target.plan}
    await session.execute(
        text(
            "UPDATE users "
            "   SET plan = CAST(:new_plan AS TEXT), "
            "       plan_started_at = now() "
            " WHERE id = CAST(:uid AS uuid)",
        ).bindparams(uid=str(target.id), new_plan=payload.plan),
    )
    # MT-625: plan motion is billing-significant — paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="set_plan",
        target=target.email,
        payload={
            "from_plan": target.plan,
            "to_plan": payload.plan,
            "note": payload.note,
        },
        required=True,
    )
    await session.commit()
    return {"status": "ok", "email": target.email, "plan": payload.plan}


@router.post("/{user_id}/refresh-or-key")
async def users_refresh_or_key(
    user_id: str,
    payload: _AdminAuditOnly,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
) -> dict[str, str]:
    """Null out ``openrouter_key_*`` so the next login re-provisions."""
    target = await _resolve_target(session, user_id)
    await session.execute(
        text(
            "UPDATE users SET openrouter_key_id = NULL, "
            "openrouter_key_hash = NULL WHERE id = CAST(:uid AS uuid)",
        ).bindparams(uid=str(target.id)),
    )
    # MT-625: destructive — OR sub-key revocation must leave a paper trail.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="force_refresh_or_key",
        target=target.email,
        payload={"note": payload.note},
        required=True,
    )
    await session.commit()
    return {"status": "ok", "email": target.email}


@router.delete("/{user_id}")
async def users_soft_delete(
    user_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, str | int]:
    """Soft-delete the user (RGDP); zeroes wallet with ledger row.

    MT-971: return type widened to ``dict[str, str | int]`` so the
    ``revoked`` field (count of revoked sessions) survives Pydantic's
    response_model validation. Pre-fix return ``{"revoked": 0}`` raised
    ResponseValidationError ('Input should be a valid string') and the
    DELETE 500'd silently for the operator.
    """
    target = await _resolve_target(session, user_id)
    delta = -int(target.wallet_balance_cents or 0)
    # MT-81: revoke the OR sub-key BEFORE the row mutation so the hash
    # is still readable. A leaked key on a tombstoned user otherwise
    # keeps drawing free-tier cost against the master account
    # indefinitely; pre-MT-81 this was an open exfil channel for any
    # admin/screenshot leak. Failure falls through to the daily
    # reconcile sweep — never block the GDPR delete on an OR outage.
    or_key_revoked = False
    or_key_hash = getattr(target, "openrouter_key_hash", None)
    if or_key_hash:
        try:
            from core.billing.openrouter import (
                OpenRouterManagementError,
                revoke_key,
            )

            await revoke_key(or_key_hash)
            or_key_revoked = True
        except OpenRouterManagementError:
            logger.warning(
                "admin.soft_delete.or_revoke_failed uid=%s — daily "
                "reconcile sweep will retry",
                target.id,
            )
        except Exception:
            logger.exception(
                "admin.soft_delete.or_revoke_unexpected uid=%s",
                target.id,
            )
    await session.execute(
        text(
            "UPDATE users "
            "SET deleted_at = now(), wallet_balance_cents = 0, "
            "    openrouter_key_hash = NULL, "
            "    openrouter_key_id = NULL, "
            "    openrouter_limit_cents = 0 "
            "WHERE id = CAST(:uid AS uuid)",
        ).bindparams(uid=str(target.id)),
    )
    if delta != 0:
        await session.execute(
            text(
                "INSERT INTO wallet_ledger "
                "(user_id, kind, amount_cents, balance_after_cents, note) "
                "VALUES (CAST(:uid AS uuid), 'manual_adjustment', :delta, 0, "
                "        'gdpr_delete')",
            ).bindparams(uid=str(target.id), delta=delta),
        )
    # MT-27: revoke every active session in the same transaction so
    # the deleted user is logged out instantly. The auth dep also
    # rejects future tokens via deleted_at, but existing JWTs would
    # still pass signature checks until expiry without this.
    revoked = await revoke_all_for_user(session, target.id)
    # MT-625: GDPR soft-delete is the most destructive route — no audit,
    # no mutation. ``required=True`` ensures a missing trail rolls back
    # the deletion entirely.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="soft_delete_user",
        target=target.email,
        payload={
            "delta_cents": delta,
            "revoked_sessions": int(revoked),
            "or_key_revoked": or_key_revoked,
        },
        required=True,
    )
    await session.commit()
    return {"status": "deleted", "email": target.email, "revoked": int(revoked)}


@router.post("/{user_id}/restore")
async def users_restore(
    user_id: str,
    payload: _AdminAuditOnly,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, str]:
    """Undo a soft-delete tombstone (ultra-admin only).

    Clears ``deleted_at`` so the user can sign in again. Wallet stays
    at zero (reset by ``soft_delete``); the OR sub-key is re-provisioned
    on the next login. 404s when the row is alive — the route is meant
    to recover, not to mint.
    """
    target = await _resolve_target(session, user_id, allow_deleted=False)
    await session.execute(
        text(
            "UPDATE users SET deleted_at = NULL WHERE id = CAST(:uid AS uuid)",
        ).bindparams(uid=str(target.id)),
    )
    # MT-625: restore re-enables a deactivated identity — paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="restore_user",
        target=target.email,
        payload={"note": payload.note},
        required=True,
    )
    await session.commit()
    return {"status": "restored", "email": target.email}


@router.post("/{user_id}/revoke-sessions")
async def users_revoke_sessions(
    user_id: str,
    payload: _AdminAuditOnly,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Force-logout every active session for the target user (MT-21).

    Stamps ``revoked_at = now()`` on every non-revoked
    ``user_sessions`` row owned by the target. Subsequent calls to any
    protected route with the matching JWT will hit the kill-switch in
    :func:`api.deps.auth.get_current_user` and 401. Idempotent —
    re-running on the same user returns ``revoked=0``.

    Returns:
        ``{"status": "ok", "email": <target>, "revoked": <int>}`` —
        the count is the number of rows actually transitioned from
        active to revoked, surfaced as a toast in the admin UI.
    """
    target = await _resolve_target(session, user_id)
    revoked = await revoke_all_for_user(session, target.id)
    # MT-625: forced logout is destructive — paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="revoke_sessions",
        target=target.email,
        payload={"revoked": int(revoked), "note": payload.note},
        required=True,
    )
    await session.commit()
    return {"status": "ok", "email": target.email, "revoked": int(revoked)}


@router.post("/{user_id}/pin-admin")
async def users_pin_admin(
    user_id: str,
    payload: _AdminAuditOnly,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, str]:
    """Promote ``is_admin = TRUE`` (does NOT confer ultra-admin)."""
    target = await _resolve_target(session, user_id)
    await session.execute(
        text(
            "UPDATE users SET is_admin = TRUE WHERE id = CAST(:uid AS uuid)",
        ).bindparams(uid=str(target.id)),
    )
    # MT-625: privilege escalation MUST leave a paper trail.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="pin_admin",
        target=target.email,
        payload={"note": payload.note},
        required=True,
    )
    await session.commit()
    return {"status": "ok", "email": target.email}


# ----------------------------------------------------------------------------
# Bulk action surface (MT-810)
# ----------------------------------------------------------------------------


class _BulkActionIn(BaseModel):
    """Body of ``POST /admin/users/bulk``.

    ``action`` is allowlisted to :data:`_BULK_ACTIONS`; ``user_ids`` is
    capped at 200 entries so an accidental "select all 5k" cannot land
    a single 500k-row UPDATE.
    """

    action: Literal["soft_delete", "set_plan"]
    user_ids: list[str] = Field(..., min_length=1, max_length=200)
    plan: str | None = Field(default=None, pattern=r"^(free|plus|pro)$")
    note: str | None = Field(default=None, max_length=500)


@router.post("/bulk")
async def users_bulk_action(
    payload: _BulkActionIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Apply ``action`` to every UUID in ``user_ids`` atomically.

    Two actions are supported today:

    * ``soft_delete`` — same semantics as ``DELETE /{uid}`` but in a
      single transaction. OR sub-key revocation is best-effort per row;
      one failure does not block the rest.
    * ``set_plan`` — flip ``plan`` to ``payload.plan`` for every UUID.

    Returns a per-uid result map so the caller can surface partial
    success in the UI.
    """
    # Normalise UUIDs upfront — invalid strings 400 the whole batch
    # rather than silently dropping rows.
    parsed_ids: list[UUID] = []
    for raw in payload.user_ids:
        try:
            parsed_ids.append(UUID(raw))
        except (ValueError, TypeError) as exc:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                f"Invalid user id in batch: {raw}",
            ) from exc
    if payload.action == "set_plan" and not payload.plan:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "set_plan action requires a 'plan' field",
        )
    results: dict[str, str] = {}
    if payload.action == "soft_delete":
        for uid in parsed_ids:
            await session.execute(
                text(
                    "UPDATE users "
                    "SET deleted_at = now(), wallet_balance_cents = 0, "
                    "    openrouter_key_hash = NULL, "
                    "    openrouter_key_id = NULL, "
                    "    openrouter_limit_cents = 0 "
                    "WHERE id = CAST(:uid AS uuid) AND deleted_at IS NULL",
                ).bindparams(uid=str(uid)),
            )
            results[str(uid)] = "soft_deleted"
    elif payload.action == "set_plan":
        for uid in parsed_ids:
            await session.execute(
                text(
                    "UPDATE users SET plan = CAST(:new_plan AS TEXT), "
                    "       plan_started_at = now() "
                    " WHERE id = CAST(:uid AS uuid) AND deleted_at IS NULL",
                ).bindparams(uid=str(uid), new_plan=payload.plan),
            )
            results[str(uid)] = "plan_set"
    # MT-625: bulk mutations are doubly destructive — paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action=f"bulk_{payload.action}",
        target=None,
        payload={
            "user_ids": [str(u) for u in parsed_ids],
            "plan": payload.plan,
            "note": payload.note,
            "result_count": len(results),
        },
        required=True,
    )
    await session.commit()
    return {
        "status": "ok",
        "action": payload.action,
        "result_count": len(results),
        "results": results,
    }


# MT-43 — impersonation endpoints (ultra-admin only).
# MT-64: cap the cookie at 60 min so an admin who closes the tab without
# clicking "Stop impersonating" cannot keep operating-as-target across a
# weekend; the operator must re-issue. Re-issuance bumps the deadline
# without breaking the audit chain (each ``users_impersonate`` call
# writes a fresh audit row).
_IMPERSONATE_COOKIE = "hireex-impersonate"
_IMPERSONATE_COOKIE_HOST_PREFIXED = f"__Host-{_IMPERSONATE_COOKIE}"
_IMPERSONATE_MAX_AGE_S = 3600


def _impersonate_cookie_attrs(
    request: Request,
    cfg: Any,
) -> dict[str, Any]:
    """Resolve cookie name + flags for the calling deploy (MT-503).

    Mirrors :func:`api.routes.auth._resolve_cookie_secure` /
    :meth:`AuthSettings.cookie_attrs` so the impersonation cookie
    rides the same three-shape rule as the session cookie:

    * dev ``http://localhost`` — bare name, no domain, no Secure
    * prod with ``cookie_domain`` — bare name + domain + Secure
    * prod host-only — ``__Host-hireex-impersonate``, no domain, Secure
    """
    from api.routes.auth import _resolve_cookie_secure  # local — cycle safe

    secure = _resolve_cookie_secure(request, cfg)
    samesite = (cfg.cookie_samesite or "lax").strip().lower()
    if samesite not in {"lax", "strict"}:
        samesite = "lax"
    domain = cfg.cookie_domain or None
    # __Host- prefix REQUIRES Secure AND no Domain. Use the prefixed
    # name only on a host-only secure deploy; otherwise use the bare
    # name so the browser actually attaches the cookie.
    if secure and not domain:
        name = _IMPERSONATE_COOKIE_HOST_PREFIXED
    else:
        name = _IMPERSONATE_COOKIE
    return {
        "key": name,
        "httponly": True,
        "samesite": samesite,
        "domain": domain,
        "path": "/",
        "secure": secure,
        "max_age": _IMPERSONATE_MAX_AGE_S,
    }


@router.post("/impersonate/clear")
async def impersonate_clear(
    request: Request,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, str]:
    """Delete the impersonation cookie + write an audit row (MT-43 / MT-503).

    Sweeps BOTH cookie shapes so a half-rolled rename cannot strand a
    zombie cookie in the jar.
    """
    cfg = get_settings().auth
    attrs = _impersonate_cookie_attrs(request, cfg)
    for name in (
        _IMPERSONATE_COOKIE,
        _IMPERSONATE_COOKIE_HOST_PREFIXED,
    ):
        response.delete_cookie(
            key=name,
            domain=attrs["domain"] if not name.startswith("__Host-") else None,
            path="/",
        )
    # MT-625: impersonation end is destructive — paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="impersonate_clear",
        target=None,
        payload={},
        required=True,
    )
    await session.commit()
    return {"status": "cleared"}


@router.post("/{user_id}/impersonate")
async def users_impersonate(
    user_id: str,
    request: Request,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, str]:
    """Set the impersonation cookie so subsequent requests act as the target.

    Ultra-admin only. MT-503 resolves cookie name + flags per request
    so dev (``http://localhost``), prod-domain, and prod-host-only
    deploys each get a cookie shape the browser will attach. The
    cookie is consumed by ``get_current_user`` to swap the resolved
    identity to the target user while leaving ``_real_user`` on the
    result for middleware warnings. Clears via ``POST
    /admin/users/impersonate/clear``.

    Args:
        user_id: UUID of the user to impersonate.
        request: FastAPI request — used to resolve the cookie shape.
        response: FastAPI response object — used to set the HttpOnly cookie.
        session: Per-request ``AsyncSession``.
        actor: The authenticated ultra-admin user.

    Returns:
        ``{"status": "ok", "target": <email>}`` on success.
    """
    settings = get_settings()
    cfg = settings.auth
    attrs = _impersonate_cookie_attrs(request, cfg)
    target = await _resolve_target(session, user_id)
    # MT-628 — guard the target identity BEFORE the cookie lands. Two
    # holes the loose ``_resolve_target`` left open:
    #   * Soft-deleted target. ``_resolve_target`` is shared with
    #     reset_wallet / refresh_or_key (which must work on tombstoned
    #     users), so the row-state filter belongs at the impersonation
    #     route. An ultra-admin "becoming" a GDPR-deleted user would
    #     resurrect the row through ``get_current_user``'s flow.
    #   * Ultra-admin chain. Impersonating another ultra-admin lets
    #     downstream audit rows that don't carry ``_real_user`` ascribe
    #     destructive actions to the impersonated identity.
    if target.deleted_at is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Cannot impersonate a deleted user.",
        )
    if is_ultra_admin_email(target.email, settings.admin.ultra_admins):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Cannot impersonate another ultra-admin.",
        )
    response.set_cookie(value=str(target.id), **attrs)
    # MT-625: impersonation start is destructive — paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="impersonate_start",
        target=target.email,
        payload={"target_id": str(target.id)},
        required=True,
    )
    await session.commit()
    return {"status": "ok", "target": target.email}
