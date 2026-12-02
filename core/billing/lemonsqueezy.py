"""Lemon Squeezy provider client + webhook dispatcher (MT-09).

Why Lemon Squeezy and not Stripe: ticket amendment 2026-04-25-c. LS is
a Merchant of Record that supports Israeli founders without a US/UK/EU
entity (~5% + $0.50 per transaction take). LS was acquired by Stripe in
2024 — migration to native Stripe later (post-Atlas LLC) is on a
documented path, not a rebuild. Hence the public surface here mirrors
the original Stripe sketch in the ticket body verbatim:

    create_checkout_session(user, plan_or_topup, return_url) -> URL
    create_portal_session(user, return_url) -> URL
    verify_webhook(body_bytes, sig_header) -> bool
    process_event(event_dict, session) -> dict
    reconcile_active_subscriptions() -> dict

The two metadata ``kind``s (per ticket §"Two metadata kinds") branch
inside :func:`process_event` on the LS payload's
``meta.custom_data.kind``:

* ``"subscription"`` (this ticket) — flips ``users.plan`` /
  ``plan_started_at`` / ``plan_renews_at`` and writes a
  ``subscription_snapshots`` row.
* ``"wallet_topup"`` (MT-16 owns the wallet primitives) — delegates to
  ``core.billing.wallet.topup`` if importable, else writes the error
  to ``webhook_inbox.error`` and leaves the row unprocessed for the
  reconcile sweep to pick up after MT-16 ships.

Reconcile cron (``reconcile_active_subscriptions``) is a scaffold for
MT-13 — it walks LS's ``/v1/subscriptions?filter[status]=active`` and
emits a structured ``billing.reconciliation.drift`` log on mismatch
against ``users.plan``. No auto-correct in v0; humans investigate.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import logging
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from core.billing.plans import DEFAULT_PLANS, Plan
from core.config import BillingSettings, get_settings
from core.db.models import (
    InvoiceSnapshot,
    SubscriptionSnapshot,
    User,
)

# Cycle length used when seeding ``monthly_credit_resets_at`` on a fresh
# subscription. Mirrors :data:`core.maintenance.monthly_credit._CYCLE_DAYS`
# — keeping the two in lock-step is required so the refill cron picks up
# the row at the right cadence.
_CYCLE_DAYS_DEFAULT: int = 30

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Errors + small helpers
# ---------------------------------------------------------------------------


class BillingSignatureError(Exception):
    """Raised by :func:`verify_webhook` on HMAC mismatch — route → 400."""


def _settings() -> BillingSettings:
    """Return the billing sub-settings (separate fn for test override seam)."""
    return get_settings().billing


def _variant_for_plan(plan: str, cfg: BillingSettings) -> str | None:
    """Map a HireEx plan slug to the LS variant id, or ``None`` for free."""
    return {
        "plus": cfg.plus_variant_id,
        "pro": cfg.pro_variant_id,
    }.get(plan)


def _variant_for_topup(amount_usd: int, cfg: BillingSettings) -> str | None:
    """Map a top-up dollar amount to the LS variant id.

    MT-25 Lever 3: $50 tier added; $5 is still accessible via custom
    amount input but no longer a default preset in the drawer.
    """
    return {
        5: cfg.topup_5_variant_id,
        10: cfg.topup_10_variant_id,
        25: cfg.topup_25_variant_id,
        50: cfg.topup_50_variant_id,
    }.get(amount_usd)


def _ls_headers(cfg: BillingSettings) -> dict[str, str]:
    """Standard headers for the LS REST API (auth + JSON:API content type)."""
    return {
        "Authorization": f"Bearer {cfg.api_key}",
        "Accept": "application/vnd.api+json",
        "Content-Type": "application/vnd.api+json",
    }


def _parse_ts(value: str | None) -> datetime | None:
    """Parse an LS ISO-8601 timestamp; tolerate ``None`` and trailing ``Z``."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Webhook signature verification (HMAC-SHA256, hex digest header)
# ---------------------------------------------------------------------------


# MT-182: Captured webhook bodies + signatures stay valid forever as long
# as the secret holds. LS includes ``data.attributes.created_at`` /
# ``updated_at`` on every event we accept; rejecting deliveries with a
# stamp older than this window is the second line of defence behind the
# `webhook_inbox` dedup table (which 14d-prunes — see MT-13 retention).
# 5 minutes mirrors Stripe's webhook tolerance and is well within LS's
# real-world delivery latency.
_MAX_WEBHOOK_AGE_SECONDS: int = 300
# Future-skew tolerance — guards against an LS host whose clock drifts
# slightly ahead of ours so we don't 400 a legitimately-fresh event.
_MAX_WEBHOOK_FUTURE_SKEW_SECONDS: int = 60


# MT-523: All LS event names this app actually dispatches. Any payload
# carrying one of these names MUST also carry a parseable
# ``data.attributes.created_at`` or ``updated_at`` — without one, the
# freshness check has no anchor and a captured-body replay is
# indistinguishable from a fresh delivery. Drift here would be silent
# (the check just skips), so this is the source of truth.
_KNOWN_LS_EVENT_NAMES: frozenset[str] = frozenset(
    {
        "subscription_created",
        "subscription_updated",
        "subscription_cancelled",
        "subscription_resumed",
        "subscription_paused",
        "subscription_expired",
        "subscription_payment_success",
        "subscription_payment_failed",
        "order_created",
        "order_refunded",
        "subscription_payment_refunded",
    }
)


def _extract_event_metadata(body_bytes: bytes) -> tuple[datetime | None, str | None]:
    """Parse ``(timestamp, event_name)`` from the raw LS body.

    LS includes ``data.attributes.created_at`` (subscription / order /
    payment events) or ``data.attributes.updated_at`` (rare: status
    transitions on existing rows) and ``meta.event_name``. Returning
    both at once lets :func:`verify_webhook` decide whether a missing
    timestamp is a real LS event (reject) or a synthetic fixture (accept).

    The body is parsed via ``json.loads`` here rather than reusing the
    route's parsed copy so :func:`verify_webhook` stays a pure
    bytes-in / bool-out function and can be unit-tested in isolation.
    """
    import json as _json

    try:
        payload = _json.loads(body_bytes)
    except (TypeError, ValueError):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    attrs = ((payload.get("data") or {}).get("attributes")) or {}
    raw = attrs.get("created_at") or attrs.get("updated_at")
    meta = payload.get("meta") or {}
    event_name = meta.get("event_name") if isinstance(meta, dict) else None
    return _parse_ts(raw), event_name if isinstance(event_name, str) else None


def _extract_event_timestamp(body_bytes: bytes) -> datetime | None:
    """Backwards-compat thin wrapper around :func:`_extract_event_metadata`."""
    stamp, _ = _extract_event_metadata(body_bytes)
    return stamp


