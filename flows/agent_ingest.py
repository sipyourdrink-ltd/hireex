"""Agent -> ingest bridge (ticket A-15).

Promote rows from ``agent_job_postings`` into the existing HireEx
``job_listings`` table so agent-discovered jobs flow through the same
parse / dedup / prefilter / score pipeline as the job-source adapters
(``flows/ingest``).
The bridge is the *only* code path between the ``agent_*`` schema and
the user-facing ``job_listings`` table; the agent epic is forbidden from
touching the ``job_listings`` / ``filtered_jobs`` / ``job_scores``
schemas (blueprint §14.2).

Design notes
------------
- Source prefix: ``agent_<source_channel>`` (e.g. ``agent_ats_greenhouse``).
  Downstream (scoring / filters / prefilter / api) is source-agnostic
  already, so the new names cost nothing new.
- Dedup: ``INSERT ... ON CONFLICT (source, external_id) DO NOTHING``
  reuses the existing UNIQUE index; no new dedup code, no schema churn.
- ``[agent].enabled=false`` is the kill switch: the promote call returns
  ``PromotionReport(0, 0, 0)`` without opening a transaction or reading
  ``agent_job_postings`` so HireEx is bit-identical to pre-agent.
- ``promoted_ts`` is set on the agent row regardless of insertion outcome
  (both on ``inserted`` and ``duplicates_skipped``) so a permanent
  cross-source duplicate never retries forever.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from core.agents.config import AgentConfig
from core.agents.models import AgentCompany, AgentJobPosting, JobPostingStatus
from core.db.models import JobListing, WorkType

_log = structlog.get_logger("agent.ingest")


class AgentDisabledError(RuntimeError):
    """Raised when ``[agent].enabled=false`` and a run is requested.

    Only thrown by paths that MUST not no-op silently (e.g. explicit
    CLI / API calls). ``promote_agent_postings_to_ingest`` itself
    returns ``PromotionReport(0, 0, 0)`` rather than raising, so it
    can be wired into the ingest flow unconditionally.
    """


@dataclass(frozen=True)
class PromotionReport:
    """Totals returned by :func:`promote_agent_postings_to_ingest`.

    Attributes:
        inserted: New ``job_listings`` rows created this call.
        duplicates_skipped: Agent rows whose ``(source, external_id)``
            already existed in ``job_listings`` (ON CONFLICT fired).
            ``promoted_ts`` is still stamped so they do not retry.
        failed: Agent rows that raised per-row while being mapped.
    """

    inserted: int
    duplicates_skipped: int
    failed: int


def _resolve_work_type(raw: str | None) -> WorkType:
    """Map agent ``JobWorkType`` onto ``core.db.models.WorkType``.

    Both enums share the same four string values (``remote``,
    ``hybrid``, ``onsite``, ``unknown``). A row with a missing or
    unexpected value degrades to :attr:`WorkType.UNKNOWN` rather than
    raising so one malformed row cannot halt a batch.
    """
    if raw is None:
        return WorkType.UNKNOWN
    try:
        return WorkType(str(raw))
    except ValueError:
        return WorkType.UNKNOWN


def _build_listing_row(
    posting: AgentJobPosting,
    company: AgentCompany,
    *,
    now: datetime,
) -> dict[str, Any]:
    """Project one agent row onto the ``job_listings`` column set.

    Returns a dict of values ready to feed an INSERT VALUES (...) call.
    Only columns that are either NOT NULL on ``job_listings`` or have
    a meaningful per-row value are populated; the rest fall through to
    SQLAlchemy / DB defaults.
    """
    source = f"agent_{posting.source_channel}"
    description = posting.description_text or ""
    location = posting.role_location or ""
    return {
        # ORM Python defaults are not applied on core ``pg_insert``; we
        # materialize ``uuid`` / ``created_at`` / ``updated_at`` here so
        # the NOT-NULL constraints on ``job_listings`` stay green.
        "uuid": uuid4(),
        "source": source,
        "external_id": posting.external_id,
        "role_title": posting.role_title,
        "company_title": company.name_canonical,
        "role_location": location,
        "role_description": description,
        "work_type": _resolve_work_type(
            getattr(posting.work_type, "value", posting.work_type)
            if posting.work_type is not None
            else None,
        ),
        "job_posting_url": posting.apply_url,
        "posting_date": posting.posted_date,
        "collection_date": now,
        "created_at": now,
        "updated_at": now,
        "raw_payload": {
            "agent_posting_id": posting.id,
            "agent_uuid": str(posting.uuid),
            "source_channel": posting.source_channel,
            "provenance": posting.provenance,
            "first_seen": posting.first_seen_ts.isoformat(),
            "last_verified_ts": (
                posting.last_verified_ts.isoformat()
                if posting.last_verified_ts
                else None
            ),
        },
    }


async def _load_pending(
    session: AsyncSession,
) -> list[tuple[AgentJobPosting, AgentCompany]]:
    """Return agent posting + company pairs eligible for promotion.

    Pending = ``status='live'`` AND ``duplicate_of IS NULL`` AND
    ``promoted_ts IS NULL``. A single join fetches the company name
    alongside each posting so :func:`_build_listing_row` never needs a
    follow-up SQL round-trip per row.
    """
    stmt = (
        select(AgentJobPosting, AgentCompany)
        .join(AgentCompany, AgentCompany.id == AgentJobPosting.company_id)
        .where(
            AgentJobPosting.status == JobPostingStatus.LIVE,
            AgentJobPosting.duplicate_of.is_(None),
            AgentJobPosting.promoted_ts.is_(None),
        )
        .order_by(AgentJobPosting.id)
    )
    result = await session.execute(stmt)
    return [(row[0], row[1]) for row in result.all()]


async def promote_agent_postings_to_ingest(
    session: AsyncSession,
    *,
    config: AgentConfig | None = None,
    triggered_by_user_id: str | None = None,
) -> PromotionReport:
    """Copy pending ``agent_job_postings`` rows into ``job_listings``.

    Args:
        session: Async SQLAlchemy session. Committed by the caller so
            the ingest flow can batch multiple writes in one tx.
        config: Optional injected :class:`AgentConfig` for tests.
            ``None`` -> read :func:`core.config.get_settings`.
        triggered_by_user_id: Email-shaped tenant identifier for the user
            whose action triggered this run (manual /agent/run click,
            CLI ``--user-id``). MT-04: every newly inserted ``job_listings``
            row enqueues a per-user score for this user. If
            ``HIREEX_AGENT__FANOUT_TO_ALL_USERS`` is true, scoring also
            fans out to every active user (gated; default off).
            ``None`` skips the fan-out entirely (background scheduler tick).

    Returns:
        Aggregate :class:`PromotionReport` for the batch.

    Behaviour:
        - ``[agent].enabled=false`` -> return ``PromotionReport(0, 0, 0)``
          without touching the DB. Required for the pre-agent invariant.
        - Insert with ``ON CONFLICT (source, external_id) DO NOTHING``;
          conflicts are bookkept as ``duplicates_skipped``.
        - ``promoted_ts`` is stamped on success *and* conflict so the
          agent never retries the same row. On per-row mapping failure
          the row stays ``promoted_ts=NULL`` and ``failed += 1``.
        - Emits one ``agent_ingest_promotion`` structlog event per call.
        - Per inserted row, if ``triggered_by_user_id`` is set, enqueues
          a Prefect future to score the new ``job_listings`` row for
          that user (MT-04 fan-out skeleton). Only ``inserted`` rows
          fan out — duplicates and failed rows do not.
    """
    if config is None:
        # Local import: top-level would make this module import-time
        # dependent on the full Settings object (problematic for tests
        # that import the module before pydantic env vars are set).
        # MT-03 + MT-04: agent runtime stays process-global (admin
        # settings only) until MT-08 wires tier-aware per-user budget
        # gating. Use the per-user loader with the legacy admin id so
        # the call site is forward-compatible.
        from core.config import (
            _default_user_id,
            get_settings_for_user,
        )

        config = get_settings_for_user(_default_user_id()).agent_config

    if not config.enabled:
        _log.debug("agent_ingest_promotion.skip", reason="agent_disabled")
        return PromotionReport(inserted=0, duplicates_skipped=0, failed=0)

    pending = await _load_pending(session)
    if not pending:
        _log.info(
            "agent_ingest_promotion",
            inserted=0,
            duplicates_skipped=0,
            failed=0,
            pending=0,
        )
        return PromotionReport(inserted=0, duplicates_skipped=0, failed=0)

    now = datetime.now(tz=UTC)
    inserted = 0
    duplicates_skipped = 0
    failed = 0
    promoted_ids: list[int] = []
    inserted_listing_ids: list[int] = []

    for posting, company in pending:
        # SAVEPOINT per row: a per-row integrity error must not poison
        # the whole batch's transaction. Nested ``begin_nested`` rolls
        # back only the failing sub-transaction and lets the next row
        # proceed on a clean cursor.
        try:
            values = _build_listing_row(posting, company, now=now)
            savepoint = await session.begin_nested()
            try:
                stmt = (
                    pg_insert(JobListing.__table__)
                    .values(**values)
                    .on_conflict_do_nothing(
                        index_elements=["source", "external_id"],
                    )
                    .returning(JobListing.__table__.c.id)
                )
                result = await session.execute(stmt)
                inserted_row = result.first()
                await savepoint.commit()
            except Exception:
                await savepoint.rollback()
                raise
            if inserted_row is None:
                duplicates_skipped += 1
            else:
                inserted += 1
                inserted_listing_ids.append(int(inserted_row[0]))
            promoted_ids.append(posting.id)  # type: ignore[arg-type]
        except Exception:
            failed += 1
            _log.exception(
                "agent_ingest_promotion.row_failed",
                agent_posting_id=posting.id,
            )

    if promoted_ids:
        upd = (
            update(AgentJobPosting)
            .where(AgentJobPosting.id.in_(promoted_ids))
            .values(promoted_ts=now)
        )
        await session.execute(upd)

    # MT-04 fan-out skeleton — only on rows we actually inserted (NOT
    # duplicates, NOT failed). The per-user score for the triggering
    # user is the v1 default; the all-users fan-out is gated on
    # ``HIREEX_AGENT__FANOUT_TO_ALL_USERS`` (default off).
    #
    # PERFORMANCE: ``_enqueue_score_for_user`` spins up a fresh
    # ``OpenRouterBackend`` + ``JobScorer`` + Redis reset PER call. Calling
    # it once per ``listing_id`` (200 inserts → 200 backends / 200 LLM
    # calls awaited serially, no daily-cap gate) is an unbounded
    # cost-runaway path. Batch ALL listings into a single ``score_jobs``
    # invocation per user so one backend is reused, the scoring flow's
    # internal semaphore controls concurrency, and the per-user
    # ``_FANOUT_HARD_LIMIT`` ceiling caps blast radius from a runaway
    # ingest tick.
    if inserted_listing_ids and triggered_by_user_id is not None:
        await _enqueue_score_batch_for_user(
            triggered_by_user_id,
            inserted_listing_ids,
        )

    # TODO(MT-08): gate this fan-out by tier (Free/Plus/Pro daily caps).
    if inserted_listing_ids and config.fanout_to_all_users:
        active_user_ids = await _load_active_user_ids(session)
        # Triggering user already enqueued above; avoid double-scoring.
        seen = {triggered_by_user_id} if triggered_by_user_id else set()
        for uid in active_user_ids:
            if uid in seen:
                continue
            await _enqueue_score_batch_for_user(uid, inserted_listing_ids)

    _log.info(
        "agent_ingest_promotion",
        inserted=inserted,
        duplicates_skipped=duplicates_skipped,
        failed=failed,
        pending=len(pending),
        triggered_by_user_id=triggered_by_user_id,
        fanout_to_all_users=config.fanout_to_all_users,
    )
    return PromotionReport(
        inserted=inserted,
        duplicates_skipped=duplicates_skipped,
        failed=failed,
    )


# Hard ceiling on the number of listings any single ingest tick can fan
# out to ``score_jobs`` per user. A runaway tick that promotes 10k rows
# must not turn into 10k LLM calls — the operator will see the truncation
# in the structured log and can re-run scoring manually. MT-08 replaces
# this constant with a tier-aware dispatcher.
_FANOUT_HARD_LIMIT: int = 200


async def _resolve_tier_cap_for_user(user_id: str) -> tuple[int, str]:
    """Return ``(daily_cap, plan_slug)`` for ``user_id`` (MT-576).

    Reads ``users.plan`` and looks up ``score.rescore.<plan>`` in
    :data:`core.billing.features.FEATURES`. ``None`` (= unlimited Pro)
    maps to :data:`_FANOUT_HARD_LIMIT` so the runaway-tick safety net
    still applies. DB blip → fall back to the Free cap so we
    under-bill rather than over-bill.
    """
    from sqlalchemy import text as _text

    from core.billing.features import FEATURES, resolve_cap_metric
    from core.billing.plans import DEFAULT_PLANS, Plan
    from core.db.engine import get_session

    free_cap = int(DEFAULT_PLANS["free"].ranked_jobs_per_day or 0) or 1
    plan_slug = "free"
    try:
        async with get_session() as session:
            row = (
                await session.execute(
                    _text("SELECT plan FROM users WHERE id::text = :uid"),
                    {"uid": str(user_id)},
                )
            ).first()
            if row and row[0]:
                plan_slug = str(row[0])
    except Exception:
        return free_cap, "free"
    try:
        plan = Plan(plan_slug)
    except ValueError:
        return free_cap, "free"
    metric = resolve_cap_metric("score.rescore", plan)
    cap = FEATURES.get(metric, {}).get("daily_cap")
    if cap is None:  # Pro / unlimited — clamp at the hard limit.
        return _FANOUT_HARD_LIMIT, plan_slug
    return int(cap), plan_slug


async def _consume_today_count(user_id: str, metric: str) -> int:
    """Return the user's current daily counter for ``metric`` (MT-576).

    Reads :func:`core.billing.caps.get_today` so the agent fan-out
    sees the same counter as the API route's :func:`consume_cap`.
    Returns 0 when Redis is unreachable so the fallback caps behave
    deterministically (we trim to the cap from a clean slate).
    """
    from core.billing.caps import get_today
    from core.cache.redis_helper import cache as _cache

    if _cache.client is None or not _cache.connected:
        try:
            await _cache.connect()
        except Exception:
            return 0
    if _cache.client is None:
        return 0
    try:
        return int(await get_today(_cache.client, user_id, metric))
    except Exception:
        return 0


async def _enqueue_score_batch_for_user(
    user_id: str,
    job_ids: list[int],
) -> None:
    """Submit one batched scoring run for ``user_id`` over ``job_ids``.

    MT-04 skeleton: spawns the existing :func:`flows.score.score_jobs`
    flow once with the full ``ids`` set so the backend (httpx client +
    Redis metrics + candidate profile) is constructed exactly once per
    user, not once per row. The flow's internal semaphore controls
    LLM concurrency.

    MT-576: trim ``job_ids`` to the user's tier-aware
    ``score.rescore.<plan>`` daily-cap remainder BEFORE handing off.
    Pre-fix the agent fan-out submitted up to ``_FANOUT_HARD_LIMIT=200``
    ids regardless of plan, so a Free user (3/day) could absorb 200
    paid LLM calls per ingest tick. The cap counter is the same Redis
    key the API route's ``consume_cap`` increments, so the two paths
    now agree on usage.

    MT-806: short-circuit when ``user_id`` resolves to a control-persona
    admin. ``score_jobs`` already aborts on admin entry, but doing the
    pre-flight cap reservation + Redis ``incr_today`` for an admin is
    pure overhead — and it lights up the daily-cap counter for an
    identity that should never see a quota. Bail early.
    """
    if not job_ids:
        return
    # Local import keeps a heavy Prefect/LLM dependency off this module's
    # top-level import surface (some tests import ``agent_ingest`` without
    # the scoring stack available).
    from flows.score import _user_is_admin, score_jobs

    if await _user_is_admin(user_id):
        _log.info(
            "agent_ingest_promotion.fanout_skipped_admin",
            user_id=user_id,
            batch_size=len(job_ids),
        )
        return

    from core.billing.caps import incr_today
    from core.billing.features import resolve_cap_metric
    from core.billing.plans import Plan
    from core.cache.redis_helper import cache as _cache

    tier_cap, plan_slug = await _resolve_tier_cap_for_user(user_id)
    try:
        metric = resolve_cap_metric("score.rescore", Plan(plan_slug))
    except ValueError:
        metric = "score.rescore"

    used_today = await _consume_today_count(user_id, metric)
    cap_remaining = max(0, tier_cap - used_today)
    if cap_remaining <= 0:
        _log.warning(
            "agent_ingest_promotion.fanout_cap_exhausted",
            user_id=user_id,
            plan=plan_slug,
            cap=tier_cap,
            used=used_today,
            requested=len(job_ids),
        )
        return

    capped = job_ids[: min(cap_remaining, _FANOUT_HARD_LIMIT)]
    if len(job_ids) > len(capped):
        _log.warning(
            "agent_ingest_promotion.fanout_truncated",
            user_id=user_id,
            plan=plan_slug,
            requested=len(job_ids),
            limit=len(capped),
            cap_remaining=cap_remaining,
            hard_limit=_FANOUT_HARD_LIMIT,
        )

    # MT-576: charge the daily counter for what we are about to fan
    # out so a subsequent UI rescore sees the agent's spend.
    if _cache.client is None or not _cache.connected:
        with contextlib.suppress(Exception):
            await _cache.connect()
    if _cache.client is not None and capped:
        try:
            for _ in capped:
                await incr_today(_cache.client, user_id, metric)
        except Exception:
            _log.warning(
                "agent_ingest_promotion.fanout_cap_incr_failed",
                user_id=user_id,
                metric=metric,
                count=len(capped),
            )

    try:
        await score_jobs(
            ids=capped,
            one_pass=True,
            user_id=user_id,
        )
    except Exception:
        _log.exception(
            "agent_ingest_promotion.fanout_failed",
            user_id=user_id,
            batch_size=len(capped),
        )


async def _load_active_user_ids(session: AsyncSession) -> list[str]:
    """Return the email-shaped IDs of every active user.

    MT-04 skeleton: until MT-02 ships the ``users`` table on a real DB,
    fall back to a list containing only the bootstrap admin so the
    fan-out flag has predictable behaviour in tests. Once MT-02 is
    deployed this becomes ``SELECT email FROM users WHERE is_active``.
    """
    # MT-02 wires the real query. The minimal slice keeps the call
    # site stable so MT-04's fan-out flag can be flipped on without
    # waiting for the auth surface.
    from core.config import _default_user_id

    _ = session
    return [_default_user_id()]


__all__ = (
    "AgentDisabledError",
    "PromotionReport",
    "promote_agent_postings_to_ingest",
)
