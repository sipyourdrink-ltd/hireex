"""Monthly credit refill cron (MT-13 + MT-08 + MT-16 real body).

Runs hourly at minute :05. Finds users whose
``monthly_credit_resets_at < now()``, INCREMENTS their
``monthly_credit_cents`` by the plan-defined grant (up to the plan's
rollover cap — MT-886 Option A), advances ``monthly_credit_resets_at``
by 30 days, resets ``pro_taster_quota_used_in_cycle`` to 0, and writes a
``monthly_credit_refill`` row to ``wallet_ledger``.

MT-16 ships the wallet substrate this job writes to; the cron stays
in MT-13 (this module is plugged into the APScheduler in
:mod:`core.maintenance.scheduler`). The defensive ``information_schema``
guard remains — operators re-running with an older DB still see a
``monthly_credit.skip`` log line instead of a 500.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from typing import TYPE_CHECKING

from sqlalchemy import text

from core.billing.plans import DEFAULT_PLANS

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

# Cycle length in days — fixed at 30 (calendar-month is fuzzy across
# 28/29/30/31-day months; 30-day cycles keep the math monotonic and
# match the Stripe ``interval_count=30 day`` configuration).
_CYCLE_DAYS: int = 30


@dataclass(slots=True)
class MonthlyCreditStats:
    """Result of a single :func:`run_monthly_credit_refill` pass."""

    rows_touched: int = 0
    skipped: bool = False


async def _column_exists(
    session: AsyncSession,
    table: str,
    column: str,
) -> bool:
    """Return ``True`` iff ``column`` exists on ``table``.

    Tries Postgres ``information_schema.columns`` first, falls back to
    sqlite's ``PRAGMA table_info`` for unit-test fixtures.
    """
    try:
        res = await session.execute(
            text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_name = :t AND column_name = :c",
            ),
            {"t": table, "c": column},
        )
        return res.first() is not None
    except Exception:
        try:
            # ``PRAGMA`` cannot be parametrised; safe to interpolate
            # the table name because callers pass static identifiers.
            res = await session.execute(
                text(f"PRAGMA table_info({table})"),
            )
            return any(row[1] == column for row in res.fetchall())
        except Exception:
            return False


async def run_monthly_credit_refill(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> MonthlyCreditStats:
    """Refill wallets and reset Pro-taster quotas for users whose cycle has elapsed.

    Args:
        session: live :class:`AsyncSession`. Caller owns the transaction.
        now: clock override.

    Returns:
        :class:`MonthlyCreditStats` with the count of users touched.
    """
    eval_now = now or datetime.now(UTC)
    stats = MonthlyCreditStats()

    # MT-16 contract guard.
    if not await _column_exists(session, "users", "monthly_credit_resets_at"):
        log.info(
            "monthly_credit.skip reason=column_missing "
            "table=users column=monthly_credit_resets_at",
        )
        stats.skipped = True
        return stats

    # MT-16 substrate guard — the wallet substrate ships with 0010.
    has_monthly_cents = await _column_exists(
        session,
        "users",
        "monthly_credit_cents",
    )
    has_wallet_balance = await _column_exists(
        session,
        "users",
        "wallet_balance_cents",
    )
    has_ledger = await _column_exists(session, "wallet_ledger", "id")

    refilled_user_ids: list[str] = []
    for slug, entry in DEFAULT_PLANS.items():
        # MT-16 real body: collect the affected user ids first so we can
        # write per-user ledger rows for the audit trail. The plan loop
        # keeps each user's allowance correct; the SET clause is safe
        # because every fragment is a module-local literal.
        # MT-75: also project the prior ``monthly_credit_resets_at`` so
        # we can advance ``next_reset = old_reset + CYCLE_DAYS`` per row.
        # The previous formula (``eval_now + timedelta(...)``) compounded
        # cron jitter into the cycle clock — over 12 cycles a Plus user
        # paid for 12 monthly refills but received only ~11.95 because
        # the reset slipped forward by minutes per run.
        select_sql = text(
            """
            SELECT id, COALESCE(wallet_balance_cents, 0) AS bal,
                   COALESCE(monthly_credit_cents, 0)     AS mc,
                   monthly_credit_resets_at              AS old_reset
              FROM users
             WHERE plan = :plan
               AND monthly_credit_resets_at IS NOT NULL
               AND monthly_credit_resets_at < :now
            """,
        )
        select_params: dict[str, object] = {
            "plan": slug,
            "now": eval_now,
        }
        rows = (await session.execute(select_sql, select_params)).mappings().all()
        if not rows:
            continue

        # MT-75: per-row UPDATE so each user's ``next_reset`` is anchored
        # on their own ``old_reset`` — no shared ``eval_now`` drift.
        # When ``now - old_reset > 2 cycles`` the cron was down for >1
        # cycle; skip the catch-up and re-anchor on ``now`` so we don't
        # mint a 60-day-old "next reset" that fires immediately on the
        # next run. Each row's resilience to cron downtime is local.
        # MT-572: track which rows actually got UPDATE'd. Pre-fix the
        # post-loop ledger insert iterated over every SELECT row — even
        # the ones where ``old_reset`` was NULL or malformed — so a
        # malformed-timestamp user got a fresh ledger row every cron
        # tick (and the books inflated forever because the row never
        # advanced its cycle clock).
        n = 0
        updated_rows: list[dict[str, object]] = []
        max_lag = timedelta(days=_CYCLE_DAYS * 2)
        for r in rows:
            old_reset = r["old_reset"]
            if old_reset is None:
                continue
            # sqlite returns TIMESTAMP as ISO-string; postgres returns a
            # ``datetime``. Normalise so timedelta math works portably.
            if isinstance(old_reset, str):
                try:
                    old_reset = datetime.fromisoformat(
                        old_reset.replace("Z", "+00:00"),
                    )
                except ValueError:
                    log.warning(
                        "monthly_credit.bad_reset_ts user_id=%s value=%r",
                        r["id"],
                        old_reset,
                    )
                    continue
            if old_reset.tzinfo is None:
                old_reset = old_reset.replace(tzinfo=UTC)
            # MT-528: account for missed cycles when the cron was down.
            # ``lag.days // _CYCLE_DAYS`` counts FULL missed cycles (a
            # lag of 35d → 1 missed cycle in addition to the current
            # one, so credit 2; a lag of 65d → 2 missed cycles, so
            # credit 3 but capped at 2 to bound the make-good).
            # Capped at 2× even on long gaps so a single paying user
            # can never receive more than 2× the plan allowance from
            # the catch-up sweep (operator can issue a manual top-up
            # if the actual gap was longer).
            lag = eval_now - old_reset
            lag_days = lag.days
            cycles_to_compensate = max(
                1,
                min(2, 1 + (lag.days // _CYCLE_DAYS)),
            )
            preserve_taster = lag > timedelta(days=_CYCLE_DAYS)
            if lag > max_lag:
                next_reset_for_row = eval_now + timedelta(days=_CYCLE_DAYS)
                log.warning(
                    "monthly_credit.skipped_cycle user_id=%s lag_days=%d",
                    r["id"],
                    lag_days,
                )
            else:
                next_reset_for_row = old_reset + timedelta(
                    days=_CYCLE_DAYS * cycles_to_compensate,
                )
            if preserve_taster:
                # Lag recovery: preserve the cycle counter so the decay
                # cliff still bites and the user does not get free
                # cycle-1 tasters for missed cycles. ``cycles`` >= 2 here.
                log.warning(
                    "monthly_credit.lag_recovery user_id=%s cycles=%d",
                    r["id"],
                    cycles_to_compensate,
                )
            # MT-886 Option A: increment unused credit up to the rollover
            # cap rather than resetting. Compute the new value in Python
            # so the expression is portable across Postgres and SQLite.
            old_mc = int(r["mc"] or 0)
            grant = entry.monthly_credit_cents * cycles_to_compensate
            cap = entry.monthly_credit_rollover_cap_cents
            new_mc = min(old_mc + grant, cap) if cap > 0 else old_mc + grant
            actual_added = new_mc - old_mc

            set_clauses = ["monthly_credit_resets_at = :next_reset"]
            if not preserve_taster:
                set_clauses.append("pro_taster_quota_used_in_cycle = 0")
            if has_monthly_cents:
                set_clauses.append("monthly_credit_cents = :new_mc")
            update_sql = text(
                "UPDATE users "  # noqa: S608 — static SET fragments.
                f"   SET {', '.join(set_clauses)} "
                " WHERE id = :uid",
            )
            update_params: dict[str, object] = {
                "uid": str(r["id"]),
                "next_reset": next_reset_for_row,
                "new_mc": new_mc,
            }
            result = await session.execute(update_sql, update_params)
            row_count = int(result.rowcount or 0)
            if row_count > 0:
                n += row_count
                updated_rows.append({**dict(r), "new_mc": new_mc, "actual_added": actual_added})
        stats.rows_touched += n

        # MT-572: ledger insert only for rows the UPDATE actually
        # touched. Pre-fix the loop walked every SELECT row, so a
        # malformed-timestamp user (skipped by the UPDATE branch) still
        # got a ledger row every cron tick with no matching wallet
        # mutation — books inflated forever.
        if has_ledger and entry.monthly_credit_cents > 0:
            for r in updated_rows:
                bal = int(r["bal"] or 0) if has_wallet_balance else 0
                # MT-886: record the actual amount added this cycle (may be
                # less than the grant when the rollover cap bites). The
                # balance_after reflects wallet + new monthly credit total.
                amt = int(r["actual_added"])
                balance_after = bal + int(r["new_mc"])
                if amt <= 0:
                    continue
                await session.execute(
                    text(
                        """
                        INSERT INTO wallet_ledger (
                            user_id, kind, amount_cents,
                            balance_after_cents, note
                        ) VALUES (
                            :uid, 'monthly_credit_refill', :amt,
                            :bal_after, :note
                        )
                        """,
                    ),
                    {
                        "uid": str(r["id"]),
                        "amt": amt,
                        "bal_after": balance_after,
                        "note": f"monthly_credit_refill:{slug}",
                    },
                )

        # MT-23 / MT-572: collect ONLY the refilled (= UPDATEd) IDs so
        # we sync OR sub-key caps for users whose state actually moved.
        for r in updated_rows:
            refilled_user_ids.append(str(r["id"]))

        if n:
            log.info(
                "monthly_credit.refilled plan=%s count=%d credit_cents=%d",
                slug,
                n,
                entry.monthly_credit_cents,
            )

    # MT-23: post-refill OR sub-key resync — keeps the L4 cap aligned
    # with the new monthly_credit_cents. Best-effort; drift is caught
    # by the daily cost canary cron.
    await _sync_or_limit_for_users(session, refilled_user_ids)

    log.info("monthly_credit.done rows_touched=%d", stats.rows_touched)
    return stats


async def _sync_or_limit_for_users(
    session: AsyncSession,
    user_ids: list[str],
) -> None:
    """Best-effort OR sub-key resync for the refilled users (MT-23 L4).

    Called post-refill so each user's per-key OpenRouter cap reflects
    the new ``monthly_credit_cents``. Failures are logged and swallowed
    — the daily reconcile sweep catches OR-side drift.
    """
    if not user_ids:
        return
    # Lazy imports — cost_guard pulls openrouter (httpx); keep the
    # module-level imports cheap for the test sandbox.
    from types import SimpleNamespace

    from core.billing.cost_guard import sync_user_or_limit

    for uid in user_ids:
        try:
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT id, plan, wallet_balance_cents, "
                            "       monthly_credit_cents, openrouter_key_hash "
                            "  FROM users WHERE id = :uid",
                        ),
                        {"uid": str(uid)},
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                continue
            user_view = SimpleNamespace(
                id=str(row["id"]),
                plan=row["plan"],
                wallet_balance_cents=int(row["wallet_balance_cents"] or 0),
                monthly_credit_cents=int(row["monthly_credit_cents"] or 0),
                openrouter_key_hash=row["openrouter_key_hash"],
            )
            await sync_user_or_limit(session, user_view)
        except Exception:
            log.exception(
                "monthly_credit.or_limit_sync_failed user_id=%s",
                uid,
            )


__all__ = ("MonthlyCreditStats", "run_monthly_credit_refill")