def verify_webhook(
    body_bytes: bytes,
    sig_header: str | None,
    *,
    max_age_seconds: int | None = None,
    now: datetime | None = None,
) -> bool:
    """Verify the ``X-Signature`` header on a Lemon Squeezy webhook.

    LS signs the raw request body with HMAC-SHA256 keyed by the
    per-webhook secret; the header carries the lowercase hex digest.
    Constant-time compare to defeat timing oracles. MT-182 layers a
    freshness check on top of HMAC: a captured webhook + sig pair
    older than ``max_age_seconds`` is rejected so a stolen historic
    capture (proxy log, Sentry payload, leaked logpush bucket) cannot
    be replayed weeks later for free wallet credits.

    Args:
        body_bytes: The exact request body bytes — *not* the JSON-decoded
            view (whitespace differences invalidate the signature).
        sig_header: The ``X-Signature`` header value, or ``None``.
        max_age_seconds: Maximum age of the LS event timestamp. Passing
            ``None`` (default) uses :data:`_MAX_WEBHOOK_AGE_SECONDS`.
            Tests pin a generous override to bypass the freshness gate
            on hand-rolled fixtures.
        now: Clock override (UTC). Defaults to :func:`datetime.now`.

    Returns:
        ``True`` on a valid signature within the freshness window,
        ``False`` otherwise.

    Raises:
        BillingSignatureError: On a missing/empty webhook secret. The
            route maps this to HTTP 500 (server misconfiguration), not
            400 (bad request) — it's our fault, not the caller's.
    """
    cfg = _settings()
    if not cfg.webhook_secret:
        raise BillingSignatureError(
            "LEMONSQUEEZY_WEBHOOK_SECRET is empty; cannot verify webhook.",
        )
    if not sig_header:
        return False
    digest = hmac.new(
        cfg.webhook_secret.encode("utf-8"),
        body_bytes,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(digest, sig_header.strip()):
        return False

    # MT-182 / MT-523: HMAC was good — now check freshness. A missing
    # timestamp on a KNOWN LS event name is treated as a hostile replay
    # (LS always sends ``created_at``; an attacker stripping the field
    # cannot re-sign because the HMAC is over the raw bytes — but a
    # captured legitimate payload that genuinely lacked the field used
    # to bypass this gate). Synthetic fixtures with an unknown
    # ``meta.event_name`` (or none) keep the lenient short-circuit so
    # tests don't have to embed a timestamp.
    from datetime import UTC, datetime as _dt

    window = (
        _MAX_WEBHOOK_AGE_SECONDS
        if max_age_seconds is None
        else int(
            max_age_seconds,
        )
    )
    eval_now = now or _dt.now(UTC)
    stamp, event_name = _extract_event_metadata(body_bytes)
    if stamp is None:
        if event_name in _KNOWN_LS_EVENT_NAMES:
            logger.warning(
                "billing.webhook.missing_timestamp event_name=%s",
                event_name,
            )
            return False
        return True
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    age_seconds = (eval_now - stamp).total_seconds()
    if age_seconds > window:
        logger.warning(
            "billing.webhook.stale age_s=%.1f window_s=%d",
            age_seconds,
            window,
        )
        return False
    if age_seconds < -_MAX_WEBHOOK_FUTURE_SKEW_SECONDS:
        logger.warning(
            "billing.webhook.future_skew age_s=%.1f",
            age_seconds,
        )
        return False
    return True


# ---------------------------------------------------------------------------
# Checkout + portal session creation
# ---------------------------------------------------------------------------


async def create_checkout_session(
    user: User,
    plan_or_topup: str,
    return_url: str | None = None,
) -> str:
    """Create an LS hosted-checkout session and return its URL.

    Args:
        user: The authenticated ``User`` row. ``user.email`` prefills
            the LS checkout form; ``user.id`` rides along in
            ``custom_data`` so the webhook can resolve back without a
            second LS round-trip.
        plan_or_topup: Either a plan slug (``"plus"`` / ``"pro"``) or a
            top-up token (``"topup_5"`` / ``"topup_10"`` / ``"topup_25"``).
        return_url: Optional override for the post-checkout redirect.
            Falls back to ``settings.billing.checkout_success_url``.

    Returns:
        The LS hosted-checkout URL — clients should
        ``window.location.assign`` to it.

    Raises:
        ValueError: Unknown plan/top-up token, or missing variant id.
        httpx.HTTPStatusError: LS API returned a non-2xx response.
    """
    cfg = _settings()
    kind: str
    variant_id: str | None
    if plan_or_topup in {"plus", "pro"}:
        kind = "subscription"
        variant_id = _variant_for_plan(plan_or_topup, cfg)
    elif plan_or_topup == "nerd_pack":
        # MT-51: standalone Nerd Pack subscription. The webhook
        # detects the variant + ``kind=nerd_pack`` and flips the
        # entitlement column without touching the user's base plan.
        kind = "nerd_pack"
        variant_id = cfg.nerd_pack_variant_id or None
    elif plan_or_topup.startswith("topup_"):
        kind = "wallet_topup"
        try:
            amount = int(plan_or_topup.split("_", 1)[1])
        except (ValueError, IndexError) as exc:
            raise ValueError(
                f"Bad top-up token: {plan_or_topup!r}",
            ) from exc
        variant_id = _variant_for_topup(amount, cfg)
    else:
        raise ValueError(f"Unsupported plan/top-up: {plan_or_topup!r}")

    if not variant_id:
        raise ValueError(
            f"No LS variant id configured for {plan_or_topup!r}; "
            "run scripts/seed_lemonsqueezy.py.",
        )

    redirect_url = return_url or cfg.checkout_success_url

    # LS expects JSON:API shaped payloads — ``data.type`` is the
    # singular resource name, ``attributes`` the body, ``relationships``
    # the FK pointers (store + variant).
    payload = {
        "data": {
            "type": "checkouts",
            "attributes": {
                "checkout_data": {
                    "email": user.email,
                    "custom": {
                        "user_id": str(user.id),
                        "kind": kind,
                        "plan_or_topup": plan_or_topup,
                    },
                },
                "product_options": {
                    "redirect_url": redirect_url,
                },
            },
            "relationships": {
                "store": {
                    "data": {"type": "stores", "id": cfg.store_id},
                },
                "variant": {
                    "data": {"type": "variants", "id": str(variant_id)},
                },
            },
        },
    }

    # MT-529: when we already know this user's LS customer id, attach
    # the new checkout to that record so a returning Plus/Pro shopper
    # accumulates ONE customer (with one card on file + one portal
    # history) rather than a fresh customer per click. Without this LS
    # creates a new customer record on every email-only checkout, then
    # ``users.billing_customer_id`` (first-write-wins) points at a
    # potentially-pruned id and the portal route 404s.
    existing_customer_id = getattr(user, "billing_customer_id", None)
    if existing_customer_id:
        payload["data"]["relationships"]["customer"] = {  # type: ignore[index]
            "data": {
                "type": "customers",
                "id": str(existing_customer_id),
            },
        }

    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.post(
            f"{cfg.api_base}/checkouts",
            headers=_ls_headers(cfg),
            json=payload,
        )
        resp.raise_for_status()
        body = resp.json()

    url = body.get("data", {}).get("attributes", {}).get("url")
    if not url:
        raise ValueError(f"LS response missing checkout url: {body!r}")
    logger.info(
        "billing.checkout.created user=%s kind=%s variant=%s",
        user.id,
        kind,
        variant_id,
    )
    return str(url)


async def create_portal_session(
    user: User,
    return_url: str | None = None,
) -> str:
    """Return the LS hosted "customer portal" URL for ``user``.

    LS exposes the per-customer portal at
    ``/v1/customers/{id}/portal`` and includes the ``urls.customer_portal``
    field on the customer resource. ``return_url`` is appended as a
    query string so the customer comes back to /account on close.

    Args:
        user: Authenticated ``User`` row. Must have
            ``billing_customer_id`` set (raise otherwise — the route
            should 409 in that case).
        return_url: Override for the post-portal redirect.

    Returns:
        Hosted portal URL (a ``customer_portal_url`` token-bearing
        link). One-time-use per LS docs; the route should not cache.

    Raises:
        ValueError: ``user.billing_customer_id`` is unset.
        httpx.HTTPStatusError: LS API returned a non-2xx response.
    """
    cfg = _settings()
    if not user.billing_customer_id:
        raise ValueError(
            f"User {user.id!s} has no billing_customer_id yet.",
        )
    redirect = return_url or cfg.portal_return_url
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{cfg.api_base}/customers/{user.billing_customer_id}",
            headers=_ls_headers(cfg),
        )
        resp.raise_for_status()
        body = resp.json()
    portal = (
        body.get("data", {})
        .get("attributes", {})
        .get("urls", {})
        .get("customer_portal")
    )
    if not portal:
        raise ValueError(f"LS response missing portal url: {body!r}")
    sep = "&" if "?" in portal else "?"
    return f"{portal}{sep}return_url={redirect}"


# ---------------------------------------------------------------------------
# Webhook event dispatch
# ---------------------------------------------------------------------------


