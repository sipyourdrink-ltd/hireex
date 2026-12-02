"""Atomic wallet primitives (MT-16).

Four operations, all single-transaction with ``SELECT … FOR UPDATE`` on
the ``users`` row to bound concurrent ``consume_call`` to non-negative
balances:

* :func:`quote_call`    — read-only price + affordability check.
* :func:`consume_call`  — debit + ledger row + ``model_calls`` row.
* :func:`topup`         — credit + ledger row (called from the LS
  ``order_created`` handler in :mod:`core.billing.lemonsqueezy`).
* :func:`refund`        — credit + ledger row (called from
  :mod:`core.scoring.with_quote` on LLM error).

The Plus → Pro "tasters" cap (MT-25 Lever 2: 30/20/10 decaying across
billing cycles, tunable via ``Settings.billing.plus_pro_taster_quota``
and ``plus_pro_taster_decay``) is enforced inside :func:`quote_call`.
A Plus user calling a Pro-tier model with the quota exhausted gets
:class:`PlanCapExceeded`; the caller maps to HTTP 402.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.billing.plans import Plan
from core.billing.pricing import (
    CATALOG,
    PricingError,
    assert_runtime_invariants,
    get_entry,
    plan_allows,
    round_cents_up,
)
from core.config import get_settings
from core.db.engine import lock_scope

logger = logging.getLogger(__name__)


# MT-887 + MT-896: pricing invariants are cheap (~0.5 µs over an
# 8-row catalog) but called from every quote_call hot path. To bound
# the cost on a Pro user smashing the rescore endpoint we memoise the
# last-asserted snapshot and only re-evaluate when the catalog object
# id (i.e. a runtime monkey-patch swapped the dict reference) or the
# lap count crosses a window. ``assert_runtime_invariants`` raises on
# breach; the cache only caches the *negative* result, never a stale
# breach.
_PRICING_INVARIANT_LAST_CHECK_ID: int | None = None
_PRICING_INVARIANT_LAP_BUDGET: int = 256
_PRICING_INVARIANT_LAPS: int = 0


def _enforce_pricing_invariants_runtime() -> None:
    """Re-assert pricing invariants on the wallet hot path.

    MT-887 + MT-896: a runtime catalog mutation (admin pricing PATCH,
    monkey-patched test fixture, ``app_settings`` override) can no
    longer slip past the boot-only invariants. The helper calls
    :func:`core.billing.pricing.assert_runtime_invariants` either when
    the catalog object identity changes (cheap monkey-patch detector)
    or when the lap budget exhausts (catches in-place mutations).

    Raises:
        PricingError: when any pricing invariant is breached. The
            calling :func:`quote_call` lets it propagate so the API
            layer surfaces a 500 to the operator instead of silently
            charging 0¢ on a paid row.
    """
    global _PRICING_INVARIANT_LAST_CHECK_ID, _PRICING_INVARIANT_LAPS  # noqa: PLW0603

    catalog_id = id(CATALOG)
    _PRICING_INVARIANT_LAPS += 1
    if (
        catalog_id == _PRICING_INVARIANT_LAST_CHECK_ID
        and _PRICING_INVARIANT_LAPS < _PRICING_INVARIANT_LAP_BUDGET
    ):
        return
    assert_runtime_invariants()
    _PRICING_INVARIANT_LAST_CHECK_ID = catalog_id
    _PRICING_INVARIANT_LAPS = 0


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class WalletError(RuntimeError):
    """Base class for wallet failures (unaffordable, model not in catalog)."""


class InsufficientFunds(WalletError):
    """Wallet + monthly credit can't cover the quoted call."""


class PlanCapExceeded(WalletError):
    """Plus user exhausted the per-cycle Pro-tasters cap."""


class PlanGated(WalletError):
    """Caller's plan is below ``tier_min`` for the requested model."""


# ---------------------------------------------------------------------------
# Result shapes
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WalletQuote:
    """Read-only result of :func:`quote_call`.

    Attributes:
        model: The slug being priced.
        charged_cents: Amount that would be deducted (monthly credit
            first, then wallet balance). Zero for free models.
        markup: Multiplier from the catalog row.
        rack_cents: Authoritative OR rack rate (informational).
        affordable: ``True`` iff ``balance + monthly_credit >= charged``.
        tier_min: ``"free"`` / ``"plus"`` / ``"pro"``.
        pro_taster_remaining: For Plus users on Pro models, how many
            "tastings" are left in the cycle. ``None`` otherwise.
        authorising_call_id: ``model_calls.id`` of the pre-row written
            by MT-23's L3 invariant when the call is paid + plan-clean +
            affordable and is going to proceed to L4. ``None`` for free
            models, refused calls, or when ``write_pre_row=False``.
    """

    model: str
    charged_cents: int
    markup: float
    rack_cents: float
    affordable: bool
    tier_min: str
    pro_taster_remaining: int | None = None
    authorising_call_id: int | None = None


