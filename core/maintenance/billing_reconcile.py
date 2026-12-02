"""Daily billing-provider drift detection (MT-13).

Runs once a day at 02:00 UTC. Reads the active subscriptions from the
billing provider (Lemon Squeezy via ``core.billing.lemonsqueezy``) and
diffs them against ``users.billing_subscription_id`` to surface gaps
the webhook flow missed.

NEVER mutates state — this is a drift detector, not a corrector. The
webhook flow (MT-09) is the only sanctioned path to update plan state;
this job only emits structured-log lines so the operator can audit the
gap manually.

Defensive import: when ``core.billing.lemonsqueezy`` is not present in
the worktree (MT-09 not yet merged), the module logs the missing
contract at boot and the scheduled job becomes a no-op. The maintenance
scheduler still ticks; the run row records ``rows_touched=0``.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


# Defensive import — MT-09 may not be merged yet. The boot log line is
# emitted on the import failure path so operators see the gap clearly.
try:
    from core.billing.lemonsqueezy import (  # type: ignore[import-not-found]
        reconcile_active_subscriptions as _reconcile_active_subscriptions,
    )

    _LEMONSQUEEZY_AVAILABLE = True
except Exception as _exc:
    _LEMONSQUEEZY_AVAILABLE = False
    log.info(
        "maintenance.billing_reconcile.no_provider "
        "reason=lemonsqueezy_module_missing detail=%s",
        _exc,
    )

    async def _reconcile_active_subscriptions(  # type: ignore[no-redef]
        session: AsyncSession,
    ) -> int:
        """Fallback no-op when MT-09 is not in the tree."""
        return 0


@dataclass(slots=True)
class BillingReconcileStats:
    """Result of a single :func:`run_billing_reconcile` pass."""

    rows_touched: int = 0
    available: bool = True


async def run_billing_reconcile(
    session: AsyncSession,
) -> BillingReconcileStats:
    """Run a single billing drift-detection pass.

    Delegates to :func:`core.billing.lemonsqueezy.reconcile_active_subscriptions`
    when the module is in the tree; otherwise returns a zero-state
    snapshot so the scheduler can still tick.

    Args:
        session: live :class:`AsyncSession`.

    Returns:
        :class:`BillingReconcileStats`.
    """
    if not _LEMONSQUEEZY_AVAILABLE:
        log.info("maintenance.billing_reconcile.skip reason=provider_missing")
        return BillingReconcileStats(rows_touched=0, available=False)

    # MT-885: surface any user with a stale BYOK key (plan != 'pro' but
    # user_settings.openrouter_api_key IS NOT NULL).  This is a drift
    # indicator only — no auto-correction, per MT-885 out-of-scope note.
    try:
        from sqlalchemy import text as _text

        stale_rows = (
            await session.execute(
                _text(
                    "SELECT u.id, u.plan "
                    "  FROM users u "
                    "  JOIN user_settings us ON us.user_id = u.id "
                    " WHERE u.plan != 'pro' "
                    "   AND us.openrouter_api_key IS NOT NULL "
                    "   AND us.openrouter_api_key != '' "
                    " LIMIT 500",
                ),
            )
        ).fetchall()
        if stale_rows:
            log.warning(
                "maintenance.billing_reconcile.byok_stale_keys count=%d "
                "— users with BYOK set but plan != pro; triage via "
                "user_settings.openrouter_api_key",
                len(stale_rows),
            )
            for row in stale_rows:
                log.warning(
                    "maintenance.billing_reconcile.byok_stale_key "
                    "user_id=%s plan=%s",
                    row[0],
                    row[1],
                )
    except Exception:
        log.debug("maintenance.billing_reconcile.byok_check_failed", exc_info=True)

    rows = await _reconcile_active_subscriptions(session)
    # MT-79: ``_reconcile_active_subscriptions`` was upgraded from
    # ``int`` to a counters dict ``{checked, drift, errors}`` in MT-13
    # but this caller stayed on the old contract. ``int({...})`` raises
    # TypeError, the scheduler swallows it, and the daily drift counter
    # never increments. Surface the full dict in the structured log so
    # operator dashboards can graph drift / errors / checked separately.
    if isinstance(rows, dict):
        n = int(rows.get("drift", 0) or 0)
        log.info(
            "maintenance.billing_reconcile.done drift_events=%d checked=%d errors=%d",
            n,
            int(rows.get("checked", 0) or 0),
            int(rows.get("errors", 0) or 0),
        )
    else:
        n = int(rows or 0)
        log.info("maintenance.billing_reconcile.done drift_events=%d", n)
    return BillingReconcileStats(rows_touched=n, available=True)


__all__ = ("BillingReconcileStats", "run_billing_reconcile")
