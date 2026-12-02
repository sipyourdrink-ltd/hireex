"""MT-889: ``subscription_resumed`` must not double-grant monthly credit.

Pre-MT-889 the LS pause→resume path landed a fresh full monthly
credit grant on every resume because the MT-521 pause logic demoted
the user to Free + zeroed the credit, and the resume path's gate
``previous_plan != plan or monthly_credit_resets_at is None`` then
fell into the seed branch as if it were a brand-new plan transition.

The fix snapshots the pre-pause monthly_credit_cents and resets_at
into the paused ``subscription_snapshots.metadata_json`` row; the
resume handler reads the latest paused snapshot for the same sub_id
and restores the snapshotted balance instead of seeding fresh.

These tests cover the full pause → resume round-trip plus the legacy
fall-through path (no paused snapshot found → reseed as before).
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any
from uuid import UUID, uuid4

import pytest

from core.billing import lemonsqueezy as ls
from core.config import _clear_user_caches
from core.db.models import SubscriptionSnapshot, User

_SECRET = "test-webhook-secret-min-32-bytes-please"


@pytest.fixture(autouse=True)
def _patch_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wire ``LEMONSQUEEZY_*`` env so the dispatcher resolves variants."""
    monkeypatch.setenv("LEMONSQUEEZY_API_KEY", "test-api-key")
    monkeypatch.setenv("LEMONSQUEEZY_WEBHOOK_SECRET", _SECRET)
    monkeypatch.setenv("LEMONSQUEEZY_STORE_ID", "test-store-1")
    monkeypatch.setenv("LEMONSQUEEZY_PLUS_VARIANT_ID", "1001")
    monkeypatch.setenv("LEMONSQUEEZY_PRO_VARIANT_ID", "1002")
    _clear_user_caches()
    yield
    _clear_user_caches()


def _sign(body: bytes, secret: str = _SECRET) -> str:
    """Produce the lowercase hex digest LS sends in ``X-Signature``."""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# Test fixtures — minimal in-memory session that captures snapshot rows.
# ---------------------------------------------------------------------------


class _Result:
    """Smallest possible SQLAlchemy ``Result`` shim for the dispatcher."""

    def __init__(self, row: Any = None) -> None:
        self._row = row

    def scalar_one_or_none(self) -> Any:
        return self._row

    def first(self) -> Any:
        if self._row is None:
            return None
        return (self._row,)

    def mappings(self) -> "_Result":
        return self

    def all(self) -> list[Any]:
        return [self._row] if self._row is not None else []


class _SnapshotAwareSession:
    """In-memory session that supports the resume-from-pause snapshot lookup.

    Tracks SubscriptionSnapshot inserts in ``self.snapshots`` and replies
    to ``select(SubscriptionSnapshot)…`` queries with the latest paused
    row for the queried sub_id. Other queries fall back to the user
    lookup (the dispatcher's first SELECT).
    """

    def __init__(self, user: User | None = None) -> None:
        self.user = user
        self.added: list[Any] = []
        self.snapshots: list[SubscriptionSnapshot] = []
        self.executed: list[tuple[str, dict[str, Any] | None]] = []
        self.inbox_inserted = True

    async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = str(stmt).lower()
        self.executed.append((sql, params))
        # Inbox dedup gate.
        if "insert into webhook_inbox" in sql:
            return _Result(("new-id",) if self.inbox_inserted else None)
        # MT-889: resume handler queries the paused snapshot via
        # ``select(SubscriptionSnapshot)``; the literal "paused" rides
        # in a bind parameter so we discriminate on the table name
        # alone (the dispatcher's only other query against this table
        # is the snapshot insert, which goes through ``add()``).
        if "from subscription_snapshots" in sql:
            paused = [s for s in self.snapshots if s.status == "paused"]
            if not paused:
                return _Result(None)
            paused.sort(key=lambda s: s.captured_at, reverse=True)
            return _Result(paused[0])
        # Default user lookup.
        if "from users" in sql or ("select" in sql and "users" in sql):
            return _Result(self.user)
        return _Result(None)

    def add(self, obj: Any) -> None:
        self.added.append(obj)
        if isinstance(obj, SubscriptionSnapshot):
            self.snapshots.append(obj)

    async def flush(self) -> None:
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid4()

    async def commit(self) -> None:
        await self.flush()

    async def refresh(self, _obj: Any) -> None:
        return None


def _make_user(plan: str = "plus") -> User:
    return User(id=uuid4(), email="resume@test.com", plan=plan)


def _sub_event(
    user_id: UUID,
    *,
    event_name: str,
    status: str,
    variant: str = "Plus",
    sub_id: str = "sub_resume_42",
) -> dict[str, Any]:
    """Hand-rolled LS subscription event payload."""
    return {
        "meta": {
            "event_name": event_name,
            "webhook_id": f"wh_{event_name}_{sub_id}",
            "custom_data": {"user_id": str(user_id), "kind": "subscription"},
        },
        "data": {
            "type": "subscriptions",
            "id": sub_id,
            "attributes": {
                "status": status,
                "variant_name": variant,
                "product_name": variant,
                "customer_id": 555_0042,
                "renews_at": "2026-05-25T00:00:00Z",
                "ends_at": "2026-06-25T00:00:00Z",
                "cancelled": False,
            },
        },
    }