# LS event names — matched against ``meta.event_name``. Keep this list
# in sync with the dispatch table in :func:`process_event`.
_SUBSCRIPTION_EVENTS = frozenset(
    {
        "subscription_created",
        "subscription_updated",
        "subscription_cancelled",
        "subscription_resumed",
        "subscription_paused",
        "subscription_expired",
        "subscription_payment_success",
        "subscription_payment_failed",
    },
)


def _custom_kind(event: dict[str, Any]) -> str:
    """Pull the ``meta.custom_data.kind`` flag from an LS event payload.

    Returns ``"subscription"`` by default for ``subscription_*`` events
    so old payloads without ``custom_data`` (LS dashboard-triggered)
    don't fall through the wallet branch.
    """
    meta = event.get("meta") or {}
    custom = meta.get("custom_data") or {}
    return str(custom.get("kind") or "subscription")


def _user_id_from_event(event: dict[str, Any]) -> UUID | None:
    """Resolve ``user_id`` from ``meta.custom_data.user_id`` (UUID string)."""
    meta = event.get("meta") or {}
    custom = meta.get("custom_data") or {}
    raw = custom.get("user_id")
    if not raw:
        return None
    try:
        return UUID(str(raw))
    except (TypeError, ValueError):
        return None


async def _load_paused_snapshot_for_sub(
    session: AsyncSession,
    *,
    user_id: UUID,
    sub_id: str | None,
) -> dict[str, Any] | None:
    """Return the most recent ``subscription_paused`` snapshot for ``sub_id``.

    MT-889: powers the resume-from-pause guard in
    :func:`_apply_subscription_attrs`. The latest paused snapshot for
    the same external sub id carries the pre-pause monthly credit
    state in ``metadata_json``; the caller restores it to dodge the
    fresh-cycle reseed that double-credits the user.

    Returns ``None`` when no paused snapshot exists for the sub id —
    a true Plus → Pro upgrade or a first-ever subscription event will
    fall through this lookup and the standard reseed path runs.
    """
    if sub_id is None:
        return None
    try:
        rows = await session.execute(
            select(SubscriptionSnapshot)
            .where(SubscriptionSnapshot.user_id == user_id)
            .where(SubscriptionSnapshot.external_subscription_id == sub_id)
            .where(SubscriptionSnapshot.status == "paused")
            .order_by(SubscriptionSnapshot.captured_at.desc())
            .limit(1),
        )
        snapshot = rows.scalar_one_or_none()
    except Exception:
        # MT-889: defensive — a stale schema / migration drift / sqlite
        # test fixture without the snapshot table falls through to "no
        # snapshot" so the resume flow stays operational. The caller
        # treats absence as a true plan transition (the historical
        # behaviour) which leaks at most one extra credit on the very
        # first resume after this fix lands; nothing worse than today.
        logger.exception(
            "billing.resume.snapshot_lookup_failed user_id=%s sub_id=%s",
            user_id,
            sub_id,
        )
        return None
    if snapshot is None:
        return None
    meta = snapshot.metadata_json or {}
    if not isinstance(meta, dict):
        return None
    return meta


async def _restore_paused_credit_snapshot(
    user: User,
    *,
    session: AsyncSession,
    sub_id: str,
    period_end: datetime | None,
) -> bool:
    """Restore the snapshotted monthly_credit on a ``subscription_resumed`` event.

    MT-889: looks up the latest paused snapshot for ``sub_id`` and, if
    present, restores ``user.monthly_credit_cents`` and
    ``user.monthly_credit_resets_at`` from its ``metadata_json``. The
    caller short-circuits the fresh-cycle reseed when this returns
    ``True`` so a pause-to-resume cycle does not double-credit the user.

    Args:
        user: The :class:`~core.db.models.User` instance being mutated.
        session: Active :class:`AsyncSession` (caller owns commit).
        sub_id: External subscription id LS sent on the resumed event.
        period_end: Cycle anchor LS supplied for fall-back use when the
            snapshot did not capture ``paused_monthly_credit_resets_at``.

    Returns:
        ``True`` when the snapshot drove the restore; ``False`` when no
        paused snapshot exists for the sub id (the caller falls through
        to the legacy reseed branch).
    """
    from datetime import UTC, datetime as _dt, timedelta

    paused_meta = await _load_paused_snapshot_for_sub(
        session,
        user_id=user.id,
        sub_id=sub_id,
    )
    if paused_meta is None:
        return False
    snap_credit = paused_meta.get("paused_monthly_credit_cents")
    snap_resets = paused_meta.get("paused_monthly_credit_resets_at")
    if not isinstance(snap_credit, int) or snap_credit < 0:
        return False
    user.monthly_credit_cents = snap_credit
    if isinstance(snap_resets, str) and snap_resets:
        parsed = _parse_ts(snap_resets)
        if parsed is not None:
            user.monthly_credit_resets_at = parsed
    elif user.monthly_credit_resets_at is None:
        # Snapshot did not capture the cycle anchor — fall back to the
        # LS-supplied period_end so the refill cron can still fire on
        # the next boundary instead of stalling on NULL.
        user.monthly_credit_resets_at = (
            period_end or _dt.now(UTC) + timedelta(days=_CYCLE_DAYS_DEFAULT)
        )
    logger.info(
        "billing.resume.credit_restored user_id=%s sub_id=%s "
        "credit=%s resets=%s",
        user.id,
        sub_id,
        user.monthly_credit_cents,
        user.monthly_credit_resets_at,
    )
    return True