@dataclass(frozen=True, slots=True)
class ChargeReceipt:
    """Result of :func:`consume_call` — what landed in the ledger."""

    user_id: UUID
    model: str
    charged_cents: int
    actual_cents: int
    balance_after_cents: int
    monthly_credit_after_cents: int
    ledger_id: int
    model_call_id: int


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _uid_cast(session: AsyncSession, *, bind: str = "uid") -> str:
    """Return a dialect-aware ``CAST(:bind AS uuid)`` SQL fragment.

    MT-911: asyncpg infers Python ``str`` as ``character varying`` and
    Postgres-16 refuses to compare that against a ``uuid`` column
    ("operator does not exist: uuid = character varying" — recurring
    P0 across the wallet/scoring surfaces). The explicit cast pins the
    bind type so the comparison resolves. Sqlite (unit-test fixtures)
    has no ``uuid`` type — ``CAST(x AS uuid)`` falls into NUMERIC
    affinity and coerces every string to ``0``, breaking the test
    fixture's TEXT id columns — so we emit the bare bind there.

    Callers embed the return as an f-string fragment inside ``text()``;
    the bind name is preserved verbatim so the value parameter still
    flows through SQLAlchemy's bind machinery (no SQL injection risk:
    the helper output is a static string per dialect).
    """
    bound = getattr(session, "bind", None)
    dialect = getattr(bound, "dialect", None) if bound is not None else None
    if dialect is not None and getattr(dialect, "name", "") == "sqlite":
        return f":{bind}"
    return f"CAST(:{bind} AS uuid)"


async def _select_user_for_update(
    session: AsyncSession,
    user_id: UUID,
) -> dict[str, Any]:
    """Lock a ``users`` row + return wallet-relevant columns.

    Postgres-only ``FOR UPDATE`` — sqlite test fixtures fall through to
    a non-locking read (same column set) so unit tests stay portable.

    MT-580: under pgbouncer the runtime engine is in AUTOCOMMIT, so a
    bare ``FOR UPDATE`` without an enclosing transaction releases the
    row lock immediately. Callers MUST wrap the surrounding wallet
    operation in ``core.db.engine.lock_scope(session)`` so the row
    lock and subsequent UPDATE share one transaction. We additionally
    take a transaction-scoped advisory lock keyed on the user id as
    belt-and-braces — two concurrent ``consume_call`` coroutines on
    the same user serialise via the advisory lock even when
    ``FOR UPDATE`` happens to release early on a misconfigured pooler.
    """
    # Advisory lock keyed on the user id; lives for the current txn
    # (so it serialises wallet ops on the same user when the caller
    # opened a ``lock_scope`` frame). Falls through on sqlite.
    try:
        await session.execute(
            text(
                "SELECT pg_advisory_xact_lock("
                "  hashtextextended('wallet:'||CAST(:uid AS text), 0)"
                ")",
            ),
            {"uid": str(user_id)},
        )
    except Exception:
        # sqlite or non-PG — no advisory lock; the FOR UPDATE below
        # also falls through to the unlocked read.
        pass

    uid_cast = _uid_cast(session)
    sql = text(
        f"""
        SELECT id,
               plan,
               wallet_balance_cents,
               wallet_lifetime_topup_cents,
               monthly_credit_cents,
               monthly_credit_resets_at,
               pro_taster_quota_used_in_cycle,
               openrouter_key_hash,
               plan_started_at
          FROM users
         WHERE id = {uid_cast}
         FOR UPDATE
        """,
    )
    try:
        row = (await session.execute(sql, {"uid": str(user_id)})).mappings().first()
    except Exception:
        # sqlite fallback — no FOR UPDATE.
        sql_unlocked = text(
            f"""
            SELECT id,
                   plan,
                   wallet_balance_cents,
                   wallet_lifetime_topup_cents,
                   monthly_credit_cents,
                   monthly_credit_resets_at,
                   pro_taster_quota_used_in_cycle,
                   openrouter_key_hash,
                   plan_started_at
              FROM users
             WHERE id = {uid_cast}
            """,
        )
        row = (
            (await session.execute(sql_unlocked, {"uid": str(user_id)}))
            .mappings()
            .first()
        )
    if row is None:
        raise WalletError(f"user {user_id!s} not found")
    return dict(row)