# ---------------------------------------------------------------------------
# MT-889 invariants.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pause_then_resume_restores_prior_credit_no_double_grant() -> None:
    """The exact MT-889 repro: pause mid-cycle with $2.40 left, resume
    should restore $2.40 — NOT mint a fresh $5.

    Pre-fix the resume path saw ``previous_plan == "free"`` (we
    demoted on pause), matched the variant to "plus", tripped both
    gate conditions and seeded a fresh $5 + new cycle window. Net:
    user ate two cycles of credit per pause→resume.
    """
    user = _make_user(plan="plus")
    user.billing_subscription_id = "sub_resume_42"
    user.monthly_credit_cents = 240  # mid-cycle balance
    user.openrouter_limit_cents = 240
    session = _SnapshotAwareSession(user=user)

    # 1) Pause — demotes to Free, zeroes credit, snapshots prior state.
    paused = _sub_event(
        user.id,
        event_name="subscription_paused",
        status="paused",
        variant="Plus",
        sub_id="sub_resume_42",
    )
    await ls.process_event(paused, session)
    assert user.plan == "free"
    assert user.monthly_credit_cents == 0
    assert user.monthly_credit_resets_at is None

    # The snapshot row must carry the pre-pause credit in metadata.
    paused_snapshots = [s for s in session.snapshots if s.status == "paused"]
    assert paused_snapshots, "pause must write a paused snapshot"
    meta = paused_snapshots[-1].metadata_json or {}
    assert meta.get("paused_monthly_credit_cents") == 240

    # 2) Resume — restores the prior credit, NOT a fresh $5 grant.
    resumed = _sub_event(
        user.id,
        event_name="subscription_resumed",
        status="active",
        variant="Plus",
        sub_id="sub_resume_42",
    )
    await ls.process_event(resumed, session)
    assert user.plan == "plus"
    assert user.monthly_credit_cents == 240, (
        "MT-889: resume must restore prior credit, not double-grant"
    )


@pytest.mark.asyncio
async def test_pause_resume_zero_credit_user_does_not_get_freebie() -> None:
    """Edge case: a user paused with $0 credit (already spent down)
    must resume with $0 — the restore path uses the snapshotted value,
    not a fresh seed.
    """
    user = _make_user(plan="plus")
    user.billing_subscription_id = "sub_zero_99"
    user.monthly_credit_cents = 0  # spent down before pause
    session = _SnapshotAwareSession(user=user)

    paused = _sub_event(
        user.id,
        event_name="subscription_paused",
        status="paused",
        variant="Plus",
        sub_id="sub_zero_99",
    )
    await ls.process_event(paused, session)

    resumed = _sub_event(
        user.id,
        event_name="subscription_resumed",
        status="active",
        variant="Plus",
        sub_id="sub_zero_99",
    )
    await ls.process_event(resumed, session)
    assert user.plan == "plus"
    assert user.monthly_credit_cents == 0, (
        "MT-889: resume must NOT mint a fresh credit when prior was zero"
    )


@pytest.mark.asyncio
async def test_subscription_created_still_seeds_fresh_credit() -> None:
    """Regression: a brand-new subscription (no prior paused snapshot
    for the sub_id) MUST still hit the fresh-seed branch — otherwise
    new Plus users get $0 of included credit forever.
    """
    user = _make_user(plan="free")
    session = _SnapshotAwareSession(user=user)
    event = _sub_event(
        user.id,
        event_name="subscription_created",
        status="active",
        variant="Plus",
        sub_id="sub_brand_new",
    )
    await ls.process_event(event, session)
    assert user.plan == "plus"
    assert user.monthly_credit_cents == 500, (
        "subscription_created must still seed the full Plus allowance"
    )


@pytest.mark.asyncio
async def test_subscription_resumed_without_prior_paused_snapshot_falls_through() -> None:
    """Defensive: a resume event arriving without a paused snapshot on
    file (legacy users, snapshot table missing, schema drift) falls
    through to the legacy reseed branch. We accept the historical
    (slight over-grant) behaviour rather than stranding the user with
    zero credit on a pre-fix resume.
    """
    user = _make_user(plan="free")
    user.billing_subscription_id = "sub_orphan_55"
    user.monthly_credit_cents = 0
    session = _SnapshotAwareSession(user=user)
    # Note: we DO NOT push a paused snapshot — session.snapshots stays empty.
    resumed = _sub_event(
        user.id,
        event_name="subscription_resumed",
        status="active",
        variant="Plus",
        sub_id="sub_orphan_55",
    )
    await ls.process_event(resumed, session)
    assert user.plan == "plus"
    # Falls through to fresh seed because no paused snapshot was found.
    assert user.monthly_credit_cents == 500


@pytest.mark.asyncio
async def test_resume_same_day_as_pause_does_not_double_grant() -> None:
    """The MT-889 ticket calls out the same-calendar-day resume edge
    case explicitly. Before the fix, a card-decline auto-pause + auto-
    resume on the same day double-credited the user. After the fix,
    the snapshot lookup matches by sub_id, not by elapsed time, so
    the restore runs regardless of the pause duration.
    """
    user = _make_user(plan="plus")
    user.billing_subscription_id = "sub_same_day_77"
    user.monthly_credit_cents = 350
    session = _SnapshotAwareSession(user=user)

    paused = _sub_event(
        user.id,
        event_name="subscription_paused",
        status="paused",
        variant="Plus",
        sub_id="sub_same_day_77",
    )
    await ls.process_event(paused, session)

    # Same-day resume — LS card-decline retry recovered.
    resumed = _sub_event(
        user.id,
        event_name="subscription_resumed",
        status="active",
        variant="Plus",
        sub_id="sub_same_day_77",
    )
    await ls.process_event(resumed, session)
    assert user.monthly_credit_cents == 350, (
        "Same-day pause→resume must restore prior credit, not double-grant"
    )