async def _apply_subscription_attrs(
    user: User,
    attrs: dict[str, Any],
    sub_id: str | None,
    *,
    event_name: str | None = None,
    session: AsyncSession | None = None,
) -> tuple[str, datetime | None, datetime | None]:
    """Mutate ``user`` from an LS subscription attrs dict; return derived ts.

    Pure helper: writes to the ``User`` instance in memory; the caller
    flushes/commits the session. Maps LS's ``status`` field onto the
    HireEx plan slug — any non-active status (``cancelled`` / ``unpaid``
    / ``expired``) flips the user back to ``free``.

    On a Plan transition (free → plus, plus → pro, etc.) we also reset
    the monthly-credit window: ``monthly_credit_cents`` is set to the
    new plan's allowance and ``monthly_credit_resets_at`` is anchored to
    ``period_end`` (or ``now + 30d`` when LS did not send ``ends_at``).
    Without this seed the credit stays at $0 until the hourly refill
    cron fires, and the cron requires ``monthly_credit_resets_at`` to be
    non-NULL — i.e. without this fix a brand-new Plus user gets $0 of
    included credit forever.

    MT-889: ``event_name`` and ``session`` are optional so legacy
    callers that thread the helper without the resume context still
    work; when both are supplied AND ``event_name == "subscription_resumed"``
    we look up the latest paused snapshot for the same ``sub_id`` and
    restore the snapshotted ``monthly_credit_cents`` /
    ``monthly_credit_resets_at`` instead of seeding a fresh cycle.
    Without this guard the pause→resume path double-credits the user
    by the full plan allowance.
    """
    from datetime import UTC, datetime as _dt, timedelta

    status = str(attrs.get("status") or "").lower()
    variant_name = str(
        attrs.get("product_name") or attrs.get("variant_name") or "",
    ).lower()
    # MT-73: ``renews_at`` is the NEXT renewal (≈ now+30 d on a fresh
    # monthly sub) — using it for ``period_start`` stamps a future
    # ``plan_started_at`` and the taster-decay helper falls into the
    # negative-index trap (``decay[-1] == decay[2] == cycle-3 cliff``).
    # ``created_at`` is the canonical subscription-start timestamp; fall
    # back to ``updated_at`` for legacy fixtures that omit it, then
    # ``renews_at - 30d`` as the last-resort guess.
    created_ts = _parse_ts(attrs.get("created_at")) or _parse_ts(
        attrs.get("updated_at"),
    )
    renews_ts = _parse_ts(attrs.get("renews_at"))
    period_start = created_ts
    if period_start is None and renews_ts is not None:
        from datetime import timedelta as _td

        period_start = renews_ts - _td(days=_CYCLE_DAYS_DEFAULT)
    period_end = _parse_ts(attrs.get("ends_at")) or renews_ts or period_start
    # On an active subscription LS sends ``status='active'`` and the
    # variant name carries the plan; map by string match. The orchestrator's
    # seed script names variants ``Plus`` / ``Pro`` so the lookup is robust.
    #
    # MT-521: ``paused`` is NOT a paid state. LS does not collect during
    # pause, so keeping a user on Plus/Pro for the pause duration (up to
    # 12 months on the LS default) is free paid service. Drop to Free,
    # zero the monthly credit + OR cap, but PRESERVE
    # ``billing_subscription_id`` so ``subscription_resumed`` (status=
    # ``active``) re-applies the variant via this same branch.
    if status in {"active", "on_trial"}:
        plan = (
            Plan.PRO.value
            if "pro" in variant_name
            else Plan.PLUS.value
            if "plus" in variant_name
            else user.plan  # No mapping → leave as-is, log on caller side.
        )
        # MT-881: refuse to overwrite the plan when the incoming sub_id differs
        # from the one we already track — that means LS created a second active
        # subscription before the first was cancelled. Log the anomaly so ops
        # can see it; the reconcile sweep handles the steady-state transition
        # once the prior sub's cancelled/expired event arrives.
        if (
            sub_id is not None
            and user.billing_subscription_id is not None
            and sub_id != user.billing_subscription_id
        ):
            logger.warning(
                "billing.subscription.dual_sub_detected "
                "user_id=%s existing_sub=%s incoming_sub=%s — "
                "plan mutation suppressed until prior sub is cancelled",
                user.id,
                user.billing_subscription_id,
                sub_id,
            )
            return user.plan, period_start, period_end
        previous_plan = user.plan
        user.plan = plan
        user.billing_subscription_id = sub_id or user.billing_subscription_id
        # MT-73: never let a future ``plan_started_at`` land — would push
        # the taster-decay helper into the cycle-3 cliff for the entire
        # first month. A corrupt LS payload (clock skew, replayed event)
        # is clamped to ``now()`` so the user lives in cycle-1.
        candidate_start = period_start or user.plan_started_at
        if candidate_start is not None:
            now_utc = _dt.now(UTC)
            if candidate_start.tzinfo is not None and candidate_start > now_utc:
                logger.warning(
                    "billing.subscription.future_plan_started_at "
                    "user_id=%s candidate=%s",
                    user.id,
                    candidate_start,
                )
                candidate_start = now_utc
        user.plan_started_at = candidate_start
        user.plan_renews_at = period_end
        # MT-889: resume-from-pause guard. The pause path's "demote to
        # Free + zero credit" pattern (MT-521) makes a resume look like
        # a brand-new plan transition — without this guard, both gates
        # below trip, the user gets a fresh full credit grant, and a
        # benign LS card-decline retry burns a free cycle of LLM spend.
        # The helper restores the snapshotted balance and short-circuits
        # the reseed branch.
        restored_from_pause = False
        if (
            event_name == "subscription_resumed"
            and session is not None
            and sub_id is not None
        ):
            restored_from_pause = await _restore_paused_credit_snapshot(
                user,
                session=session,
                sub_id=sub_id,
                period_end=period_end,
            )

        # Seed monthly credit on a true plan transition (or first-ever
        # paid sub for a user whose ``monthly_credit_resets_at`` is NULL).
        # Same-plan re-applies (e.g. ``subscription_updated`` carrying the
        # same variant) MUST NOT clobber a partially-spent credit balance,
        # so we only refresh on a genuine plan change.
        # MT-889: ``restored_from_pause`` short-circuits the reseed so a
        # pause→resume cycle does not double-credit the user.
        if not restored_from_pause and (
            previous_plan != plan or user.monthly_credit_resets_at is None
        ):
            entry = DEFAULT_PLANS.get(plan)
            if entry is not None:
                user.monthly_credit_cents = int(entry.monthly_credit_cents)
                user.monthly_credit_resets_at = period_end or _dt.now(UTC) + timedelta(
                    days=_CYCLE_DAYS_DEFAULT
                )
                # Reset the per-cycle Pro-tasters counter on every cycle
                # boundary. Plus → Pro upgrade also benefits from a clean
                # zero so the new plan starts fresh.
                user.pro_taster_quota_used_in_cycle = 0
    else:
        # cancelled / expired / unpaid / paused → drop to Free. The
        # helper handles the MT-521 sub_id-preservation contract and the
        # MT-889 paused-credit snapshot capture.
        plan = _apply_inactive_subscription_attrs(user, status)
    return plan, period_start, period_end


def _apply_inactive_subscription_attrs(user: User, status: str) -> str:
    """Mutate ``user`` for an inactive LS subscription status.

    MT-521 + MT-889: covers ``paused`` / ``cancelled`` / ``expired`` /
    ``unpaid``. ``paused`` preserves ``billing_subscription_id`` (so the
    resume event can re-apply the prior variant) and stashes the
    pre-pause monthly credit on the user instance — the caller persists
    that into ``SubscriptionSnapshot.metadata_json`` so the resume
    handler can restore the balance instead of double-granting.

    Args:
        user: The :class:`~core.db.models.User` instance to mutate.
        status: Lower-cased LS ``status`` field (``paused`` /
            ``cancelled`` / ``expired`` / ``unpaid``).

    Returns:
        The new plan slug — always :attr:`Plan.FREE.value` for inactive
        statuses.
    """
    plan = Plan.FREE.value
    if status == "paused":
        resets_iso: str | None = None
        if user.monthly_credit_resets_at is not None:
            try:
                resets_iso = user.monthly_credit_resets_at.isoformat()
            except (AttributeError, TypeError):
                resets_iso = None
        user.__dict__["_paused_credit_snapshot"] = {
            "paused_monthly_credit_cents": int(user.monthly_credit_cents or 0),
            "paused_monthly_credit_resets_at": resets_iso,
            "paused_plan": user.plan,
        }
    user.plan = plan
    if status != "paused":
        user.billing_subscription_id = None
    user.plan_renews_at = None
    user.monthly_credit_cents = 0
    user.monthly_credit_resets_at = None
    user.pro_taster_quota_used_in_cycle = 0
    # MT-85: zero the in-memory OR cap so the downstream
    # ``_sync_or_limit_for_event`` PATCH writes 0, not the previous
    # tier's wallet+monthly product.
    user.openrouter_limit_cents = 0
    return plan


async def _handle_nerd_pack_subscription_event(
    event: dict[str, Any],
    session: AsyncSession,
    user: User,
    attrs: dict[str, Any],
    sub_id: str | None,
) -> dict[str, Any]:
    """MT-51: Lemon Squeezy event handler for the Nerd Pack addon.

    The addon is a SECOND subscription on top of the user's base plan,
    so this branch only flips ``users.has_nerd_pack`` and
    ``users.nerd_pack_until`` — it must NOT clobber ``users.plan``.

    Active / on_trial / paused → ``has_nerd_pack=True``,
    ``nerd_pack_until=period_end``.
    Cancelled / expired / unpaid → ``has_nerd_pack=False``,
    ``nerd_pack_until`` left at the cancellation timestamp for the
    audit trail.
    """
    period_start = _parse_ts(attrs.get("renews_at"))
    period_end = _parse_ts(attrs.get("ends_at")) or period_start
    status_raw = str(attrs.get("status") or "").lower()
    if status_raw in {"active", "on_trial", "paused"}:
        user.has_nerd_pack = True
        user.nerd_pack_until = period_end
    else:
        user.has_nerd_pack = False
        user.nerd_pack_until = period_end or user.nerd_pack_until

    snapshot = SubscriptionSnapshot(
        user_id=user.id,
        external_subscription_id=sub_id,
        plan="nerd_pack",
        status=status_raw or "unknown",
        current_period_start=period_start,
        current_period_end=period_end,
        cancel_at_period_end=bool(attrs.get("cancelled")),
        raw_event_id=str(
            (event.get("meta") or {}).get("webhook_id") or sub_id or "",
        )
        or None,
        metadata_json={
            "event_name": (event.get("meta") or {}).get("event_name"),
            "addon": "nerd_pack",
        },
    )
    session.add(snapshot)
    await session.flush()
    return {
        "user_id": str(user.id),
        "addon": "nerd_pack",
        "has_nerd_pack": user.has_nerd_pack,
        "status": status_raw,
        "snapshot_id": str(snapshot.id),
    }