async def _count_pro_taster_calls_in_cycle(
    session: AsyncSession,
    user_id: UUID,
    cycle_start: Any,
) -> int:
    """Count ``model_calls`` rows on Pro-tier models since cycle start.

    ``cycle_start = NULL`` (user never had a renew event) falls back to
    the last 30 days computed in Python so the query stays portable
    across Postgres + sqlite (test fixtures).
    """
    from datetime import UTC, datetime, timedelta

    since = cycle_start
    if since is None:
        since = datetime.now(UTC) - timedelta(days=30)

    sql = text(
        f"""
        SELECT count(*)
          FROM model_calls
         WHERE user_id = {_uid_cast(session)}
           AND tier_min = 'pro'
           AND created_at >= :since
        """,
    )
    result = await session.execute(
        sql,
        {"uid": str(user_id), "since": since},
    )
    n = result.scalar() or 0
    return int(n)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_taster_quota(cfg: Any, plan_started_at: Any) -> int:
    """Return the effective taster quota for the current billing cycle.

    MT-25 Lever 2: the quota decays across cycles to engineer upgrade
    pressure by month 3. The decay tuple ``(30, 20, 10)`` maps to
    (cycle-1, cycle-2, cycle-3+). Cycle index is derived from the
    number of complete 30-day periods since ``plan_started_at``.

    Args:
        cfg: :class:`~core.config.BillingSettings` (provides the quota
            and decay schedule).
        plan_started_at: Datetime the user subscribed to Plus, or
            ``None`` if unknown (falls back to cycle 1).

    Returns:
        Integer quota for the current cycle.
    """
    from datetime import UTC, datetime

    decay: tuple[int, int, int] = getattr(
        cfg,
        "plus_pro_taster_decay",
        (30, 20, 10),
    )
    if plan_started_at is None:
        return decay[0]

    now = datetime.now(UTC)
    try:
        started = (
            plan_started_at.replace(tzinfo=UTC)
            if plan_started_at.tzinfo is None
            else plan_started_at
        )
        elapsed_days = (now - started).days
    except (AttributeError, TypeError):
        return decay[0]

    cycle_index = min(elapsed_days // 30, 2)
    return decay[cycle_index]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def quote_call(
    session: AsyncSession,
    *,
    user_id: UUID,
    model: str,
    write_pre_row: bool = False,
) -> WalletQuote:
    """Quote one call for ``user_id`` against the pricing catalog.

    Pure read path by default: opens the user row read-side (still
    routed through the locking helper for consistency with
    :func:`consume_call`, but does not write). Validates plan tier and
    Plus → Pro tasters cap.

    MT-23 — L3 strict rule: Free × paid raises :class:`PlanGated`
    *unconditionally*, irrespective of wallet balance. A Free user with
    a $50 top-up still cannot call Claude Haiku — they must upgrade
    plan first. The check goes through :func:`plan_allows` (catalog-
    truth) which encodes the rule for every paid slug; we additionally
    short-circuit Free × non-free here for clarity (so the test reads
    naturally).

    MT-23 — L3 pre-row: when ``write_pre_row=True`` and the call is
    paid + plan-clean + affordable, this function inserts a
    ``model_calls(status='authorising', cost_cents_charged=<quoted>)``
    row inside the same session. The caller (the scoring wrapper) flips
    it to ``'completed'`` on OR success or ``'rejected_by_or'`` on 402.

    Args:
        session: Active :class:`AsyncSession`. Caller owns commit/rollback.
        user_id: UUID of the calling user.
        model: Catalog slug (raises :class:`PricingError` on miss).
        write_pre_row: When ``True`` and the call is paid + would
            proceed to L4, write a ``model_calls`` pre-row marking the
            authorisation step (returned in ``authorising_call_id``).

    Returns:
        :class:`WalletQuote` with affordability + price details.

    Raises:
        PricingError: ``model`` not in :data:`core.billing.pricing.CATALOG`.
        PlanGated: User's plan is below ``tier_min`` (Free × paid is
            always rejected — wallet balance does not save the call).
        PlanCapExceeded: Plus user exhausted the per-cycle Pro tasters cap.
    """
    # MT-887 + MT-896: re-assert pricing invariants on the hot path
    # (cheap; cached on catalog identity). A runtime mutation that
    # zeroes a paid charged_cents or drifts the markup floor below the
    # 5x contract surfaces here as a 500 instead of letting the call
    # silently bill the master key against a $0 user decrement.
    _enforce_pricing_invariants_runtime()
    entry = get_entry(model)
    # MT-580: bracket the row-lock + read + (optional) UPDATE in one
    # explicit txn so ``FOR UPDATE`` and ``pg_advisory_xact_lock`` survive
    # under AUTOCOMMIT engine config. ``lock_scope`` is idempotent if the
    # caller already opened a txn frame.
    async with lock_scope(session):
        user = await _select_user_for_update(session, user_id)
        plan = str(user.get("plan") or "free")

        # L3 strict rule — Free × paid is rejected even when the wallet
        # could "afford" the cents. The structural fix is "upgrade plan",
        # not "add money". This also matches the L4 OR sub-key cap of $0
        # for Free users — keeping L3 and L4 in lock-step.
        is_free_x_paid = plan == Plan.FREE.value and entry.tier_min != Plan.FREE.value
        if is_free_x_paid or not plan_allows(plan, model):
            raise PlanGated(
                f"plan={plan} below tier_min={entry.tier_min} for {model}",
            )

        pro_remaining: int | None = None
        cfg = get_settings().billing
        if plan == "plus" and entry.tier_min == "pro":
            # MT-74: read the canonical counter (``pro_taster_quota_used_in_cycle``)
            # rather than the legacy ``model_calls`` row-count. The refill
            # cron resets the counter on every cycle boundary; the row-count
            # never resets and silently re-bites users who happen to land on
            # an old ``plan_started_at`` window. The audit-trail rows survive
            # for finance — they just no longer drive enforcement.
            # MT-120: ``_resolve_taster_quota`` anchors cycle index on
            # ``plan_started_at`` (one-shot upgrade timestamp); the column
            # is what the cron + the LS webhook reset on cycle rollover, so
            # gate + UI now agree.
            used = int(user.get("pro_taster_quota_used_in_cycle") or 0)
            quota = _resolve_taster_quota(cfg, user.get("plan_started_at"))
            pro_remaining = max(0, quota - used)
            if used >= quota:
                raise PlanCapExceeded("plus_pro_taster_quota")
            # MT-121: when the caller is about to fire the LLM
            # (``write_pre_row=True``), increment the counter in the SAME
            # locked transaction as the gate read. Two concurrent quote_call
            # invocations on the same Plus user can no longer both observe
            # ``used = quota - 1`` and both pass; only the first one to take
            # the row lock advances the column, and the second sees the new
            # value and trips ``PlanCapExceeded``. The corresponding
            # decrement on LLM failure lives in ``with_quote.py``.
            if write_pre_row:
                await session.execute(
                    text(
                        "UPDATE users "
                        "SET pro_taster_quota_used_in_cycle = "
                        "    pro_taster_quota_used_in_cycle + 1 "
                        f"WHERE id = {_uid_cast(session)}",
                    ),
                    {"uid": str(user_id)},
                )
                pro_remaining = max(0, quota - (used + 1))

        charged = int(entry.charged_cents_per_call)
        if charged == 0:
            return WalletQuote(
                model=model,
                charged_cents=0,
                markup=entry.markup,
                rack_cents=entry.rack_cents_per_call,
                affordable=True,
                tier_min=entry.tier_min,
                pro_taster_remaining=pro_remaining,
            )

        balance = int(user.get("wallet_balance_cents") or 0)
        monthly = int(user.get("monthly_credit_cents") or 0)
        affordable = (balance + monthly) >= charged

        pre_row_id: int | None = None
        if write_pre_row and affordable:
            pre_row_id = await _insert_authorising_pre_row(
                session,
                user_id=user_id,
                model=model,
                tier_min=entry.tier_min,
                charged_cents=charged,
            )

        return WalletQuote(
            model=model,
            charged_cents=charged,
            markup=entry.markup,
            rack_cents=entry.rack_cents_per_call,
            affordable=affordable,
            tier_min=entry.tier_min,
            pro_taster_remaining=pro_remaining,
            authorising_call_id=pre_row_id,
        )


async def _insert_authorising_pre_row(
    session: AsyncSession,
    *,
    user_id: UUID,
    model: str,
    tier_min: str,
    charged_cents: int,
) -> int:
    """Insert a ``model_calls`` pre-row tagging the L3→L4 hand-off.

    The row's ``status`` flips to ``'completed'`` (on OR 2xx) or
    ``'rejected_by_or'`` (on OR 402) once the call lands; an unflipped
    ``'authorising'`` row indicates a crashed worker — the cost canary
    surfaces that as an unfunded gap on the next sweep.
    """
    result = await session.execute(
        text(
            f"""
            INSERT INTO model_calls (
                user_id, model, cost_cents_charged, tier_min, status
            ) VALUES (
                {_uid_cast(session)}, :model, :charged, :tier, 'authorising'
            )
            RETURNING id
            """,
        ),
        {
            "uid": str(user_id),
            "model": model,
            "charged": int(charged_cents),
            "tier": tier_min,
        },
    )
    return int(result.scalar() or 0)


async def consume_call(
    session: AsyncSession,
    *,
    user_id: UUID,
    model: str,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    or_generation_id: str | None,
    job_id: int | None,
    cost_cents_actual: int | None = None,
) -> ChargeReceipt:
    """Atomically debit + insert ``model_calls`` + ``wallet_ledger``.

    Decrement order: monthly credit first, then wallet balance. Both
    can carry the spend or split it. Free models still write a
    ``model_calls`` row (cost = 0) but skip the ledger insert.

    Args:
        session: Active :class:`AsyncSession`. Caller owns commit.
        user_id: UUID of the calling user.
        model: Catalog slug.
        prompt_tokens: Prompt token count (audit-only).
        completion_tokens: Completion token count (audit-only).
        or_generation_id: OR ``id`` for cost lookup; nullable when
            unavailable (free models / synthetic test runs).
        job_id: ``job_listings.id`` of the scored row; ``None`` for
            re-scorings whose target row has since been pruned.
        cost_cents_actual: Authoritative OR cost; defaults to the
            catalog rack rate when not supplied.

    Returns:
        :class:`ChargeReceipt` carrying the post-decrement balances + ids.

    Raises:
        InsufficientFunds: Wallet + credit can't cover the call.
        PlanGated / PlanCapExceeded: Re-raised from :func:`quote_call`.
    """
    # MT-580: bracket the quote-read + lock + UPDATE in a single
    # explicit txn so the row lock and the wallet-balance UPDATE
    # are mutually visible under engine AUTOCOMMIT (pgbouncer pooler).
    # MT-64 + MT-518: when an ultra-admin is impersonating, the auth dep
    # sets a request-scoped ContextVar (``core.billing.impersonation``)
    # so any helper that opens a NEW session (e.g. a worker that the
    # route hands a fresh ``get_session()`` to) still sees the flag.
    # Pre-MT-518 the marker rode on ``session.info["impersonating"]``
    # which was invisible across session boundaries; the wallet then
    # debited the target on every helper-opened path. The ContextVar
    # propagates into any task spawned inside the same async context
    # so the dry-run guarantee survives session boundaries.
    from core.billing.impersonation import is_impersonating

    async with lock_scope(session):
        quote = await quote_call(session=session, user_id=user_id, model=model)
        # MT-64 + MT-518: dry-run on impersonation — no DB row, no
        # debit — so the operator can QA paid surfaces as the target
        # without burning the target's balance and without leaving a
        # forensic mess to refund. We still return a synthetic
        # ``ChargeReceipt`` so the calling scoring code can finish its
        # work shape-compatibly.
        if is_impersonating() or session.info.get("impersonating"):
            entry = get_entry(model)
            return ChargeReceipt(
                user_id=user_id,
                model=model,
                charged_cents=int(entry.charged_cents_per_call),
                # MT-78: use the same precision-preserving rounding as the
                # real-debit path so dry-run receipts don't mis-report a
                # structural-zero actual cost on sub-cent paid catalog rows.
                actual_cents=round_cents_up(entry.rack_cents_per_call),
                balance_after_cents=int((quote.charged_cents and 0) or 0),
                monthly_credit_after_cents=0,
                ledger_id=0,
                model_call_id=0,
            )
        if not quote.affordable:
            # MT-888: a paid scoring batch hitting wallet=0 used to
            # raise InsufficientFunds with no side-channel — the user
            # saw a generic "scoring failed" toast and never linked
            # the silent skip to "I need to top up". Stamp a structured
            # CRITICAL so the cost-canary dashboard and the wallet-
            # empty banner gate (see :func:`is_wallet_empty_for_paid`)
            # both have an audit breadcrumb. The InsufficientFunds
            # exception itself still propagates — flows/score.py
            # already maps the exception class to a per-row failure
            # write. The banner reads the user row directly and
            # decides on the gate via wallet_balance + monthly_credit.
            logger.critical(
                "wallet.insufficient_funds.batch_silent "
                "user_id=%s model=%s charged=%s balance_after=0 "
                "monthly_after=0 — surface low-balance banner",
                user_id,
                model,
                quote.charged_cents,
            )
            raise InsufficientFunds(
                f"wallet cannot cover {quote.charged_cents}¢ for {model}",
            )

        user = await _select_user_for_update(session, user_id)
        balance = int(user.get("wallet_balance_cents") or 0)
        monthly = int(user.get("monthly_credit_cents") or 0)
        pro_used = int(user.get("pro_taster_quota_used_in_cycle") or 0)

        entry = get_entry(model)
        catalog_floor = int(entry.charged_cents_per_call)
        # MT-78: paid catalog rack rates are sub-cent floats (Sonnet
        # 0.45¢, Haiku 0.12¢, GPT-5-mini 0.05¢). ``int(round(0.45))`` is
        # 0, so the fallback path was writing ``cost_cents_actual=0``
        # for every paid call where the OR cost lookup didn't land —
        # masking real margin and silencing the cost-canary alarm.
        # ``round_cents_up`` floors at 1¢ for any non-zero rack so
        # finance audits see a real lower bound instead of a structural
        # zero.
        actual = (
            int(cost_cents_actual)
            if cost_cents_actual is not None
            else round_cents_up(entry.rack_cents_per_call)
        )

        # MT-560: ``charged_cents_per_call`` is a FLOOR, not a ceiling.
        # When the OR-reported actual cost exceeds the catalog floor
        # (large prompts on auto-profile / settings / extract paths
        # can be 5-50x the typical scoring shape) we debit the actual
        # to keep the wallet honest. Without this the catalog row
        # silently undercharges by the delta and the cost canary's
        # ``unfunded`` aggregate grows forever. Free models (floor = 0,
        # actual = 0) keep ``charged = 0``.
        if catalog_floor == 0 and actual == 0:
            charged = 0
        else:
            charged = max(catalog_floor, actual)

        new_monthly = monthly
        new_balance = balance
        if charged > 0:
            if new_monthly >= charged:
                new_monthly -= charged
            else:
                charged_from_balance = charged - new_monthly
                new_monthly = 0
                new_balance = max(0, new_balance - charged_from_balance)

        plan = str(user.get("plan") or "free")  # noqa: F841 — kept for tracing
        # MT-121: ``pro_taster_quota_used_in_cycle`` is incremented
        # atomically inside ``quote_call(write_pre_row=True)`` — the
        # only caller of ``consume_call``
        # (``score_and_persist_with_wallet``) goes through that path.
        # Re-incrementing here would double-count and burn two tasters
        # per Pro call. Keep the existing ``new_pro_used`` value equal
        # to the SELECT we just did so the UPDATE is a no-op for that
        # column. Direct CLI callers that bypass with_quote can
        # re-introduce an increment if they appear; today they don't
        # exist.
        new_pro_used = pro_used

        # Apply the user-row update.
        uid_cast = _uid_cast(session)
        await session.execute(
            text(
                f"""
                UPDATE users
                   SET wallet_balance_cents = :bal,
                       monthly_credit_cents = :mc,
                       pro_taster_quota_used_in_cycle = :pu
                 WHERE id = {uid_cast}
                """,
            ),
            {
                "bal": new_balance,
                "mc": new_monthly,
                "pu": new_pro_used,
                "uid": str(user_id),
            },
        )

        # Insert the ``model_calls`` audit row (always — even for free).
        mc_row = await session.execute(
            text(
                f"""
                INSERT INTO model_calls (
                    user_id, job_id, model, prompt_tokens, completion_tokens,
                    cost_cents_actual, cost_cents_charged, or_generation_id,
                    tier_min
                ) VALUES (
                    {uid_cast}, :job_id, :model, :pt, :ct,
                    :actual, :charged, :gen_id, :tier
                )
                RETURNING id
                """,
            ),
            {
                "uid": str(user_id),
                "job_id": job_id,
                "model": model,
                "pt": prompt_tokens,
                "ct": completion_tokens,
                "actual": actual,
                "charged": charged,
                "gen_id": or_generation_id,
                "tier": entry.tier_min,
            },
        )
        mc_id = int(mc_row.scalar() or 0)

        ledger_id = 0
        if charged > 0:
            ledger_row = await session.execute(
                text(
                    f"""
                    INSERT INTO wallet_ledger (
                        user_id, kind, amount_cents,
                        balance_after_cents, ref_table, ref_id, note
                    ) VALUES (
                        {uid_cast}, 'spend', :amt, :bal_after,
                        'model_calls', :ref, :note
                    )
                    RETURNING id
                    """,
                ),
                {
                    "uid": str(user_id),
                    "amt": -charged,
                    "bal_after": new_balance + new_monthly,
                    "ref": str(mc_id),
                    "note": f"spend:{model}",
                },
            )
            ledger_id = int(ledger_row.scalar() or 0)

        logger.info(
            "wallet.consume user_id=%s model=%s charged=%s actual=%s "
            "balance_after=%s monthly_after=%s",
            user_id,
            model,
            charged,
            actual,
            new_balance,
            new_monthly,
        )
        return ChargeReceipt(
            user_id=user_id,
            model=model,
            charged_cents=charged,
            actual_cents=actual,
            balance_after_cents=new_balance,
            monthly_credit_after_cents=new_monthly,
            ledger_id=ledger_id,
            model_call_id=mc_id,
        )


async def topup(
    session: AsyncSession,
    *,
    user_id: UUID,
    amount_cents: int,
    external_order_id: str | None = None,
    note: str | None = None,
) -> int:
    """Credit ``amount_cents`` to the user's wallet, write a ledger row.

    Single-transaction: locks the user row, increments
    ``wallet_balance_cents`` and ``wallet_lifetime_topup_cents``,
    inserts a ``topup`` ledger row. The caller (LS webhook) owns the
    commit.

    Args:
        session: Active :class:`AsyncSession`.
        user_id: UUID of the user.
        amount_cents: Top-up amount (positive integer).
        external_order_id: LS / Stripe order id for the ledger ``ref_id``.
        note: Free-form note for the ledger row (defaults to
            ``"topup:<order_id>"``).

    Returns:
        New ``wallet_balance_cents`` after the credit.

    Raises:
        WalletError: Negative or zero amount.
    """
    if amount_cents <= 0:
        raise WalletError(f"topup must be positive, got {amount_cents}")

    # MT-580: bracket the FOR UPDATE + UPDATE + ledger INSERT in one
    # explicit txn so the row lock survives under engine AUTOCOMMIT.
    async with lock_scope(session):
        # MT-527: idempotency by (kind, ref_id). LS may re-fire the same
        # logical order with a different ``meta.webhook_id`` (e.g. an
        # operator-issued refund + a card-issuer chargeback land both as
        # distinct webhook events with the same ``data.id``). The inbox
        # dedup gate keys on ``webhook_id`` and so cannot catch this.
        # We pre-check the ledger and return the existing balance so
        # ``lifetime_topup`` and the user balance never double-count.
        if external_order_id is not None:
            existing = (
                await session.execute(
                    text(
                        "SELECT balance_after_cents FROM wallet_ledger "
                        " WHERE kind = 'topup' "
                        "   AND ref_table = 'invoice_snapshots' "
                        f"   AND ref_id = :ref AND user_id = {_uid_cast(session)} "
                        " LIMIT 1",
                    ),
                    {"ref": external_order_id, "uid": str(user_id)},
                )
            ).first()
            if existing is not None:
                logger.info(
                    "wallet.topup.duplicate user_id=%s ref_id=%s",
                    user_id,
                    external_order_id,
                )
                # ``balance_after_cents`` carried the monthly credit at
                # write time; the live balance is the user row, not the
                # ledger snapshot. Re-read for the canonical answer.
                row = await _select_user_for_update(session, user_id)
                return int(row.get("wallet_balance_cents") or 0)
        user = await _select_user_for_update(session, user_id)
        new_balance = int(user.get("wallet_balance_cents") or 0) + amount_cents
        new_lifetime = int(user.get("wallet_lifetime_topup_cents") or 0) + amount_cents

        uid_cast = _uid_cast(session)
        await session.execute(
            text(
                f"""
                UPDATE users
                   SET wallet_balance_cents = :bal,
                       wallet_lifetime_topup_cents = :lt
                 WHERE id = {uid_cast}
                """,
            ),
            {
                "bal": new_balance,
                "lt": new_lifetime,
                "uid": str(user_id),
            },
        )
        monthly_after = int(user.get("monthly_credit_cents") or 0)
        await session.execute(
            text(
                f"""
                INSERT INTO wallet_ledger (
                    user_id, kind, amount_cents, balance_after_cents,
                    ref_table, ref_id, note
                ) VALUES (
                    {uid_cast}, 'topup', :amt, :bal_after, 'invoice_snapshots',
                    :ref, :note
                )
                """,
            ),
            {
                "uid": str(user_id),
                "amt": amount_cents,
                "bal_after": new_balance + monthly_after,
                "ref": external_order_id,
                "note": note or f"topup:{external_order_id or 'manual'}",
            },
        )
        logger.info(
            "wallet.topup user_id=%s amount=%s balance_after=%s",
            user_id,
            amount_cents,
            new_balance,
        )
        return new_balance


async def debit(
    session: AsyncSession,
    *,
    user_id: UUID,
    amount_cents: int,
    ref_table: str | None = None,
    ref_id: str | None = None,
    reason: str | None = None,
) -> int:
    """Debit ``amount_cents`` from the wallet — reverse of :func:`topup`.

    Used by the LS ``order_refunded`` handler when a wallet top-up is
    refunded: pull the cents back out of the user balance, decrement
    the lifetime topup metric, and write a paired ``refund_topup``
    ledger row with a negative amount so finance reconciliation matches
    the gross/net flow.

    Decrements ``wallet_balance_cents`` clamped to zero (an underwater
    user is logged but never raises — LS doesn't care about our
    bookkeeping; finance chases the customer separately). The lifetime
    topup column is decremented unconditionally so a topup→refund chain
    nets to zero in the lifetime metric.

    Args:
        session: Active :class:`AsyncSession`. Caller owns commit.
        user_id: UUID of the user.
        amount_cents: Refund amount (positive integer).
        ref_table: Audit pointer (usually ``"invoice_snapshots"``).
        ref_id: Audit pointer (usually the LS order id).
        reason: Free-form note for the ledger row.

    Returns:
        New ``wallet_balance_cents`` after the debit (>= 0).

    Raises:
        WalletError: Negative or zero amount.
    """
    # MT-72: this primitive landed late — the LS refund handler was
    # written against the contract before the implementation existed
    # and the broad except hid the AttributeError. Negative-amount
    # guard mirrors :func:`topup` for symmetry.
    if amount_cents <= 0:
        raise WalletError(f"debit must be positive, got {amount_cents}")

    # MT-580: bracket the row lock + UPDATE + ledger INSERT in one txn.
    async with lock_scope(session):
        # MT-527: idempotency by (kind, ref_id). LS may re-fire the same
        # refund (operator-issued + chargeback) with distinct
        # ``meta.webhook_id`` values; the inbox dedup gate cannot catch
        # the second delivery. A duplicate refund must not double-debit
        # the wallet or duplicate the lifetime metric movement.
        if ref_id is not None:
            existing = (
                await session.execute(
                    text(
                        "SELECT 1 FROM wallet_ledger "
                        " WHERE kind = 'refund_topup' "
                        "   AND ref_table = :rt AND ref_id = :ref "
                        f"   AND user_id = {_uid_cast(session)} "
                        " LIMIT 1",
                    ),
                    {
                        "rt": ref_table or "invoice_snapshots",
                        "ref": ref_id,
                        "uid": str(user_id),
                    },
                )
            ).first()
            if existing is not None:
                logger.info(
                    "wallet.debit.duplicate user_id=%s ref_id=%s",
                    user_id,
                    ref_id,
                )
                row = await _select_user_for_update(session, user_id)
                return int(row.get("wallet_balance_cents") or 0)
        user = await _select_user_for_update(session, user_id)
        balance = int(user.get("wallet_balance_cents") or 0)
        lifetime = int(user.get("wallet_lifetime_topup_cents") or 0)
        new_balance = max(0, balance - amount_cents)
        new_lifetime = max(0, lifetime - amount_cents)

        if balance < amount_cents:
            # Wallet was already spent down below the refund amount; we
            # write the partial reversal and surface a structured log
            # so finance can chase the gap. Do not raise.
            logger.warning(
                "billing.refund.wallet_underwater user_id=%s "
                "balance=%s amount=%s deficit=%s",
                user_id,
                balance,
                amount_cents,
                amount_cents - balance,
            )

        uid_cast = _uid_cast(session)
        await session.execute(
            text(
                f"""
                UPDATE users
                   SET wallet_balance_cents = :bal,
                       wallet_lifetime_topup_cents = :lt
                 WHERE id = {uid_cast}
                """,
            ),
            {
                "bal": new_balance,
                "lt": new_lifetime,
                "uid": str(user_id),
            },
        )
        monthly_after = int(user.get("monthly_credit_cents") or 0)
        await session.execute(
            text(
                f"""
                INSERT INTO wallet_ledger (
                    user_id, kind, amount_cents, balance_after_cents,
                    ref_table, ref_id, note
                ) VALUES (
                    {uid_cast}, 'refund_topup', :amt, :bal_after,
                    :ref_table, :ref_id, :note
                )
                """,
            ),
            {
                "uid": str(user_id),
                "amt": -amount_cents,
                "bal_after": new_balance + monthly_after,
                "ref_table": ref_table or "invoice_snapshots",
                "ref_id": ref_id,
                "note": reason or f"refund_topup:{ref_id or 'manual'}",
            },
        )
        logger.info(
            "wallet.debit user_id=%s amount=%s balance_after=%s",
            user_id,
            amount_cents,
            new_balance,
        )
        return new_balance


async def refund(
    session: AsyncSession,
    *,
    user_id: UUID,
    amount_cents: int,
    ref_table: str | None = None,
    ref_id: str | None = None,
    note: str | None = None,
) -> int:
    """Credit ``amount_cents`` back to wallet (reverse of a spend).

    Used by :mod:`core.scoring.with_quote` on LLM error: if the call
    failed after the wallet was decremented, refund the quote so the
    user does not pay for nothing.

    Args:
        session: Active :class:`AsyncSession`.
        user_id: UUID of the user.
        amount_cents: Refund amount (positive integer).
        ref_table: Audit pointer (usually ``"model_calls"``).
        ref_id: Audit pointer.
        note: Free-form note.

    Returns:
        New ``wallet_balance_cents`` after the credit.
    """
    if amount_cents <= 0:
        raise WalletError(f"refund must be positive, got {amount_cents}")

    # MT-580: bracket the row lock + UPDATE + ledger INSERT in one txn.
    async with lock_scope(session):
        user = await _select_user_for_update(session, user_id)
        new_balance = int(user.get("wallet_balance_cents") or 0) + amount_cents
        uid_cast = _uid_cast(session)
        await session.execute(
            text(
                f"""
                UPDATE users
                   SET wallet_balance_cents = :bal
                 WHERE id = {uid_cast}
                """,
            ),
            {"bal": new_balance, "uid": str(user_id)},
        )
        monthly_after = int(user.get("monthly_credit_cents") or 0)
        await session.execute(
            text(
                f"""
                INSERT INTO wallet_ledger (
                    user_id, kind, amount_cents, balance_after_cents,
                    ref_table, ref_id, note
                ) VALUES (
                    {uid_cast}, 'refund', :amt, :bal_after,
                    :ref_table, :ref_id, :note
                )
                """,
            ),
            {
                "uid": str(user_id),
                "amt": amount_cents,
                "bal_after": new_balance + monthly_after,
                "ref_table": ref_table,
                "ref_id": ref_id,
                "note": note or "refund:llm_error",
            },
        )
        logger.info(
            "wallet.refund user_id=%s amount=%s balance_after=%s",
            user_id,
            amount_cents,
            new_balance,
        )
        return new_balance


def list_models() -> list[str]:
    """Return the catalog slug list — convenience for routes."""
    return list(CATALOG.keys())


def is_wallet_empty_for_paid(
    *,
    plan: str | None,
    wallet_balance_cents: int | None,
    monthly_credit_cents: int | None,
) -> bool:
    """Return ``True`` when a paid-plan user has no spendable balance.

    MT-888: powers the front-end "Top up to keep going" banner gate.
    Free-plan users never see the banner — paid scoring is plan-gated
    long before wallet enters the picture (see :func:`quote_call`'s
    L3 strict rule). Plus / Pro users with both monthly_credit AND
    wallet_balance at zero cannot complete the next paid call and
    should be prompted to top up before they hit a silent batch
    failure (the bug this gate closes).
    """
    if plan not in {"plus", "pro"}:
        return False
    if (wallet_balance_cents or 0) > 0:
        return False
    return (monthly_credit_cents or 0) <= 0


async def consume_for_completion(
    session: AsyncSession,
    *,
    user_id: UUID | str,
    kind: str,
    model_used: str,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    or_generation_id: str | None = None,
) -> ChargeReceipt | None:
    """Post-call wallet debit for non-scoring runtime LLM completions.

    MT-28 / MT-230: every runtime LLM call site outside the scoring flow
    (archetype classifier, ``/settings/auto_profile``, settings file
    generator) MUST debit the caller's wallet so L3 attribution lands in
    ``model_calls`` and the catalog floor (MT-560) is honoured.

    The catalog row determines whether the call is free (no debit, audit
    row only) or paid (debit + ledger). Free × free is the typical happy
    path for these surfaces. The wrapper tolerates :class:`PlanGated` /
    :class:`InsufficientFunds` defensively: the LLM has already returned
    a result, so we log the breach loudly (it is an MT-23 layer escape)
    and return ``None`` — refusing to error 5xx after a successful
    completion would just hide the fact from the user without recovering
    the cost.

    Args:
        session: Active :class:`AsyncSession`. Caller commits.
        user_id: UUID of the calling user.
        kind: Free-form string tag (e.g. ``"archetype_classifier"``,
            ``"auto_profile"``, ``"settings_generate"``) — surfaces in
            the structured log so the cost canary can group spend by
            surface.
        model_used: The slug the chain actually answered with — this
            is what we charge.
        prompt_tokens: Provider-reported prompt token count (audit only).
        completion_tokens: Provider-reported completion token count.
        or_generation_id: OR generation id for cost lookup; not always
            available on the text-chain path (it returns only the model
            slug + token total). When ``None`` ``consume_call`` falls
            back to the catalog rack rate.

    Returns:
        The :class:`ChargeReceipt` from :func:`consume_call`, or
        ``None`` when the call was structurally refused (plan-gated /
        unaffordable) AFTER the LLM had already run.
    """
    try:
        uid = user_id if isinstance(user_id, UUID) else UUID(str(user_id))
    except (ValueError, AttributeError):
        # Non-UUID actor (admin email slug from CLI / legacy fallbacks).
        # Log + skip: every wallet primitive keys on UUID, and a slug
        # caller is by construction outside per-user billing today.
        logger.warning(
            "wallet.consume_for_completion.skip_non_uuid kind=%s actor=%r",
            kind,
            user_id,
        )
        return None

    try:
        receipt = await consume_call(
            session=session,
            user_id=uid,
            model=model_used,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            or_generation_id=or_generation_id,
            job_id=None,
        )
    except PricingError:
        # Model slug not in catalog (an OR auto-routing alias the tenant
        # pinned in their user_settings, or a synthetic test fixture).
        # We cannot price what we cannot recognise — log + skip so the
        # request still succeeds. Cost canary surfaces unattributed
        # master-key spend separately so the gap remains observable.
        logger.warning(
            "wallet.consume_for_completion.unknown_model kind=%s user_id=%s model=%s",
            kind,
            uid,
            model_used,
        )
        return None
    except (PlanGated, PlanCapExceeded, InsufficientFunds) as exc:
        # MT-23 layer escape: the LLM ran successfully on a model the
        # caller's plan or wallet cannot pay for. The OR sub-key cap
        # (L4) should have refused the wire call earlier; if the wire
        # answered, L4 is also bypassed. Log CRITICAL so the operator
        # sees the breach immediately on the cost-canary dashboard.
        logger.critical(
            "wallet.consume_for_completion.plan_escape "
            "kind=%s user_id=%s model=%s reason=%s",
            kind,
            uid,
            model_used,
            exc.__class__.__name__,
        )
        return None
    except WalletError:
        logger.exception(
            "wallet.consume_for_completion.failed kind=%s user_id=%s model=%s",
            kind,
            uid,
            model_used,
        )
        return None
    logger.info(
        "wallet.consume_for_completion kind=%s user_id=%s model=%s "
        "charged=%s actual=%s",
        kind,
        uid,
        model_used,
        receipt.charged_cents,
        receipt.actual_cents,
    )
    return receipt


__all__ = [
    "ChargeReceipt",
    "InsufficientFunds",
    "PlanCapExceeded",
    "PlanGated",
    "PricingError",
    "WalletError",
    "WalletQuote",
    "consume_call",
    "consume_for_completion",
    "debit",
    "is_wallet_empty_for_paid",
    "list_models",
    "quote_call",
    "refund",
    "topup",
]
