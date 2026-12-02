"""Analyst-agent parallel scoring Prefect flow.

The analyst agent reads each Briefing-candidate record (per
brand-reframe-master.md §5) and produces a fit score plus the
per-record rationale paragraph rendered in the customer's dashboard.

Ticket 220 rewrite: single ``OpenRouterBackend`` + ``JobScorer`` per
flow run; concurrency is a bare ``asyncio.Semaphore``; no circuit
breaker, no scorer pool, no tenacity retries at the flow layer (retry
lives inside the backend). Database helpers (unscored-record
selection, bulk save, deletion) are kept intact — the changed surface
is strictly the scoring worker.

MT-550 + MT-556 (paired refactor):

* ``_get_unscored_jobs_impl`` keys the per-user mutex on
  ``job_scores.is_in_flight`` (one row per ``(user_id, job_id)``)
  rather than the cross-tenant ``job_listings.is_being_scored`` flag.
  Two users scoring the same JD no longer block each other.
* ``_score_one`` builds an ``llm_call`` thunk and routes through
  :func:`core.scoring.with_quote.score_and_persist_with_wallet`, so
  every paid scoring call decrements the wallet, lands a
  ``model_calls`` audit row, and becomes eligible for the donor-reuse
  short-circuit on Pro users.
* ``_save_scores_batch_impl`` collapses to the lock-cleanup contract
  — persistence already happened inside the wrapper.
* The legacy ``job_listings.is_being_scored`` column is no longer
  read or written from this flow; a follow-up ticket will retire it
  once every replica is on the new code path.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC
import json as _json
import logging
import sys
from textwrap import shorten
import time
from typing import Any
from uuid import UUID

from sqlalchemy import text
from tenacity import retry, stop_after_attempt, wait_fixed

from core.cache import proc_metrics
from core.config import (
    _default_user_id,
    get_candidate_profile,  # noqa: F401  # legacy fallback inside helpers
    get_candidate_profile_for_user,
    get_settings,  # noqa: F401  # legacy fallback inside helpers
    get_settings_for_user,
)
from core.db.engine import get_session
from core.db.models import JobListing  # noqa: F401 (ORM side-effects)
from core.llm.backends.openrouter import OpenRouterBackend
from core.llm.free_pool.runtime import get_free_chain
from core.scoring.engine import JobScorer
from core.scoring.formulas import apply_scoring_formula
from core.scoring.per_user import ScorePayload
from core.scoring.with_quote import (
    ScoringWithQuoteError,
    score_and_persist_with_wallet,
)

logger = logging.getLogger(__name__)


def get_run_logger() -> logging.Logger:
    """Return the flow logger.

    Post-MT-650 (Prefect rip): ``get_run_logger`` is a thin shim over
    :func:`logging.getLogger`. The Prefect runtime was never wired (no
    Prefect Server, no work pool, no ``PREFECT_API_URL``); the decorator
    only delivered retries + structured logging — both replaced by
    ``tenacity`` and stdlib ``logging`` respectively. The shim keeps the
    call sites (and the existing test fixtures that monkeypatch this
    name) working without churn.
    """
    return logging.getLogger("hireex.flow.score")


# T-505: proc name used when writing metrics. The scoring flow is always
# spawned under the ``score`` proc — keep the key in lock-step with
# ``ProcManager`` / ``/procs/{name}/metrics``.
_PROC_NAME = "score"


@asynccontextmanager
async def timeout_context(timeout_seconds: int):
    """Context manager for handling timeouts gracefully."""
    try:
        async with asyncio.timeout(timeout_seconds):
            yield
    except TimeoutError:
        logger.exception("Operation timed out after %s seconds", timeout_seconds)
        raise


# ---------- MT-550: per-flow identity + thunk helpers ---------- #


async def _user_is_admin(user_id: str) -> bool:
    """Return ``True`` when ``user_id`` resolves to a control-persona admin.

    MT-806: ``admin@hireex.ai`` (and any other ``is_admin = TRUE`` /
    ``is_ultra_admin = TRUE`` row) is a process-control persona, not a
    tenant. Their queue must NEVER receive LLM scoring — they have no
    candidate profile we should match jobs against, and burning tokens
    against the bootstrap admin's profile was a per-tick waste.

    Resolves both UUID-shaped and email-shaped ``user_id`` to keep
    parity with :func:`_resolve_user_uuid_and_plan`. DB blip returns
    ``False`` (fail-open: better to score one extra cycle than to lock
    a real user out because Postgres burped).

    Args:
        user_id: Email- or UUID-shaped tenant identifier.

    Returns:
        ``True`` when the row carries ``is_admin = TRUE`` OR
        ``is_ultra_admin = TRUE``; ``False`` otherwise (including
        unresolved rows and DB blips).
    """
    looks_like_uuid = True
    try:
        UUID(str(user_id))
    except (TypeError, ValueError):
        looks_like_uuid = False
    try:
        async with get_session() as session:
            if looks_like_uuid:
                stmt = text(
                    "SELECT is_admin, is_ultra_admin FROM users "
                    "WHERE id = CAST(:uid AS uuid) LIMIT 1",
                )
                result = await session.execute(stmt, {"uid": str(user_id)})
            else:
                stmt = text(
                    "SELECT is_admin, is_ultra_admin FROM users "
                    "WHERE email = :email LIMIT 1",
                )
                result = await session.execute(stmt, {"email": str(user_id)})
            row = result.first()
    except Exception:
        logger.warning(
            "flows.score.admin_check_failed user_id=%r — assuming non-admin",
            user_id,
        )
        return False
    if row is None:
        return False
    return bool(row[0]) or bool(row[1])


async def _resolve_user_uuid_and_plan(
    user_id: str,
    run_logger: Any,
) -> tuple[UUID, str, bool, bool]:
    """Look up ``users.id`` + ``users.plan`` + admin/BYOK flags.

    The wallet wrapper requires a ``UUID`` user_id and a plan slug to
    gate Free × paid + the donor reuse short-circuit. MT-803-followup
    additionally needs ``has_byok`` and ``is_admin`` so
    :func:`core.scoring.per_user.reuse_policy` can collapse the
    plan + BYOK + admin triple into the canonical
    ``(allow_reuse, shadow_rate)`` decision.

    All four values are fixed for a given user during a single flow
    run, so the lookup happens once at flow entry and threads through
    every per-job wrapper invocation.

    Args:
        user_id: Email-shaped or UUID-shaped tenant identifier from the
            flow's public signature.
        run_logger: Run logger; used to surface a structured warning
            when the user can't be resolved (a Free synthetic fallback
            is the safest behaviour — the wrapper will gate against
            paid models on its own).

    Returns:
        ``(user_uuid, plan, has_byok, is_admin)`` — ``has_byok`` is
        ``True`` when the user holds a non-empty
        ``user_settings.openrouter_api_key``; ``is_admin`` is ``True``
        when ``users.is_admin`` OR ``users.is_ultra_admin`` is set.
        Falls back to a synthetic UUID + ``free`` plan +
        ``has_byok=False`` + ``is_admin=False`` when the row can't be
        resolved.
    """
    # Decide which lookup column to use based on whether the input
    # parses as a UUID (legacy email-shaped fallbacks land on the email
    # branch). Splitting the path keeps Postgres from raising on
    # ``CAST('alice@example.com' AS uuid)`` for legacy callers.
    looks_like_uuid = True
    try:
        UUID(str(user_id))
    except (TypeError, ValueError):
        looks_like_uuid = False

    row = None
    try:
        async with get_session() as session:
            # MT-803-followup: pull plan + admin flags from ``users`` and
            # BYOK presence from ``user_settings`` in one round-trip.
            # ``LEFT JOIN`` because ``user_settings`` only has rows for
            # users who hit /settings; missing → no BYOK.
            if looks_like_uuid:
                result = await session.execute(
                    text(
                        "SELECT u.id, u.plan, "
                        "       COALESCE(u.is_admin, FALSE), "
                        "       COALESCE(u.is_ultra_admin, FALSE), "
                        "       (us.openrouter_api_key IS NOT NULL "
                        "        AND us.openrouter_api_key <> '') "
                        "  FROM users u "
                        "  LEFT JOIN user_settings us "
                        "    ON us.user_id = u.id "
                        " WHERE u.id = CAST(:uid AS uuid) "
                        " LIMIT 1",
                    ),
                    {"uid": user_id},
                )
            else:
                result = await session.execute(
                    text(
                        "SELECT u.id, u.plan, "
                        "       COALESCE(u.is_admin, FALSE), "
                        "       COALESCE(u.is_ultra_admin, FALSE), "
                        "       (us.openrouter_api_key IS NOT NULL "
                        "        AND us.openrouter_api_key <> '') "
                        "  FROM users u "
                        "  LEFT JOIN user_settings us "
                        "    ON us.user_id = u.id "
                        " WHERE u.email = :email "
                        " LIMIT 1",
                    ),
                    {"email": user_id},
                )
            row = result.first()
    except Exception:
        logger.exception(
            "flows.score.user_lookup_failed user_id=%r — defaulting to free plan",
            user_id,
        )
        row = None

    if row is None:
        run_logger.warning(
            "flows.score.user_unresolved user_id=%r — wallet wrapper "
            "will gate on the synthetic UUID; expect Free × paid to "
            "raise PlanGated",
            user_id,
        )
        # Synthesise a deterministic UUID from the user_id so the
        # downstream queries don't NULL-fail. The wallet wrapper raises
        # PlanGated on any paid model for this synthetic row.
        from uuid import NAMESPACE_DNS, uuid5

        return uuid5(NAMESPACE_DNS, str(user_id)), "free", False, False

    user_uuid = row[0] if isinstance(row[0], UUID) else UUID(str(row[0]))
    plan = str(row[1] or "free")
    is_admin = bool(row[2]) or bool(row[3])
    has_byok = bool(row[4])
    return user_uuid, plan, has_byok, is_admin


def _block_free_plan_paid_fallback(
    backend: OpenRouterBackend,
    run_logger: logging.Logger,
    *,
    user_id: str,
) -> None:
    """Pin ``backend._fallback`` to ``backend._default`` when fallback is paid.

    MT-895: pre-fix the OpenRouter backend's tier-walker treats
    ``httpx.HTTPStatusError`` (including 429 rate-limit responses) as a
    free-fall-through trigger; a rate-limited free model would silently
    roll over to ``model_fallback``. When that fallback is paid
    (operator env override, stale ``user_settings`` row, or the dynamic
    free pool returned empty so ``flows.score.score_jobs`` constructed
    the backend with user-settings defaults), a single 429 burned the
    master OR key on a paid model the user never paid for.
    Re-pinning ``model_fallback`` to ``model_default`` collapses the
    walk to a same-tier retry. When that exhausts, the backend raises
    ``AllTiersExhausted`` / ``ScoringWithQuoteError`` — surfaced as a
    502, never an unattributed paid wire call.
    Pricing predicates are imported lazily so non-billing call sites
    keep their import graph small.
    Failure modes are fail-closed: an unknown catalog slug, a pricing
    lookup that raises, or any other unexpected condition pins
    ``model_fallback`` to ``model_default`` rather than risking the
    paid-escalation path.
    Args:
        backend: live :class:`OpenRouterBackend` whose ``_fallback`` we
            mutate. Read of ``_default`` / ``_fallback`` is a public-
            enough seam (set in the constructor and used by
            :meth:`OpenRouterBackend.complete`); we DO NOT touch the
            backend's tenacity retry loop or any other internal.
        run_logger: flow run logger; the WARNING line is grep-able for
            the operator runbook.
        user_id: actor identifier — included in the WARNING so a single
            misconfigured tenant can be triaged without a sweep.
    """
    try:
        from core.billing.pricing import PricingError, is_free

        try:
            fallback_is_free = is_free(backend._fallback)
        except PricingError:
            # Unknown slug — treat as paid. The catalog gates real
            # money, so an unknown model is a bigger red flag than a
            # missing free pool entry; fail closed.
            fallback_is_free = False
    except Exception:
        # Pricing lookup must never crash the flow; fail closed by
        # pinning fallback = default if the catalog import itself
        # raises (rare, but a misconfigured deploy could hit it).
        run_logger.exception(
            "flows.score.free_plan_fallback_check_failed user_id=%r",
            user_id,
        )
        backend._fallback = backend._default
        return

    if not fallback_is_free:
        run_logger.warning(
            "flows.score.free_plan_paid_fallback_blocked "
            "user_id=%r resolved_fallback=%r — pinning model_fallback "
            "to model_default to prevent a rate-limit-driven free→paid "
            "escalation (MT-895).",
            user_id,
            backend._fallback,
        )
        backend._fallback = backend._default


def _posting_age_days(job: dict) -> float | None:
    """Days since the role was posted, or ``None`` for sources without a date.

    The job dict comes off ``_get_unscored_jobs_impl`` /
    ``_get_jobs_by_ids_impl`` which both project ``posting_date`` from
    ``job_listings``. Sources that don't publish a posting_date (some
    JobSpy / RSS rows) leave the column NULL — we return ``None`` so
    the formula stays age-blind for those rows, matching the SQL
    overlay's "bonus = 0 when NULL" rule.

    MT-916: a copy-paste rebase landed two byte-identical definitions in
    this module; Python silently picked the second one and the first
    was dead code. The duplicate is now deleted — the next staleness
    formula tweak edits a single source of truth.
    """
    posting_date = job.get("posting_date")
    if posting_date is None:
        return None
    try:
        from datetime import datetime

        if isinstance(posting_date, str):
            # Tolerate ISO-8601 with or without TZ; default to UTC.
            posting_date = datetime.fromisoformat(
                posting_date.replace("Z", "+00:00"),
            )
        if posting_date.tzinfo is None:
            posting_date = posting_date.replace(tzinfo=UTC)
        delta = datetime.now(UTC) - posting_date
        return max(0.0, delta.total_seconds() / 86400.0)
    except (TypeError, ValueError):
        return None


def _make_llm_thunk(
    scorer: JobScorer,
    job: dict,
    profile: Any,
) -> Any:
    """Build a zero-arg awaitable that runs ``scorer.score(job, profile)``.

    The wallet wrapper expects ``Callable[[], Awaitable[ScorePayload]]``;
    ``scorer.score`` returns the LLM ``JobScore`` schema. The thunk
    converts the latter into :class:`ScorePayload` so the wrapper's
    persistence path can stamp the canonical column shape.

    Staleness fix (2026-04-30): the unified-score formula now accepts
    ``posting_age_days`` so the persisted column bakes in the same
    decay that the read-path freshness overlay applies. Computed here
    once per scoring tick from ``job["posting_date"]``.

    Returns:
        A coroutine factory the wallet wrapper invokes inside its
        transaction; raising bubbles up as the wrapper's
        ``ScoringWithQuoteError``.
    """

    posting_age = _posting_age_days(job)

    async def _run() -> ScorePayload:
        score = await scorer.score(job, profile)
        raw = score.model_dump()
        processed = apply_scoring_formula(raw, posting_age_days=posting_age)
        return ScorePayload(
            match_score=processed.get("match_score"),
            penalty_score=processed.get("penalty_score"),
            risk_score=processed.get("risk_score"),
            friction_score=processed.get("friction_score"),
            unified_score=processed.get("unified_score"),
            role_fit=processed.get("role_fit"),
            stack_match=processed.get("stack_match"),
            ai_depth=processed.get("ai_depth"),
            salary_potential=processed.get("salary_potential"),
            growth=processed.get("growth"),
            ai_model_reasoning=processed.get("reasoning") or score.reasoning,
            tailoring_hint=processed.get("tailoring_hint") or score.tailoring_hint,
            # MT-311 / MT-317 / MT-318 — drawer payload. The persistence
            # layer coerces the dict shape; we pass through untouched
            # so the upsert wrapper sees the LLM output verbatim.
            reasoning_summary=getattr(score, "reasoning_summary", None),
            match_evidence=(
                score.match_evidence.model_dump()
                if getattr(score, "match_evidence", None) is not None
                else None
            ),
            dealbreaker_reason=getattr(score, "dealbreaker_reason", None),
            # Staleness fix (2026-04-30) — pin the age snapshot so
            # the persisted ``unified_score``'s decay is auditable.
            posting_age_days_at_score=processed.get(
                "posting_age_days_at_score",
            ),
        )

    return _run


# ---------- DB helpers (unchanged from pre-T220) ---------- #


@retry(stop=stop_after_attempt(4), wait=wait_fixed(15), reraise=True)
async def get_unscored_jobs(
    user_id: str,
    limit: int = 10,
    min_score: float = 0.0,
    *,
    rescore_all: bool = False,
) -> list[dict]:
    """Select rows that ``user_id`` has not yet scored (MT-04)."""
    return await _get_unscored_jobs_impl(
        user_id,
        limit,
        min_score,
        rescore_all=rescore_all,
    )


@retry(stop=stop_after_attempt(3), wait=wait_fixed(10), reraise=True)
async def get_jobs_by_ids(ids: list[int]) -> list[dict]:
    """Fetch a fixed set of rows for targeted rescoring (e.g. from the API).

    Unlike :func:`get_unscored_jobs`, this does not filter on ``match_score``
    nor touch ``is_being_scored``; the caller explicitly asked for these rows.
    """
    return await _get_jobs_by_ids_impl(ids)


async def _get_jobs_by_ids_impl(ids: list[int]) -> list[dict]:
    """Load the requested rows and return the dict shape expected downstream."""
    if not ids:
        return []

    run_logger = get_run_logger()
    try:
        async with timeout_context(60), get_session() as session:
            await session.execute(text("SET LOCAL statement_timeout = '30s'"))
            result = await session.execute(
                text(
                    """
                    SELECT id, role_title, company_title, role_location,
                           role_description, external_id, source, posting_date
                      FROM job_listings
                     WHERE id = ANY(:ids)
                    """,
                ),
                {"ids": ids},
            )
            rows = result.mappings().all()
            jobs = [
                {
                    "id": int(r["id"]),
                    "role_title": r["role_title"],
                    "company_title": r["company_title"],
                    "role_location": r["role_location"],
                    "role_description": r["role_description"],
                    "external_id": r["external_id"],
                    "source": r["source"],
                    "posting_date": r["posting_date"],
                }
                for r in rows
            ]
            run_logger.info(
                f"Targeted rescore: loaded {len(jobs)} job(s) of {len(ids)} requested"
            )
            return jobs
    except (TimeoutError, Exception) as exc:
        run_logger.exception(f"get_jobs_by_ids failed for {ids}: {exc}")
        return []


async def _get_unscored_jobs_impl(
    user_id: str,
    limit: int = 10,
    min_score: float = 0.0,
    *,
    rescore_all: bool = False,
) -> list[dict]:
    """Select unscored jobs for ``user_id`` and atomically claim them (MT-556).

    Selection key:

    * LEFT JOIN ``job_scores`` keyed on ``(jl.id, :user_id)``.
    * Eligible when ``js.id IS NULL`` (first scoring of this JD by this
      user) OR ``js.is_in_flight = false`` AND
      ``js.profile_revision < users.profile_revision`` (rescoring after
      a profile edit). The ``is_in_flight = false`` predicate is the
      per-user mutex.
    * The legacy cross-tenant ``jl.is_being_scored`` flag is no longer
      consulted — MT-556 retires it.

    Claim:

    * For every selected row, INSERT a placeholder ``job_scores`` row
      with ``is_in_flight = true``, ``in_flight_started_at = NOW()``.
    * ``ON CONFLICT (user_id, job_id) DO UPDATE`` flips the existing
      placeholder/stale row's flag back to ``true`` and stamps the
      timestamp so the sweeper can recognise this batch's claim.
    * Rows whose claim conflicts with another concurrent worker (the
      placeholder was raced) drop out via the
      ``WHERE js.is_in_flight = false`` guard on the UPSERT — racing
      workers process disjoint slices and the throughput penalty is
      eliminated.

    The 15-min stale-claim sweep used to live in this CTE (MT-129's
    bumped threshold against ``job_listings``). It now lives in
    :mod:`core.maintenance.score_locks` and runs out-of-band so the
    selection path stays a pure read + INSERT.

    Args:
        user_id: UUID-shaped tenant identifier; threaded through to the
            ``LEFT JOIN job_scores`` predicate.
        limit: Page size for one selection cycle.
        min_score: Reserved for future per-user min-score gating; kept on
            the signature for call-site compatibility with pre-MT-04 code.
        rescore_all: If ``True``, log a warning and treat as a no-op for the
            user-scoped pipeline (there is no global score state to wipe).
            Targeted rescoring goes through ``POST /score/rescore`` instead.

    Returns:
        List of job-row dicts ready to feed :class:`JobScorer.score`.
    """
    run_logger = get_run_logger()
    if rescore_all:
        run_logger.warning(
            "--rescore-all is a no-op in user-scoped mode (MT-04); "
            "use POST /score/rescore for targeted rescoring",
        )
    _ = min_score  # reserved for future per-user threshold gating

    try:
        async with timeout_context(150), get_session() as session:
            # MT-915: stamp the ACTUAL user's UUID rather than admin
            # bypass. Pre-fix the worker relied on
            # ``app_user_login BYPASSRLS`` + admin session var — both
            # latent footguns (the role flag was manually applied, and
            # any future migration tightening the admin branch silently
            # blocks the worker). Stamping the user's own UUID makes
            # RLS the honest second guard the MT-24 promise asks for.
            from core.db.rls import set_session_user

            await set_session_user(session, user_id, is_admin=False)
            await session.execute(text("SET LOCAL statement_timeout = '180s'"))
            await session.execute(text("SET LOCAL lock_timeout = '30s'"))

            # MT-556 selection: LEFT JOIN job_scores keyed on
            # (jl.id, :user_id). Eligible when:
            #   - no row yet (first scoring) — js.id IS NULL, OR
            #   - row exists, NOT in flight, profile_revision lags
            #     user's current revision (MT-124 reuse rescore).
            #
            # The atomic "claim" step inserts a placeholder row with
            # is_in_flight=true (or flips an existing not-in-flight
            # row's flag back to true) — keyed on (user_id, job_id),
            # so two tenants scoring the same JD never collide on
            # the lock. The shared ``job_listings`` corpus row is
            # untouched.
            result = await session.execute(
                text(
                    """
                        WITH me AS (
                            -- MT-584: cast bind ONCE here so the planner
                            -- treats :user_id as ``uuid`` for the rest
                            -- of the CTE chain.
                            SELECT id, profile_revision
                              FROM users
                             WHERE id = CAST(:user_id AS uuid)
                             LIMIT 1
                        ),
                        selected_jobs AS (
                            SELECT jl.id, jl.role_title, jl.company_title,
                                   jl.role_location, jl.role_description,
                                   jl.external_id, jl.source, jl.posting_date,
                                   jl.work_type
                              FROM job_listings jl
                              LEFT JOIN job_scores js
                                ON js.job_id = jl.id
                               AND js.user_id = CAST(:user_id AS uuid)
                             WHERE (
                                     -- Never scored by this user yet.
                                     js.id IS NULL
                                     OR (
                                         -- Existing row is NOT held by
                                         -- another worker.
                                         js.is_in_flight = false
                                         AND (
                                             -- Re-pick stranded placeholder
                                             -- (sweeper released a dead
                                             -- worker's claim before any
                                             -- real score landed).
                                             js.score_origin = 'pending'
                                             -- Re-pick on profile revision
                                             -- bump (MT-124 invalidation).
                                             OR js.profile_revision <
                                                COALESCE(
                                                  (SELECT profile_revision FROM me),
                                                  1
                                                )
                                         )
                                     )
                                   )
                               AND jl.role_description IS NOT NULL
                               -- MT-803: skip rows MT-802's verify-jobs
                               -- sweep flipped to is_archived=true
                               -- (closed / 404 / dead listings). The
                               -- composite index
                               -- ``idx_job_listings_archived_posted`` on
                               -- ``(is_archived, posting_date DESC)``
                               -- (migration 2026_04_22_0004) keeps the
                               -- filtered scan index-friendly.
                               AND jl.is_archived = false
                             ORDER BY jl.posting_date DESC NULLS LAST,
                                      jl.collection_date DESC,
                                      jl.id DESC
                             LIMIT :limit
                             FOR UPDATE OF jl SKIP LOCKED
                        ),
                        claimed AS (
                            INSERT INTO job_scores (
                                user_id, job_id,
                                is_in_flight, in_flight_started_at,
                                profile_revision,
                                created_at, updated_at,
                                score_origin
                            )
                            SELECT
                                CAST(:user_id AS uuid),
                                sj.id,
                                true,
                                NOW(),
                                COALESCE(
                                  (SELECT profile_revision FROM me), 1
                                ),
                                NOW(),
                                NOW(),
                                'pending'
                              FROM selected_jobs sj
                            ON CONFLICT (user_id, job_id) DO UPDATE
                              SET is_in_flight = true,
                                  in_flight_started_at = NOW(),
                                  updated_at = NOW()
                              -- Only flip if the existing row is NOT
                              -- already in-flight; otherwise a sibling
                              -- worker already owns this claim.
                              WHERE job_scores.is_in_flight = false
                            RETURNING job_id
                        )
                        SELECT sj.id::text AS data1, sj.role_title AS data2,
                               sj.company_title AS data3,
                               sj.role_location AS data4,
                               sj.role_description AS data5,
                               sj.external_id AS data6,
                               sj.source AS data7,
                               sj.posting_date::text AS data8
                          FROM selected_jobs sj
                          JOIN claimed c ON c.job_id = sj.id
                        """,
                ),
                {"limit": limit, "user_id": user_id},
            )

            rows = result.fetchall()
            jobs: list[dict] = [
                {
                    "id": int(row.data1),
                    "role_title": row.data2,
                    "company_title": row.data3,
                    "role_location": row.data4,
                    "role_description": row.data5,
                    "external_id": row.data6,
                    "source": row.data7,
                    "posting_date": row.data8,
                }
                for row in rows
            ]

            await session.commit()
            run_logger.info(
                "Queued %d jobs for scoring (user_id=%r).",
                len(jobs),
                user_id,
            )
            return jobs
    except TimeoutError:
        run_logger.exception("Database operation timed out in get_unscored_jobs")
        return []
    except Exception as e:
        run_logger.exception(f"Database error in get_unscored_jobs: {e}")
        return []


@retry(stop=stop_after_attempt(4), wait=wait_fixed(10), reraise=True)
async def save_scores_batch(
    successful_job_ids: list[int],
    failed_job_ids: list[int],
    *,
    user_id: str,
) -> tuple[int, int]:
    """Release the per-(user, job) ``is_in_flight`` claims after a batch.

    Persistence happens inside :func:`_score_one` via
    :func:`score_and_persist_with_wallet`; this helper only flips the
    mutex back to ``false`` so the next selection cycle can re-pick
    rows the wrapper failed to upsert (network errors, timeouts,
    insufficient funds).
    """
    return await _save_scores_batch_impl(
        successful_job_ids,
        failed_job_ids,
        user_id=user_id,
    )


async def _save_scores_batch_impl(
    successful_job_ids: list[int],
    failed_job_ids: list[int],
    *,
    user_id: str,
) -> tuple[int, int]:
    """Clear ``job_scores.is_in_flight`` for ``(user_id, job_id)`` pairs (MT-556).

    The wallet-aware wrapper :func:`score_and_persist_with_wallet`
    persists the score columns inside its own transaction; the only
    bookkeeping left is flipping the per-user mutex back to ``false``
    so the row falls out of the in-flight set. The shared
    ``job_listings.is_being_scored`` boolean is no longer touched.

    Args:
        successful_job_ids: ``job_id`` ints whose scoring already
            committed. The mutex on ``job_scores`` should be released
            so a future profile-revision rescore can re-pick them.
        failed_job_ids: ``job_id`` ints whose ``_score_one`` raised;
            release the mutex so the next selection cycle re-claims.
        user_id: UUID-shaped tenant identifier — scopes the UPDATE to
            this user's rows only (multi-tenant safety).

    Returns:
        ``(released_success, released_failed)`` — symmetric with the
        pre-MT-04 contract so the flow's bookkeeping does not change.
    """
    run_logger = get_run_logger()
    released_success = 0
    released_failed = 0

    all_ids = [*successful_job_ids, *failed_job_ids]
    if not all_ids:
        return 0, 0

    try:
        async with timeout_context(90), get_session() as session:
            # MT-915: stamp the per-user identity — see
            # _get_unscored_jobs_impl rationale. The bulk UPDATE is
            # already scoped to ``WHERE user_id = :uid``; under RLS
            # this becomes "row's user_id = stamped session var", a
            # tautology when the app filter is correct and a deny
            # otherwise (defence-in-depth).
            from core.db.rls import set_session_user

            await set_session_user(session, user_id, is_admin=False)
            await session.execute(text("SET LOCAL statement_timeout = '60s'"))
            await session.execute(text("SET LOCAL lock_timeout = '15s'"))
            await session.execute(
                text(
                    """
                    UPDATE job_scores
                       SET is_in_flight = false,
                           in_flight_started_at = NULL,
                           updated_at = NOW()
                     WHERE user_id = CAST(:uid AS uuid)
                       AND job_id = ANY(:job_ids)
                       AND is_in_flight = true
                    """,
                ),
                {"uid": user_id, "job_ids": all_ids},
            )
            await session.commit()
            released_success = len(successful_job_ids)
            released_failed = len(failed_job_ids)
            run_logger.info(
                "Released %d in-flight claims (%d success, %d failed) for user_id=%r",
                released_success + released_failed,
                released_success,
                released_failed,
                user_id,
            )
    except (TimeoutError, Exception) as exc:
        run_logger.exception(f"Bulk in-flight release failed: {exc}")

    return released_success, released_failed


@retry(stop=stop_after_attempt(3), wait=wait_fixed(0), reraise=True)
async def delete_jobs_by_ids(job_ids: list[int], threshold: float) -> int:
    """Delete job rows whose match_score is below ``threshold``."""
    run_logger = get_run_logger()
    if not job_ids:
        return 0

    try:
        async with timeout_context(60), get_session() as session:
            await session.execute(text("SET LOCAL statement_timeout = '30s'"))
            await session.execute(text("SET LOCAL lock_timeout = '10s'"))
            await session.execute(
                text("DELETE FROM job_listings WHERE id = ANY(:job_ids)"),
                {"job_ids": job_ids},
            )
            await session.commit()
            run_logger.info(
                f"Deleted {len(job_ids)} low-scored jobs (match_score < {threshold})",
            )
            return len(job_ids)
    except (TimeoutError, Exception) as exc:
        run_logger.exception(
            f"Failed to delete {len(job_ids)} low-scored jobs (< {threshold}): {exc}",
        )
        try:
            async with get_session() as session:
                await session.execute(
                    text(
                        "UPDATE job_listings SET is_being_scored = false, updated_at = NOW() "
                        "WHERE id = ANY(:job_ids)",
                    ),
                    {"job_ids": job_ids},
                )
                await session.commit()
        except Exception as unlock_exc:
            run_logger.warning(
                "Unlock rollback also failed for %d jobs: %s",
                len(job_ids),
                unlock_exc,
            )
        return 0


# ---------- flow entry point ---------- #


async def score_jobs(
    batch_size: int | None = None,
    min_score: float = 0.0,
    *,
    ids: list[int] | None = None,
    model_override: str | None = None,
    max_concurrent: int | None = None,
    one_pass: bool = False,
    sleep_interval: int = 30,
    use_resilience: bool = False,  # T210: resilience stack removed; kept for call-site compat
    delete_below_match: float | None = None,
    debug: bool = False,
    rescore_all: bool = False,
    user_id: str | None = None,
) -> dict[str, int]:
    """Scoring flow: select unscored jobs, fan out via semaphore, bulk-save.

    MT-04: scoring is per-user end-to-end. ``user_id`` resolves the
    candidate profile via :func:`get_candidate_profile_for_user`, drives
    the ``LEFT JOIN job_scores`` selection, and is the conflict key on
    every ``job_scores`` upsert. ``None`` falls back to
    :func:`_default_user_id` (admin email from ``AuthSettings``) so legacy
    call sites keep working until they are threaded.

    When ``ids`` is provided, the flow short-circuits the unscored-queue
    scan and rescoring is restricted to exactly those rows — used by the
    API ``/rescore`` endpoint. ``model_override`` is reserved for a
    future per-request model pin; recorded in the log so the call site
    is not silently dropped.

    ``delete_below_match`` is preserved on the signature for call-site
    compatibility but in user-scope mode it warns and skips deletion —
    deleting a shared ``job_listings`` row because *one* user scored it
    low would corrupt every other tenant's view.

    MT-806: when the resolved ``user_id`` belongs to a control-persona
    admin (``is_admin = TRUE`` OR ``is_ultra_admin = TRUE``) the flow
    short-circuits with a structured log line and returns the
    ``{scored: 0, failed: 0}`` totals. Admins do not have a personal
    shortlist; scoring jobs against ``admin@hireex.ai``'s synthetic
    profile would burn paid LLM calls against the master OpenRouter key
    and produce noise the operator never reads. The admin still
    triggers ingest + can manage every other user's scoring via the
    /admin/jobs-browser surface, but their own queue is never scored.
    """
    user = user_id or _default_user_id()
    run_logger = get_run_logger()
    if await _user_is_admin(user):
        run_logger.info(
            "flows.score.admin_skip user_id=%r — admins are control "
            "personas, not tenants; skipping LLM scoring against the "
            "admin profile.",
            user,
        )
        return {"scored": 0, "failed": 0}
    settings = get_settings_for_user(user)
    batch_size = batch_size or settings.scoring.batch_size
    max_concurrent = max_concurrent or settings.scoring.concurrent_requests

    if use_resilience:
        run_logger.warning(
            "use_resilience=True ignored: T210 removed the resilience stack "
            "and T220 replaced it with a single OpenRouterBackend retry layer.",
        )

    if model_override:
        # v1 does not rewire the backend model per call; surface the request
        # in logs so callers know it was received but not yet honored.
        run_logger.info(f"model_override={model_override!r} noted (not wired in v1)")

    # MT-550 / MT-803 / reuse-policy: resolve UUID + plan + BYOK + admin
    # flags once per flow run so every per-row call reuses the same
    # identity. The wallet wrapper requires a ``UUID`` user_id and the
    # plan slug; the donor-reuse policy fn additionally consumes BYOK +
    # admin so Pro+BYOK and admin runs go straight to the LLM path.
    # Materialise ``user_uuid_str`` once for every SQL helper below —
    # they bind ``:user_id`` / ``:uid`` into a ``CAST(... AS uuid)``
    # predicate, and pre-fix the flow handed the raw ``user`` (email-
    # shaped for admin) straight through, so Postgres raised
    # ``InvalidTextRepresentation`` on every batch (swallowed by
    # ``_get_unscored_jobs_impl``'s blanket except → 0 rows scored).
    user_uuid, plan, has_byok, is_admin = await _resolve_user_uuid_and_plan(
        user,
        run_logger,
    )
    user_uuid_str = str(user_uuid)
    run_logger.info(
        f"flows.score.backend_user_id_resolved user_id={user!r} "
        f"plan={plan!r} has_byok={has_byok} is_admin={is_admin}",
    )

    # MT-561: thread the resolved actor into the OR backend so the
    # per-user sub-key (L4 cap) applies to every scoring run. Pre-fix
    # the ctor fell through to ``load_user_settings()`` (admin defaults)
    # for every flow-driven score and burned the master key without any
    # per-user attribution.
    #
    # MT-941/2: for free-tier scoring (plan == "free", no BYOK, non-
    # admin), thread the dynamic free pool into both the backend's
    # ``ordered_chain`` AND the ``model_default``/``model_fallback``
    # pair. ``JobScorer.score`` calls :meth:`OpenRouterBackend.complete`
    # which keys on default+fallback (NOT the chain), so we have to
    # rewire those to lift the worker-maintained ranking onto the hot
    # path. Paid users keep the catalog-driven default+fallback so the
    # PAID chain (different slugs from
    # ``core.billing.pricing.py::CATALOG``) is untouched. ``ordered_chain``
    # is set on every plan because :meth:`complete_chain` is also
    # available to scoring callers and should mirror the same dynamic
    # ranking when the plan permits free models.
    free_chain = await get_free_chain()
    is_free_plan = plan == "free" and not has_byok and not is_admin
    if is_free_plan and free_chain:
        backend = OpenRouterBackend(
            settings,
            user_id=user,
            model_default=free_chain[0],
            model_fallback=(free_chain[1] if len(free_chain) > 1 else free_chain[0]),
            ordered_chain=free_chain,
        )
    else:
        backend = OpenRouterBackend(settings, user_id=user)

    # MT-895: free→paid escalation guard. Delegates to the testable
    # helper so the rate-limit invariant has a single source of truth.
    if is_free_plan:
        _block_free_plan_paid_fallback(backend, run_logger, user_id=user)
    run_logger.info(
        f"Scoring flow started | batch_size={batch_size} | max_concurrent={max_concurrent} | "
        f"model_default={backend._default} | "
        f"model_fallback={backend._fallback} | "
        f"targeted_ids={len(ids) if ids else 0} | "
        f"user_id={user!r}",
    )
    scorer = JobScorer(settings, backend)
    profile = get_candidate_profile_for_user(user)
    run_logger.info("Loaded per-user profile for user_id=%r", user)
    scoring_settings = settings.scoring

    # T-505: ensure the metrics hash is zeroed at flow entry. ProcManager
    # already wipes it on /procs/score/action start, but the flow can also
    # be invoked out-of-band (e.g. `python __main__.py score` directly),
    # so we reset defensively — idempotent, best-effort, swallows Redis
    # failures.
    await proc_metrics.reset(_PROC_NAME)
    # Running total of tokens for the derived tokens/sec gauge. Updated
    # after every batch; the ``set_tokens_sample`` writes a (tokens, ts)
    # pair the endpoint uses to compute a 60 s rate.
    session_tokens_total = 0

    targeted = bool(ids)
    totals = {"scored": 0, "failed": 0}
    # MT-575: track every row id we LOCKED in this run so a cancel /
    # crash can release them synchronously instead of waiting up to 15
    # min for the stale-lock CTE. ``save_scores_batch`` clears the lock
    # on rows it persisted; the in-flight set tracks the gap between
    # SELECT-and-lock and save-batch.
    in_flight_locked_ids: set[int] = set()

    # MT-912: actor-scoped pre-flight unlock. The cron sweep runs every
    # 2 min cross-tenant; an actor who just clicked Rescore after a
    # worker death sees their own zombie claims gone synchronously
    # instead of waiting up to one full sweep window.
    try:
        from core.maintenance.score_locks import release_stale_for_user

        async with get_session() as preflight_session:
            from core.db.rls import set_session_user

            await set_session_user(
                preflight_session,
                user_uuid_str,
                is_admin=False,
            )
            await release_stale_for_user(
                preflight_session,
                user_id=user_uuid_str,
            )
            await preflight_session.commit()
    except Exception:
        # Best-effort — the cron sweep is the safety net.
        run_logger.exception("score_flow.preflight_unlock_failed")

    try:
        while True:
            if targeted:
                jobs = await get_jobs_by_ids(ids)  # type: ignore[arg-type]
            else:
                # MT-803: pass UUID-shaped string — the CTE binds
                # ``:user_id`` into ``CAST(:user_id AS uuid)``; an email
                # would raise ``InvalidTextRepresentation``.
                jobs = await get_unscored_jobs(
                    user_uuid_str,
                    limit=batch_size,
                    min_score=min_score,
                    rescore_all=rescore_all,
                )
            for j in jobs:
                jid = j.get("id")
                if isinstance(jid, int):
                    in_flight_locked_ids.add(jid)
            if not jobs:
                run_logger.info("No jobs to score – sleeping.")
                if one_pass or targeted:
                    break
                await asyncio.sleep(sleep_interval)
                continue

            # One compact batch-start line for the proc log viewer. Kept free
            # of colour codes/box-drawing so dark-background monospace stays
            # readable.
            sys.stdout.flush()

            # T-505: batch boundary → bump cycle + fetched counters.
            # ``fetched`` mirrors "rows the worker pulled off the queue",
            # matching the legacy log-parsed semantics so the six stat
            # cards (Fetched/Scored/Duplicates/Off-topic/Failed/Cycles)
            # keep their previous meaning.
            await proc_metrics.incr(_PROC_NAME, "cycles", 1)
            await proc_metrics.incr(_PROC_NAME, "fetched", len(jobs))

            semaphore = asyncio.Semaphore(max_concurrent)

            async def _emit_backend_stats(
                tokens: int,
                retries: int,
                cache_hits: int,
            ) -> None:
                # DRY: both branches of ``_score_one`` call this with the
                # tuple from ``pop_call_stats``. Skips HINCRBY when the
                # delta is zero — atomic but still a round-trip.
                if tokens:
                    await proc_metrics.incr(_PROC_NAME, "tokens_total", tokens)
                if retries:
                    await proc_metrics.incr(_PROC_NAME, "retries", retries)
                if cache_hits:
                    await proc_metrics.incr(_PROC_NAME, "duplicates", cache_hits)

            async def _score_one(job: dict) -> dict[str, Any]:
                """Score one ``job`` via the wallet+donor wrapper (MT-550).

                Builds an ``llm_call`` thunk and routes through
                :func:`score_and_persist_with_wallet`. The wrapper:
                  * checks ``find_donor`` for a Pro user with shadow-off
                    audit-clean reuse — copies the donor row instead of
                    paying for the LLM;
                  * otherwise runs the thunk, persists the score, and
                    decrements the wallet (free models: zero charge).
                Persistence happens inside the wrapper's session, so this
                closure no longer returns a payload-shaped dict for
                downstream upsert — only ``job_id`` + ``success`` flag.
                """
                nonlocal session_tokens_total
                job_id = job.get("id")
                async with semaphore:
                    t0 = time.perf_counter()
                    try:
                        async with get_session() as session:
                            # MT-915: stamp the ACTUAL user's UUID (not
                            # admin bypass). Wallet's
                            # ``SELECT FOR UPDATE FROM users WHERE id = :uid``
                            # passes the MT-910 self-row policy; the
                            # ``job_scores`` upsert keys off ``user_id``
                            # which matches the stamped session var
                            # exactly. This is the second guard the
                            # MT-24 promise asks for — RLS now honestly
                            # gates cross-tenant writes on this hot path.
                            from core.db.rls import set_session_user

                            await set_session_user(
                                session,
                                user_uuid_str,
                                is_admin=False,
                            )
                            # MT-892: thread the OpenRouter generation id +
                            # per-call token split out of the backend so
                            # the wallet wrapper can call
                            # ``fetch_generation_cost`` and write the
                            # authoritative per-call USD-cents into
                            # ``model_calls.cost_cents_actual``. Pre-MT-892
                            # the wrapper saw ``extract_meta=None`` here
                            # and fell back to the catalog rack rate
                            # (~0.45¢ for Sonnet) regardless of prompt
                            # size — a 5-50× under-attribution vs the OR
                            # ledger. The lambda captures ``backend`` from
                            # the enclosing closure and pops the
                            # per-asyncio-Task ``ContextVar`` populated
                            # inside ``_call`` after the LLM HTTP-200
                            # parses cleanly.
                            (
                                payload,
                                origin,
                                _receipt,
                            ) = await score_and_persist_with_wallet(
                                session,
                                user_id=user_uuid,
                                job_id=int(job_id),
                                plan=plan,
                                threshold=scoring_settings.user_sim_threshold,
                                shadow=scoring_settings.user_sim_shadow,
                                model=backend._default,
                                llm_call=_make_llm_thunk(
                                    scorer,
                                    job,
                                    profile,
                                ),
                                extract_meta=lambda _payload: (
                                    backend.pop_last_call_meta()
                                ),
                                min_audit_rows=(
                                    scoring_settings.user_sim_min_audit_rows
                                ),
                                max_disagreement=(
                                    scoring_settings.user_sim_max_disagreement
                                ),
                                has_byok=has_byok,
                                is_admin=is_admin,
                            )
                            await session.commit()

                        # Staleness fix (2026-04-30): re-derive the
                        # processed dict with the same posting_age_days
                        # used by the persistence thunk so the metric +
                        # log payload matches the column we just wrote.
                        raw = payload.model_dump()
                        processed = apply_scoring_formula(
                            raw,
                            posting_age_days=_posting_age_days(job),
                        )
                        processed.update(
                            {
                                "job_id": job_id,
                                "role_title": job.get("role_title"),
                                "company_title": job.get("company_title"),
                                "reasoning": payload.ai_model_reasoning,
                                "tailoring_hint": payload.tailoring_hint,
                                "success": True,
                                "score_origin": origin,
                            }
                        )
                        _log_success(run_logger, job, processed, debug)
                        _emit_score(job, processed)
                        tokens, retries, cache_hits = backend.pop_call_stats()
                        session_tokens_total += tokens
                        await proc_metrics.incr(_PROC_NAME, "scored", 1)
                        await _emit_backend_stats(tokens, retries, cache_hits)
                        latency_ms = int((time.perf_counter() - t0) * 1000)
                        await proc_metrics.push_latency(_PROC_NAME, latency_ms)
                        return {
                            "job_id": job_id,
                            "success": True,
                            "match_score": processed.get("match_score"),
                            "score_origin": origin,
                        }
                    except ScoringWithQuoteError as exc:
                        # The wrapper already attributed the error +
                        # rolled back any taster increment; surface the
                        # underlying cause for the proc log.
                        cause = exc.__cause__ or exc
                        error_msg = f"{cause.__class__.__name__}: {cause}"
                        logger.exception("Error scoring job %s: %s", job_id, cause)
                        _log_failure(run_logger, job, error_msg, debug)
                        _emit_score_failure(job, error_msg)
                        tokens, retries, cache_hits = backend.pop_call_stats()
                        session_tokens_total += tokens
                        await proc_metrics.incr(_PROC_NAME, "failed", 1)
                        await proc_metrics.incr(_PROC_NAME, "errors", 1)
                        await _emit_backend_stats(tokens, retries, cache_hits)
                        latency_ms = int((time.perf_counter() - t0) * 1000)
                        await proc_metrics.push_latency(_PROC_NAME, latency_ms)
                        return {
                            "job_id": job_id,
                            "success": False,
                            "error": error_msg,
                        }
                    except Exception as exc:
                        # Anything outside the LLM path (insufficient
                        # funds, plan-gated, donor-load failure) bubbles
                        # here. Treat as a failed row so the per-user
                        # mutex gets released on the next save batch.
                        error_msg = f"{exc.__class__.__name__}: {exc}"
                        logger.exception("Error scoring job %s: %s", job_id, exc)
                        _log_failure(run_logger, job, error_msg, debug)
                        _emit_score_failure(job, error_msg)
                        tokens, retries, cache_hits = backend.pop_call_stats()
                        session_tokens_total += tokens
                        await proc_metrics.incr(_PROC_NAME, "failed", 1)
                        await proc_metrics.incr(_PROC_NAME, "errors", 1)
                        await _emit_backend_stats(tokens, retries, cache_hits)
                        latency_ms = int((time.perf_counter() - t0) * 1000)
                        await proc_metrics.push_latency(_PROC_NAME, latency_ms)
                        return {
                            "job_id": job_id,
                            "success": False,
                            "error": error_msg,
                        }

            # MT-918: return_exceptions=True prevents gather from
            # cancelling sibling coroutines when one raises — cancelled
            # siblings would never reach the bookkeeping path and would
            # stay is_in_flight=TRUE for the full 15-min sweep window.
            results = await asyncio.gather(
                *[_score_one(j) for j in jobs],
                return_exceptions=True,
            )

            successful_job_ids: list[int] = []
            failed_job_ids: list[int] = []
            low_score_job_ids: list[int] = []

            for job, res in zip(jobs, results):
                if isinstance(res, BaseException):
                    # Cancelled or unexpected raise — route to failed so
                    # save_scores_batch unlocks the is_in_flight claim.
                    jid = job.get("id")
                    if isinstance(jid, int):
                        logger.warning(
                            "score_one cancelled/raised job_id=%s: %r",
                            jid,
                            res,
                        )
                        failed_job_ids.append(jid)
                    continue
                job_id = res.get("job_id")
                if not job_id:
                    continue
                if res.get("success") and "error" not in res:
                    if (
                        delete_below_match is not None
                        and res.get("match_score") is not None
                        and float(res.get("match_score", 0)) < float(delete_below_match)
                    ):
                        low_score_job_ids.append(int(job_id))
                    else:
                        successful_job_ids.append(int(job_id))
                else:
                    failed_job_ids.append(int(job_id))

            if delete_below_match is not None and low_score_job_ids:
                # MT-04: in user-scope mode, deleting a shared
                # ``job_listings`` row because *one* user scored it low
                # would corrupt every other tenant's view. Warn the
                # operator; the per-user score already reflects the
                # low rating in ``job_scores``.
                run_logger.warning(
                    "delete_below_match=%s ignored in user-scope mode "
                    "(MT-04); %d rows below threshold (already persisted "
                    "into job_scores under user_id=%r)",
                    delete_below_match,
                    len(low_score_job_ids),
                    user,
                )
                successful_job_ids.extend(low_score_job_ids)

            # MT-803: UUID-shaped — the bulk UPDATE binds ``:uid`` into
            # ``CAST(:uid AS uuid)``; an email-shape raises.
            saved_count, unlocked_count = await save_scores_batch(
                successful_job_ids,
                failed_job_ids,
                user_id=user_uuid_str,
            )
            totals["scored"] += len(successful_job_ids)
            totals["failed"] += len(failed_job_ids)
            # MT-575: rows the batch persisted (success + failed unlock
            # paths) have been cleared; drop them from the in-flight set
            # so the finally-unlock only handles the actually-stranded
            # ones if we exit early.
            for j in jobs:
                jid = j.get("id")
                if isinstance(jid, int):
                    in_flight_locked_ids.discard(jid)

            # T-505: capture a (tokens_total, timestamp) pair at the end
            # of every batch. The endpoint derives ``tokens_per_sec_60s``
            # from the delta between this sample and the next — smoother
            # and cheaper than tracking every per-event rate.
            await proc_metrics.set_tokens_sample(_PROC_NAME, session_tokens_total)

            success_rate = saved_count / len(jobs) if jobs else 0.0
            run_logger.info(
                f"Batch done: {saved_count}/{len(jobs)} scored ({success_rate:.1%}), "
                f"{unlocked_count} unlocked.",
            )

            if one_pass or targeted:
                break
            await asyncio.sleep(max(5, sleep_interval // 2))
    finally:
        # MT-575 + MT-556: synchronously release any rows we claimed
        # but did not finish persisting. Pre-fix a cancel mid-batch
        # left rows in_flight=true for up to 15 min while the
        # stale-lock sweeper waited to fire. Best-effort: a DB blip
        # on shutdown must not crash the flow's exit path.
        if in_flight_locked_ids:
            try:
                async with get_session() as session:
                    # MT-915: stamp the per-user identity for the
                    # finally-unlock — the bulk UPDATE keys off
                    # ``user_id = :uid``, so RLS gates this on the
                    # stamped session var, defence-in-depth against a
                    # crashed flow's stranded claims.
                    from core.db.rls import set_session_user

                    await set_session_user(
                        session,
                        user_uuid_str,
                        is_admin=False,
                    )
                    # MT-803: UUID-shaped bind — see the resolver above.
                    await session.execute(
                        text(
                            "UPDATE job_scores "
                            "   SET is_in_flight = false, "
                            "       in_flight_started_at = NULL, "
                            "       updated_at = NOW() "
                            " WHERE user_id = CAST(:uid AS uuid) "
                            "   AND job_id = ANY(:ids) "
                            "   AND is_in_flight = true",
                        ),
                        {
                            "uid": user_uuid_str,
                            "ids": list(in_flight_locked_ids),
                        },
                    )
                    await session.commit()
                run_logger.info(
                    "score_flow.unlocked_in_flight_on_exit count=%d",
                    len(in_flight_locked_ids),
                )
            except Exception:
                logger.exception(
                    "score_flow.in_flight_unlock_failed count=%d",
                    len(in_flight_locked_ids),
                )
        await backend.aclose()

    # MT-163: fire the daily-shortlist digest after a successful run.
    # Best-effort: a missing email_outbox table or fresh-DB schema must
    # not fail the scoring flow itself.
    if totals.get("scored", 0) > 0:
        try:
            await _send_shortlist_digest(user_id=user)
        except Exception:
            run_logger.warning(
                "score_flow.shortlist_mail_failed user_id=%r",
                user,
            )

    return totals


async def _send_shortlist_digest(*, user_id: str) -> None:
    """Resolve the user's email + locale, enqueue the digest (MT-163).

    Imports lazily so a fresh-DB CLI run that doesn't ship the email
    tables still completes the score flow.
    """
    from core.db.engine import get_session
    from core.maintenance.daily_shortlist_mail import (
        send_for_user,
    )

    async with get_session() as session:
        try:
            # MT-584: drop ``id::text`` cast so the planner uses the
            # UUID PK directly; bind cast once for str-shaped callers.
            result = await session.execute(
                text(
                    "SELECT email FROM users "
                    "WHERE id = CAST(:uid AS uuid) "
                    "  AND deleted_at IS NULL",
                ),
                {"uid": user_id},
            )
        except Exception:
            return
        row = result.first()
        if not row or not row[0]:
            return
        email = str(row[0])
        await send_for_user(session, user_id=user_id, email=email)
        await session.commit()


# ---------- debug logging helpers ---------- #


def _fmt_score(value: object) -> str:
    try:
        return f"{float(value):.1f}"
    except (TypeError, ValueError):
        return "N/A"


def _axis(value: object) -> str:
    """Format a 0-10 axis with one decimal; ``N/A`` on missing."""
    try:
        return f"{float(value):4.1f}"
    except (TypeError, ValueError):
        return " N/A"


def _emit_score(job: dict, result: dict) -> None:
    """Emit per-job telemetry to stdout: one compact line + one JSON line.

    The proc ring buffer reads stdout line-by-line, so we use ``print`` with
    ``flush=True`` and keep every line short. The ``SCORE_JSON:`` prefix is a
    stable grep anchor for downstream parsers.
    """
    job_id = job.get("id", "?")
    title = (job.get("role_title") or "N/A").strip()
    company = (job.get("company_title") or "N/A").strip()
    location = (job.get("role_location") or "").strip()
    unified_val = result.get("unified_score")
    _fmt_score(unified_val)
    tier = str(result.get("tier") or "?")
    str(result.get("recommendation") or "").strip().lower()
    # Mark pass/fail based on a simple threshold: tier T1/T2 or unified >= 7.0
    try:
        if tier.upper() in {"T1", "T2"} or (
            unified_val is not None and float(unified_val) >= 7.0
        ):
            pass
    except (TypeError, ValueError):
        pass
    (title[:34]).ljust(34)
    (company[:22]).ljust(22)
    (location[:18]).ljust(18) if location else " " * 18
    (
        f"role={_axis(result.get('role_fit'))} "
        f"stack={_axis(result.get('stack_match'))} "
        f"ai={_axis(result.get('ai_depth'))} "
        f"$={_axis(result.get('salary_potential'))} "
        f"growth={_axis(result.get('growth'))}"
    )

    payload = {
        "id": job_id,
        "title": title,
        "company": company,
        "location": location or None,
        "unified_score": result.get("unified_score"),
        "tier": result.get("tier"),
        "recommendation": result.get("recommendation"),
        "role_fit": result.get("role_fit"),
        "stack_match": result.get("stack_match"),
        "ai_depth": result.get("ai_depth"),
        "salary_potential": result.get("salary_potential"),
        "growth": result.get("growth"),
        "match_score": result.get("match_score"),
        "penalty_score": result.get("penalty_score"),
        "risk_score": result.get("risk_score"),
        "friction_score": result.get("friction_score"),
        "reasoning": result.get("reasoning"),
        "tailoring_hint": result.get("tailoring_hint") or None,
        "decision": "scored",
    }
    try:
        _json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        _json.dumps({"id": job_id, "error": "json_encode_failed"})
    sys.stdout.flush()


def _emit_score_failure(job: dict, error: str) -> None:
    """Emit failure telemetry: one compact line + one JSON line."""
    job_id = job.get("id", "?")
    title = (job.get("role_title") or "N/A").strip()
    company = (job.get("company_title") or "N/A").strip()
    location = (job.get("role_location") or "").strip()
    _shorten(error, 120)
    (title[:34]).ljust(34)
    (company[:22]).ljust(22)
    (location[:18]).ljust(18) if location else " " * 18
    payload = {
        "id": job_id,
        "title": title,
        "company": company,
        "decision": "failed",
        "error": error,
    }
    try:
        _json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        _json.dumps({"id": job_id, "decision": "failed"})
    sys.stdout.flush()


def _shorten(text_: object, width: int) -> str:
    if not text_:
        return "N/A"
    collapsed = " ".join(str(text_).split())
    if not collapsed:
        return "N/A"
    try:
        return shorten(collapsed, width=width, placeholder="...")
    except ValueError:
        return collapsed[: max(0, width - 3)] + (
            "..." if len(collapsed) > width else ""
        )


def _log_success(run_logger, job: dict, result: dict, debug: bool) -> None:
    if not debug:
        return
    job_id = job.get("id", "n/a")
    title = job.get("role_title") or "N/A"
    company = job.get("company_title") or "N/A"
    snippet = _shorten(job.get("role_description"), 160)
    reasoning = _shorten(result.get("reasoning"), 220)
    run_logger.info(
        f"[score] Job {job_id}: {title} @ {company}\n"
        f"  match {_fmt_score(result.get('match_score'))} | "
        f"penalty {_fmt_score(result.get('penalty_score'))} | "
        f"risk {_fmt_score(result.get('risk_score'))} | "
        f"friction {_fmt_score(result.get('friction_score'))} | "
        f"unified {_fmt_score(result.get('unified_score'))}\n"
        f"  snippet: {snippet}\n"
        f"  reasoning: {reasoning}",
    )


def _log_failure(run_logger, job: dict, error: str, debug: bool) -> None:
    if not debug:
        return
    job_id = job.get("id", "n/a")
    title = job.get("role_title") or "N/A"
    company = job.get("company_title") or "N/A"
    snippet = _shorten(job.get("role_description"), 120)
    run_logger.warning(
        f"[score-fail] Job {job_id}: {title} @ {company} -> {error}\n"
        f"  snippet: {snippet}",
    )