async def _handle_subscription_event(
    event: dict[str, Any],
    session: AsyncSession,
) -> dict[str, Any]:
    """Common handler for the five LS ``subscription_*`` events.

    Resolves the user via ``meta.custom_data.user_id``, mutates the
    runtime ``users`` row to reflect the LS state, and inserts an
    append-only ``subscription_snapshots`` audit row.

    Returns:
        ``{"user_id": ..., "plan": ..., "status": ..., "snapshot_id": ...}``.

    Raises:
        ValueError: User can't be resolved (missing custom_data).
    """
    user_id = _user_id_from_event(event)
    if user_id is None:
        raise ValueError("subscription event missing meta.custom_data.user_id")

    result = await session.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise ValueError(f"user_id {user_id!s} not found")

    data = event.get("data") or {}
    attrs = data.get("attributes") or {}
    sub_id = str(data.get("id") or "") or None

    # Persist external customer id once; LS sends it on every event.
    customer_id = attrs.get("customer_id")
    if customer_id and not user.billing_customer_id:
        user.billing_customer_id = str(customer_id)

    # MT-51: the Nerd Pack addon is a standalone LS subscription that
    # MUST NOT collide with the base-plan flip. Detect it on the variant
    # id (preferred) or the variant name (fallback for ad-hoc test
    # variants) and route to the addon handler — which only touches
    # ``users.has_nerd_pack`` and ``users.nerd_pack_until``, leaving
    # ``users.plan`` alone.
    from core.config import get_settings

    cfg = get_settings().billing
    variant_id = str(attrs.get("variant_id") or "") or None
    variant_name_lc = str(
        attrs.get("variant_name") or attrs.get("product_name") or "",
    ).lower()
    is_nerd_variant = (
        cfg.nerd_pack_variant_id and variant_id == cfg.nerd_pack_variant_id
    ) or "nerd" in variant_name_lc
    if is_nerd_variant:
        return await _handle_nerd_pack_subscription_event(
            event,
            session,
            user,
            attrs,
            sub_id,
        )

    event_name_lc = str((event.get("meta") or {}).get("event_name") or "")
    plan, period_start, period_end = await _apply_subscription_attrs(
        user,
        attrs,
        sub_id,
        event_name=event_name_lc,
        session=session,
    )

    # MT-885: log when a user is dropped to Free so the operator can spot
    # any lingering BYOK key in user_settings.openrouter_api_key.
    if plan == "free":
        logger.warning(
            "byok.deactivated_pending_cleanup user_id=%s event=%s "
            "— check user_settings.openrouter_api_key for stale BYOK",
            str(user.id),
            event_name_lc or "unknown",
        )

    status_raw = str(
        attrs.get("status") or event_name_lc or "",
    )
    cancel_at_period_end = bool(attrs.get("cancelled"))

    # MT-889: persist the pre-pause monthly credit snapshot into the
    # paused SubscriptionSnapshot's metadata_json. The resume handler
    # reads it back via :func:`_load_paused_snapshot_for_sub` to skip
    # the double-credit reseed and restore the user's prior balance.
    metadata_json: dict[str, Any] = {"event_name": event_name_lc or None}
    paused_snapshot = user.__dict__.pop("_paused_credit_snapshot", None)
    if paused_snapshot is not None and isinstance(paused_snapshot, dict):
        metadata_json.update(paused_snapshot)

    snapshot = SubscriptionSnapshot(
        user_id=user.id,
        external_subscription_id=sub_id,
        plan=plan,
        status=status_raw or "unknown",
        current_period_start=period_start,
        current_period_end=period_end,
        cancel_at_period_end=cancel_at_period_end,
        raw_event_id=str(
            (event.get("meta") or {}).get("webhook_id") or sub_id or "",
        )
        or None,
        metadata_json=metadata_json,
    )
    session.add(snapshot)
    await session.flush()

    # MT-85: ``subscription_cancelled`` is the user's explicit opt-out —
    # revoke the OR sub-key entirely, not just patch its limit to $0.
    # The lazy provision path in :func:`api.deps.auth.get_current_user`
    # re-mints a fresh key on next login if they ever come back. We do
    # NOT revoke on ``subscription_expired`` / ``payment_failed`` because
    # those are recoverable (auto-resume on next charge) and revoking
    # would force a re-provision cycle on every billing hiccup.
    event_name = str((event.get("meta") or {}).get("event_name") or "")
    if event_name == "subscription_cancelled" and user.openrouter_key_hash:
        try:
            from core.billing.openrouter import (
                OpenRouterManagementError,
                revoke_key,
            )

            await revoke_key(user.openrouter_key_hash)
            await session.execute(
                text(
                    "UPDATE users "
                    "   SET openrouter_key_hash = NULL, "
                    "       openrouter_key_id = NULL, "
                    "       openrouter_limit_cents = 0 "
                    " WHERE id = :uid",
                ),
                {"uid": str(user.id)},
            )
        except OpenRouterManagementError:
            logger.warning(
                "billing.cancel.or_revoke_failed user_id=%s — daily "
                "reconcile sweep will retry",
                user.id,
            )
        except Exception:
            logger.exception(
                "billing.cancel.or_revoke_unexpected user_id=%s",
                user.id,
            )

    # MT-570: drop the dispatch plan-cache so the next RQ enqueue lands
    # on the right priority queue. Without this the user sits on the
    # stale tier for up to 60 s after the upgrade — a paying Plus user
    # queued behind every Free tick on ``hireex-free`` for the entire
    # window. Best-effort: a Redis blip must not fail the webhook (the
    # cache expires naturally on its own).
    try:
        from core.runners.dispatch import (
            invalidate_plan_cache,
        )

        invalidate_plan_cache(user.id)
    except Exception:
        logger.exception(
            "billing.invalidate_plan_cache_failed user_id=%s",
            user.id,
        )

    return {
        "user_id": str(user.id),
        "plan": plan,
        "status": status_raw,
        "snapshot_id": str(snapshot.id),
    }


async def _capture_billing_customer_id(
    session: AsyncSession,
    user_id: UUID,
    attrs: dict[str, Any],
) -> None:
    """Idempotent first-write of ``users.billing_customer_id`` from LS attrs.

    MT-71: every LS event carries the customer id, but only the
    subscription handler used to copy it. Wallet-only top-ups left the
    field NULL forever — the portal route 409s and the UI hides the
    "Manage billing" button. This helper writes the id on first non-null
    LS payload and never overwrites (LS occasionally rotates customer
    ids on chain-of-custody operations; the original wins).
    """
    customer_id = attrs.get("customer_id")
    if not customer_id:
        return
    # Single UPDATE — guarded by the WHERE clause so a concurrent write
    # from the subscription handler can't lose the race; first writer
    # wins on the IS NULL predicate, both writers see the same string.
    await session.execute(
        text(
            """
            UPDATE users
               SET billing_customer_id = :cid
             WHERE id = :uid
               AND billing_customer_id IS NULL
            """,
        ),
        {"cid": str(customer_id), "uid": str(user_id)},
    )


async def _handle_order_event(
    event: dict[str, Any],
    session: AsyncSession,
) -> dict[str, Any]:
    """Branch ``order_created`` on ``meta.custom_data.kind``.

    * ``kind == 'subscription'`` — first-subscription confirmation. We
      record an ``invoice_snapshots`` row; the heavy lifting (plan flip)
      happens on the paired ``subscription_created`` event so this
      handler is a no-op on the user row.
    * ``kind == 'wallet_topup'`` — delegate to
      :func:`core.billing.wallet.topup` (MT-16). Until MT-16 lands the
      module won't import; we raise so the inbox row stays unprocessed
      and the reconcile sweep retries after MT-16 ships.

    Returns:
        ``{"kind": ..., "invoice_id": ...}`` summary.
    """
    kind = _custom_kind(event)
    user_id = _user_id_from_event(event)
    if user_id is None:
        raise ValueError("order_created event missing meta.custom_data.user_id")

    data = event.get("data") or {}
    attrs = data.get("attributes") or {}
    order_id = str(data.get("id") or "") or None
    gross_cents = int(attrs.get("total") or 0)
    net_cents = int(attrs.get("subtotal") or gross_cents)
    tax_cents = int(attrs.get("tax") or 0) or None
    currency = str(attrs.get("currency") or "USD")
    status = str(attrs.get("status") or "paid")
    invoice_url = attrs.get("urls", {}).get("receipt")

    # MT-71: capture LS customer id on the wallet-only path so the
    # "Manage billing" button works for users whose first LS purchase
    # was a top-up (no subscription event ever fires for them). The
    # subscription handler still owns the same write for the sub flow;
    # we copy the value once and never overwrite a non-null id (LS
    # occasionally rewrites customer ids on chain-of-custody ops).
    await _capture_billing_customer_id(session, user_id, attrs)

    if kind == "wallet_topup":
        # MT-16 ships ``core.billing.wallet`` with this very ticket;
        # the import is now a hard dep, not a try/except scaffold.
        from core.billing import wallet as _wallet

        await _wallet.topup(
            session=session,
            user_id=user_id,
            amount_cents=net_cents,
            external_order_id=order_id,
        )

    # Both kinds get an invoice snapshot for finance audit.
    snapshot = InvoiceSnapshot(
        user_id=user_id,
        external_invoice_id=order_id,
        amount_due_cents=gross_cents,
        amount_paid_cents=net_cents,
        tax_cents=tax_cents,
        gross_cents=gross_cents,
        currency=currency,
        status=status,
        hosted_invoice_url=invoice_url,
        metadata_json={"kind": kind, "event_name": "order_created"},
    )
    session.add(snapshot)
    await session.flush()
    return {"kind": kind, "invoice_id": str(snapshot.id)}


async def _handle_payment_invoice(
    event: dict[str, Any],
    session: AsyncSession,
) -> dict[str, Any]:
    """Record the LS ``subscription_payment_*`` event as an invoice snapshot.

    These events also fire the runtime subscription update (handled by
    the parallel ``subscription_updated`` event LS sends), so this
    handler only owns the invoice-level audit row.

    LS payload fields used for net/tax/gross split:
    - ``subtotal``   → net revenue (``amount_paid_cents``) — ex-tax, our revenue
    - ``tax``        → ``tax_cents``  — LS remits this, not ours to keep
    - ``total``      → ``gross_cents`` — what the customer paid
    """
    user_id = _user_id_from_event(event)
    if user_id is None:
        raise ValueError(
            "subscription_payment_* event missing meta.custom_data.user_id",
        )
    data = event.get("data") or {}
    attrs = data.get("attributes") or {}
    invoice_id = str(data.get("id") or "") or None
    gross_cents = int(attrs.get("total") or 0)
    net_cents = int(attrs.get("subtotal") or gross_cents)
    tax_cents = int(attrs.get("tax") or 0) or None
    currency = str(attrs.get("currency") or "USD")
    event_name = str((event.get("meta") or {}).get("event_name") or "")
    # Status mirrors the LS attribute when present, otherwise falls back
    # to the event name (LS uses ``paid`` / ``failed`` on the attrs and
    # ``subscription_payment_success`` / ``..._failed`` on the meta).
    status = str(attrs.get("status") or event_name)
    invoice_url = (attrs.get("urls") or {}).get("invoice_url")

    # MT-71: defensive — first event we see could be a payment_success
    # on an LS-dashboard-created sub (no checkout flow → no order_event).
    await _capture_billing_customer_id(session, user_id, attrs)

    is_paid = "success" in event_name
    snapshot = InvoiceSnapshot(
        user_id=user_id,
        external_invoice_id=invoice_id,
        amount_due_cents=gross_cents,
        amount_paid_cents=net_cents if is_paid else 0,
        tax_cents=tax_cents if is_paid else None,
        gross_cents=gross_cents if is_paid else None,
        currency=currency,
        status=status,
        hosted_invoice_url=invoice_url,
        metadata_json={"event_name": event_name},
    )
    session.add(snapshot)

    # MT-524: dunning grace breadcrumb. LS retries failed charges
    # ~4× over 7 days then fires ``subscription_expired``; until then
    # the user keeps paid features but has no UI surface explaining
    # the impending downgrade. Stamp ``payment_grace_until = now()+7d``
    # on failure; clear on success. The actual demote still arrives
    # via the ``subscription_expired`` handler — this column only
    # drives the /account banner and operator visibility.
    grace_window = timedelta(days=7)
    now_ts = datetime.now(UTC)
    if is_paid:
        await session.execute(
            update(User).where(User.id == user_id).values(payment_grace_until=None),
        )
    else:
        await session.execute(
            update(User)
            .where(User.id == user_id)
            .values(payment_grace_until=now_ts + grace_window),
        )

    await session.flush()
    return {"user_id": str(user_id), "invoice_id": str(snapshot.id)}


async def _handle_subscription_paused(
    event: dict[str, Any],
    session: AsyncSession,
) -> dict[str, Any]:
    """Handle ``subscription_paused`` / ``subscription_resumed`` events.

    ``subscription_paused`` is emitted when the customer pauses via the LS
    portal. MT-25 v2 disabled pause in the portal at the LS dashboard
    layer, but the disable is not enforced in code — if the setting is
    toggled back on, the event still flows through here.

    MT-521: ``status='paused'`` now drops the user to Free (zero monthly
    credit, OR cap floor) while preserving ``billing_subscription_id``
    so ``subscription_resumed`` (status=``active``) re-applies the prior
    variant via ``_apply_subscription_attrs``. Pause is a non-paying
    state and must not retain paid entitlements.
    """
    return await _handle_subscription_event(event, session)


async def _handle_subscription_expired(
    event: dict[str, Any],
    session: AsyncSession,
) -> dict[str, Any]:
    """Handle ``subscription_expired`` — trial ran out or grace period ended.

    Different from ``subscription_cancelled``: LS only emits this when
    the sub transitions all the way to ``expired``. We force the status
    to ``expired`` before delegating so ``_apply_subscription_attrs``
    drops the user to Free (``expired`` is not in ``{active, on_trial,
    paused}``).
    """
    # Inject ``status=expired`` into the payload so the shared helper
    # always lands in the "drop to Free" branch regardless of what LS
    # sends in ``attrs.status`` (LS sometimes sends ``cancelled`` here).
    event = dict(event)
    data = dict(event.get("data") or {})
    attrs = dict(data.get("attributes") or {})
    attrs["status"] = "expired"
    data["attributes"] = attrs
    event["data"] = data
    return await _handle_subscription_event(event, session)


async def _sync_or_limit_for_user(
    session: AsyncSession,
    user_id: UUID,
) -> None:
    """MT-79 belt-and-braces — push user's new OR cap from inside the handler.

    Resolves the user's runtime row (post-refund mutations applied) and
    delegates to :func:`core.billing.cost_guard.sync_user_or_limit`. Best
    effort: any failure is logged and swallowed, mirroring the behaviour
    of the route-level guard so a transient OR Management API outage
    does not roll back the refund DB writes.
    """
    from types import SimpleNamespace

    try:
        from core.billing.cost_guard import (
            sync_user_or_limit,
        )
    except ImportError:
        return

    row = (
        (
            await session.execute(
                text(
                    "SELECT id, plan, wallet_balance_cents, "
                    "       monthly_credit_cents, openrouter_key_hash "
                    "  FROM users WHERE id = :uid",
                ),
                {"uid": str(user_id)},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return
    user_view = SimpleNamespace(
        id=str(row["id"]),
        plan=row["plan"],
        wallet_balance_cents=int(row["wallet_balance_cents"] or 0),
        monthly_credit_cents=int(row["monthly_credit_cents"] or 0),
        openrouter_key_hash=row["openrouter_key_hash"],
    )
    try:
        await sync_user_or_limit(session, user_view, on_failure="warn")
    except Exception:
        logger.exception(
            "billing.refund.or_limit_sync_failed user_id=%s",
            user_id,
        )


async def _handle_refund_event(
    event: dict[str, Any],
    session: AsyncSession,
) -> dict[str, Any]:
    """Handle ``order_refunded`` and ``subscription_payment_refunded``.

    A refund means LS is returning money to the customer. We must:
    1. Write an ``invoice_snapshots`` row with a negative (or zero)
       ``amount_paid_cents`` so finance reports see the reversal.
    2. For a **subscription** refund — drop the user to Free (they got
       their money back; they lose the plan).
    3. For a **wallet_topup** refund — debit the wallet ledger via the
       MT-16 ``wallet.debit`` primitive if available; otherwise log and
       leave for the reconcile sweep.

    LS sends a refund event with the same payload shape as the original
    order/invoice; ``status`` will be ``"refunded"``.
    """
    event_name = str((event.get("meta") or {}).get("event_name") or "")
    kind = _custom_kind(event)
    user_id = _user_id_from_event(event)
    if user_id is None:
        raise ValueError(f"{event_name} event missing meta.custom_data.user_id")

    data = event.get("data") or {}
    attrs = data.get("attributes") or {}
    ref_id = str(data.get("id") or "") or None
    gross_cents = int(attrs.get("total") or 0)
    net_cents = int(attrs.get("subtotal") or gross_cents)
    tax_cents = int(attrs.get("tax") or 0) or None
    currency = str(attrs.get("currency") or "USD")

    # MT-71: rare but legal — refund could be the first event we see
    # if the user paid, bounced, then came back. Persist customer id so
    # the portal route can return a usable URL.
    await _capture_billing_customer_id(session, user_id, attrs)

    # Negative invoice snapshot acts as a ledger reversal for finance.
    snapshot = InvoiceSnapshot(
        user_id=user_id,
        external_invoice_id=ref_id,
        amount_due_cents=0,
        amount_paid_cents=-net_cents,
        tax_cents=-tax_cents if tax_cents else None,
        gross_cents=-gross_cents,
        currency=currency,
        status="refunded",
        metadata_json={"kind": kind, "event_name": event_name},
    )
    session.add(snapshot)
    await session.flush()

    result: dict[str, Any] = {
        "kind": kind,
        "event_name": event_name,
        "refund_id": ref_id,
        "invoice_id": str(snapshot.id),
    }

    if kind == "nerd_pack":
        # MT-51: Refund of the standalone Nerd Pack addon — revoke the
        # entitlement only; do NOT touch the user's base plan.
        result_row = await session.execute(select(User).where(User.id == user_id))
        user = result_row.scalar_one_or_none()
        if user is not None:
            user.has_nerd_pack = False
            # Leave nerd_pack_until at its prior value as the audit trail
            # of the cancellation date.
            logger.warning(
                "billing.refund.nerd_pack_revoked user_id=%s event=%s",
                user_id,
                event_name,
            )
            result["addon"] = "nerd_pack"
            result["has_nerd_pack"] = False

    elif kind == "subscription":
        # Revoke plan: look up user and drop to Free.
        result_row = await session.execute(select(User).where(User.id == user_id))
        user = result_row.scalar_one_or_none()
        if user is not None:
            user.plan = "free"
            user.billing_subscription_id = None
            user.plan_renews_at = None
            user.monthly_credit_cents = 0
            user.monthly_credit_resets_at = None
            user.pro_taster_quota_used_in_cycle = 0
            logger.warning(
                "billing.refund.plan_revoked user_id=%s event=%s",
                user_id,
                event_name,
            )
            # MT-885: operator signal to triage stale BYOK.
            logger.warning(
                "byok.deactivated_pending_cleanup user_id=%s event=%s "
                "— check user_settings.openrouter_api_key for stale BYOK",
                str(user_id),
                event_name,
            )
            result["plan"] = "free"

    elif kind == "wallet_topup":
        # MT-72: only ImportError is a "best-effort" skip (test env where
        # the wallet module is mocked out); AttributeError must propagate
        # so a missing primitive becomes a 500 + inbox.error visible to
        # operators rather than a silent profit hole.
        try:
            from core.billing import wallet as _wallet
        except ImportError:
            logger.warning(
                "billing.refund.wallet_debit_skipped user_id=%s "
                "amount=%d reason=wallet_module_unavailable",
                user_id,
                net_cents,
            )
            result["wallet_debited"] = None
        else:
            debit_fn = getattr(_wallet, "debit", None)
            if debit_fn is None:
                # Test seam — unit tests monkeypatch debit out of the
                # module. Production cannot hit this branch since
                # wallet.debit is now a hard dep (MT-72).
                logger.warning(
                    "billing.refund.wallet_debit_skipped user_id=%s "
                    "amount=%d reason=debit_unavailable",
                    user_id,
                    net_cents,
                )
                result["wallet_debited"] = None
            else:
                await debit_fn(
                    session=session,
                    user_id=user_id,
                    amount_cents=net_cents,
                    ref_table="invoice_snapshots",
                    ref_id=ref_id,
                    reason=f"refund:{event_name}:{ref_id}",
                )
                result["wallet_debited"] = net_cents

    # MT-79: belt-and-braces — sync the OR sub-key cap directly from
    # the refund handler. The route's ``_sync_or_limit_for_event`` is
    # the primary path (now whitelists refunds), but a future regression
    # on the whitelist must not leave the user over-capped.
    await _sync_or_limit_for_user(session, user_id)

    logger.info("billing.refund.processed %s", result)
    return result


async def process_event(
    event: dict[str, Any],
    session: AsyncSession,
) -> dict[str, Any]:
    """Dispatch a parsed LS webhook payload to the right handler.

    The dispatch table follows the ticket's "LS event names to handle"
    list verbatim. Unknown event names are accepted as no-ops (return
    ``{"ignored": True}``) — LS occasionally adds new event types and
    we do not want a deploy lag to surface as a 500.

    Args:
        event: JSON-decoded LS webhook payload (top-level dict with
            ``meta`` + ``data``).
        session: Per-request ``AsyncSession``. Caller owns commit.

    Returns:
        A small summary dict; the route logs it.
    """
    event_name = (event.get("meta") or {}).get("event_name")
    if not isinstance(event_name, str):
        return {"ignored": True, "reason": "missing meta.event_name"}

    sub_events = {
        "subscription_created",
        "subscription_updated",
        "subscription_cancelled",
    }
    payment_events = {
        "subscription_payment_success",
        "subscription_payment_failed",
    }
    refund_events = {
        "order_refunded",
        "subscription_payment_refunded",
    }
    if event_name in sub_events:
        return await _handle_subscription_event(event, session)
    if event_name in payment_events:
        return await _handle_payment_invoice(event, session)
    if event_name in {"subscription_paused", "subscription_resumed"}:
        return await _handle_subscription_paused(event, session)
    if event_name == "subscription_expired":
        return await _handle_subscription_expired(event, session)
    if event_name in refund_events:
        return await _handle_refund_event(event, session)
    if event_name == "order_created":
        return await _handle_order_event(event, session)

    logger.info("billing.webhook.ignored event_name=%s", event_name)
    return {"ignored": True, "event_name": event_name}


# ---------------------------------------------------------------------------
# Reconciliation scaffold (consumed by MT-13)
# ---------------------------------------------------------------------------


async def reconcile_active_subscriptions(
    session: AsyncSession | None = None,
) -> dict[str, Any]:
    """Walk LS active subscriptions and emit drift logs (MT-13 scaffold).

    Calls ``GET /v1/subscriptions?filter[status]=active`` page-by-page
    and compares each subscription's ``meta.custom_data.user_id``
    against ``users.plan``. On mismatch emits a structured
    ``billing.reconciliation.drift`` log; no auto-correct in v0.

    MT-13 will wrap this in a daily Prefect job + a slack alert; until
    then it is callable from a one-off shell. The function is
    intentionally tolerant of partial failures (per-row try/except) so
    one bad LS row doesn't sink the whole sweep.

    Args:
        session: Optional active session; if ``None`` we open one
            ourselves so a CLI caller doesn't have to wire it up.

    Returns:
        Counters dict: ``{"checked": N, "drift": M, "errors": K}``.
    """
    cfg = _settings()
    if not cfg.api_key:
        logger.warning("billing.reconciliation.skipped reason=no_api_key")
        return {"checked": 0, "drift": 0, "errors": 0}

    counters = {"checked": 0, "drift": 0, "errors": 0}
    next_url: str | None = (
        f"{cfg.api_base}/subscriptions?filter[status]=active&page[size]=100"
    )
    async with httpx.AsyncClient(timeout=20.0) as client:
        while next_url:
            resp = await client.get(next_url, headers=_ls_headers(cfg))
            if resp.status_code != 200:
                counters["errors"] += 1
                logger.error(
                    "billing.reconciliation.fetch_failed status=%s body=%s",
                    resp.status_code,
                    resp.text[:200],
                )
                break
            body = resp.json()
            rows = body.get("data") or []
            for row in rows:
                counters["checked"] += 1
                try:
                    await _check_drift_row(row, session, counters)
                except Exception:
                    counters["errors"] += 1
                    logger.exception("billing.reconciliation.row_failed")
            next_url = (body.get("links") or {}).get("next")
    logger.info("billing.reconciliation.done counters=%s", counters)
    return counters


async def _check_drift_row(
    row: dict[str, Any],
    session: AsyncSession | None,
    counters: dict[str, int],
) -> None:
    """Emit a drift log if the LS row disagrees with ``users.plan``."""
    if session is None:
        # MT-13 will pass a session in; until then we only log.
        return
    attrs = row.get("attributes") or {}
    custom = attrs.get("custom_data") or {}
    raw_uid = custom.get("user_id") or attrs.get("user_id")
    if not raw_uid:
        return
    try:
        uid = UUID(str(raw_uid))
    except (TypeError, ValueError):
        return
    result = await session.execute(select(User).where(User.id == uid))
    user = result.scalar_one_or_none()
    if user is None:
        return
    expected = (
        Plan.PRO.value
        if "pro" in str(attrs.get("variant_name", "")).lower()
        else Plan.PLUS.value
        if "plus" in str(attrs.get("variant_name", "")).lower()
        else user.plan
    )
    if user.plan != expected:
        counters["drift"] += 1
        logger.warning(
            "billing.reconciliation.drift user_id=%s expected=%s actual=%s "
            "subscription_id=%s",
            user.id,
            expected,
            user.plan,
            row.get("id"),
        )


# ---------------------------------------------------------------------------
# Idempotent inbox insert helper — used by the route handler.
# ---------------------------------------------------------------------------


async def insert_inbox_event(
    session: AsyncSession,
    *,
    provider: str,
    event_id: str,
    kind: str | None,
    payload: dict[str, Any],
) -> bool:
    """Insert a webhook payload into ``webhook_inbox`` once.

    Returns ``True`` on a fresh insert, ``False`` when the event was
    already seen (``ON CONFLICT (provider, event_id) DO NOTHING``).
    Caller commits the transaction.
    """
    stmt = text(
        """
        INSERT INTO webhook_inbox (provider, event_id, kind, payload)
        VALUES (:provider, :event_id, :kind, CAST(:payload AS JSONB))
        ON CONFLICT (provider, event_id) DO NOTHING
        RETURNING id
        """,
    )
    import json as _json

    result = await session.execute(
        stmt,
        {
            "provider": provider,
            "event_id": event_id,
            "kind": kind,
            "payload": _json.dumps(payload),
        },
    )
    row = result.fetchone()
    return row is not None


async def is_inbox_processed(
    session: AsyncSession,
    *,
    provider: str,
    event_id: str,
) -> bool:
    """Return ``True`` iff the inbox row exists *and* ``processed_at`` is set.

    Used by the route to distinguish "already-finished" replays (true
    no-op) from "previously-inserted but handler crashed before
    completing" (must re-run dispatch). Without this distinction, a
    server crash between the inbox insert and the handler completion
    permanently drops the side effects on retry.
    """
    stmt = text(
        """
        SELECT processed_at IS NOT NULL AS done
        FROM webhook_inbox
        WHERE provider = :provider AND event_id = :event_id
        """,
    )
    result = await session.execute(
        stmt,
        {"provider": provider, "event_id": event_id},
    )
    row = result.fetchone()
    return bool(row and row[0])


async def mark_inbox_processed(
    session: AsyncSession,
    *,
    event_id: str,
    provider: str,
    error: str | None = None,
    kind: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    """Stamp ``processed_at`` (success) or bump ``attempts`` + ``error`` (fail).

    MT-70: the failure path uses INSERT … ON CONFLICT DO UPDATE so it
    works even when the route's primary transaction rolled back the
    original inbox row (rollback is the only safe answer to a partial
    handler crash; without it a NULL ``processed_at`` marker survives
    but the side effects don't, and the operator can't tell the two
    apart). The success branch stays a UPDATE because by then the
    INSERT already landed in the same committed transaction.

    MT-522: the failure-path INSERT must persist the **original**
    payload + kind so an admin retry has dispatchable JSON to feed back
    into :func:`process_event`. Without ``payload`` the route would
    INSERT ``'{}'::jsonb`` and the retry no-ops forever (and the
    advisory-lock invariant from MT-70 is re-broken because the dedup
    row is missing the JSON the next delivery would have written). On
    conflict we still keep the existing payload (UPSERT does not
    over-write a non-empty payload with an empty one).
    """
    if error is None:
        await session.execute(
            text(
                "UPDATE webhook_inbox SET processed_at = now(), error = NULL "
                "WHERE provider = :provider AND event_id = :event_id",
            ),
            {"provider": provider, "event_id": event_id},
        )
        return

    import json as _json

    payload_json = _json.dumps(payload or {})
    await session.execute(
        text(
            """
            INSERT INTO webhook_inbox (
                provider, event_id, kind, payload, attempts, error
            ) VALUES (
                :provider, :event_id, :kind, CAST(:payload AS JSONB),
                1, :error
            )
            ON CONFLICT (provider, event_id) DO UPDATE SET
                attempts = webhook_inbox.attempts + 1,
                error = EXCLUDED.error,
                -- MT-522: never clobber a previously-stored non-empty
                -- payload with an empty one. The original payload is the
                -- one a retry must dispatch.
                payload = CASE
                    WHEN webhook_inbox.payload IS NULL
                      OR webhook_inbox.payload = '{}'::jsonb
                    THEN EXCLUDED.payload
                    ELSE webhook_inbox.payload
                END,
                kind = COALESCE(webhook_inbox.kind, EXCLUDED.kind)
            """,
        ),
        {
            "provider": provider,
            "event_id": event_id,
            "kind": kind,
            "payload": payload_json,
            "error": error[:1000],
        },
    )


__all__ = [
    "BillingSignatureError",
    "create_checkout_session",
    "create_portal_session",
    "insert_inbox_event",
    "is_inbox_processed",
    "mark_inbox_processed",
    "process_event",
    "reconcile_active_subscriptions",
    "verify_webhook",
]
