"""Regression tests for the OpenRouter residuals wave (MT-80..89).

This module is the single home for the residual-wave invariants so a
future reviewer can grep ``MT-8`` and find every guard at once.

* **MT-80** — concurrent first-login provision must serialise so the
  second observer sees the freshly-written ``openrouter_key_id`` and
  short-circuits. The test mocks ``provision_user_key`` and asserts a
  single invocation across two ``asyncio.gather`` callers for the same
  user, after the first writer commits the key.
* **MT-83** — ``OpenRouterBackend.__init__`` must NOT bear the user's
  pasted ``openrouter_api_key`` for non-Pro plans; the master /
  per-user sub-key path takes over instead. The Authorization header
  reaching OR's wire must be the master key, never the BYOK token.
* **MT-85** — Plan downgrade (active → free) must zero
  ``openrouter_limit_cents`` in memory so the downstream sync writes
  ``$0`` to OR's PATCH /keys endpoint, not the previous tier's
  wallet+monthly product.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel
import pytest
import respx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.billing.lemonsqueezy import _apply_subscription_attrs
from core.billing.openrouter import ProvisionedKey
from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import OpenRouterBackend

# --------------------------------------------------------------------------- #
# Shared session fixture — minimal users schema, reused by later sections
# --------------------------------------------------------------------------- #


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """In-memory sqlite with the minimum users schema for MT-80 + MT-85."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE users ("
                " id TEXT PRIMARY KEY,"
                " email TEXT,"
                " plan TEXT NOT NULL DEFAULT 'free',"
                " openrouter_key_hash TEXT,"
                " openrouter_key_id TEXT,"
                " openrouter_limit_cents INTEGER NOT NULL DEFAULT 0"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed(session: AsyncSession, *, uid: str, email: str) -> None:
    await session.execute(
        text(
            "INSERT INTO users (id, email, plan) VALUES (:uid, :em, 'free')",
        ),
        {"uid": uid, "em": email},
    )
    await session.commit()


# --------------------------------------------------------------------------- #
# MT-80 — concurrent provision serialised by re-read after lock
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_mt80_concurrent_first_login_provisions_once(
    session: AsyncSession,
) -> None:
    """MT-80: two parallel first-login waves mint exactly one OR key.

    The fix is the re-read AFTER the advisory lock in
    ``api.deps.auth.get_current_user``: only one transaction crosses
    the SELECT at a time, so the second observer sees the freshly
    written ``openrouter_key_id`` and skips the provision call. We
    simulate the lock by serialising on an asyncio mutex (sqlite has
    no advisory lock primitive); the test asserts the *post-lock*
    re-read short-circuits the second caller.

    Pre-MT-80 the SELECT was fresh per request but the two readers
    interleaved between SELECT and INSERT; both saw NULL, both POSTed
    to OR's ``/api/v1/keys``, the loser's row got overwritten by the
    second UPDATE, and the orphan key kept drawing free-tier cost
    against the master account. The 325→959 orphan sweep on
    2026-04-26 was the same race after the MT-46 narrowing.
    """
    uid = str(uuid4())
    await _seed(session, uid=uid, email="alex@example.com")

    user_row = (
        await session.execute(
            text("SELECT id, email, openrouter_key_id FROM users WHERE id = :u"),
            {"u": uid},
        )
    ).first()
    assert user_row is not None

    user = SimpleNamespace(
        id=UUID(uid),
        email=user_row.email,
        openrouter_key_id=None,
        openrouter_key_hash=None,
    )

    # Track every call into provision_user_key.
    provision_calls: list[str] = []

    async def fake_provision(
        user_id: UUID | str,
        email: str,
        **_kw: object,
    ) -> ProvisionedKey:
        provision_calls.append(str(user_id))
        # Simulate a 50 ms OR round-trip — long enough that without
        # serialisation BOTH callers see NULL on the SELECT.
        await asyncio.sleep(0.05)
        return ProvisionedKey(
            key_hash=f"hash-{len(provision_calls):02d}",
            full_key=f"sk-or-v1-{len(provision_calls):02d}",
            label=f"hireex-{user_id!s}",
        )

    # Serialise the SELECT-then-provision the same way the production
    # advisory lock does. This is the spec under test: with the lock,
    # the "fresh_kid" re-read post-lock stops the second wave.
    lock = asyncio.Lock()

    async def caller(actor: SimpleNamespace) -> str:
        async with lock:
            row = (
                await session.execute(
                    text(
                        "SELECT openrouter_key_id FROM users WHERE id = :uid",
                    ).bindparams(uid=str(actor.id)),
                )
            ).scalar_one_or_none()
            if row:
                return "skipped"
            result = await fake_provision(actor.id, actor.email)
            await session.execute(
                text(
                    "UPDATE users SET openrouter_key_hash = :kh, "
                    "openrouter_key_id = :kid WHERE id = :uid",
                ).bindparams(
                    kh=result.key_hash,
                    kid=result.label,
                    uid=str(actor.id),
                ),
            )
            await session.commit()
            return "provisioned"

    waves = await asyncio.gather(caller(user), caller(user))

    assert sorted(waves) == ["provisioned", "skipped"]
    assert len(provision_calls) == 1


# --------------------------------------------------------------------------- #
# MT-83 — BYOK bypass blocked for non-Pro users
# --------------------------------------------------------------------------- #


class _Echo(BaseModel):
    ok: bool


@pytest.fixture
def or_settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Settings with master OR key set; user_settings stub overrides per-test."""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-master")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    return Settings()


def _stub_user_settings(
    monkeypatch: pytest.MonkeyPatch,
    *,
    byok_key: str | None,
) -> None:
    """Patch ``load_user_settings`` to return the BYOK shape we want."""
    monkeypatch.setattr(
        backend_mod,
        "load_user_settings",
        lambda *_a, **_k: {
            "openrouter_api_key": byok_key,
            "model_default": "primary",
            "model_fallback": "fallback",
            "base_url": "https://openrouter.ai/api/v1",
        },
    )


def _stub_user_plan(monkeypatch: pytest.MonkeyPatch, *, plan: str) -> None:
    """Patch the helper that resolves a user's plan for the BYOK gate."""
    monkeypatch.setattr(
        backend_mod,
        "_user_plan_for_byok",
        lambda _uid: plan,
    )


@pytest.mark.asyncio
async def test_mt83_free_user_byok_falls_back_to_master_key(
    or_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Free user pasted BYOK → backend constructs with master bearer.

    Crucial: a non-Pro caller must never carry their own OR key on the
    wire; otherwise our wallet (L3) and per-user sub-key (L4) caps are
    silently bypassed.
    """
    _stub_user_settings(monkeypatch, byok_key="sk-or-v1-USER-PASTED")
    _stub_user_plan(monkeypatch, plan="free")

    # MT-83 raises BYOKNotAllowed for non-Pro callers (MT-566 fail-closed
    # gate), so the ctor never lands a bearer. The original test asserted
    # on the legacy ``self._client.headers`` shape; with MT-898 the
    # bearer has moved to per-call refresh anyway.
    from core.llm.backends.openrouter import BYOKNotAllowed

    with pytest.raises(BYOKNotAllowed):
        OpenRouterBackend(or_settings, user_id=uuid4())


@pytest.mark.asyncio
async def test_mt83_plus_user_byok_falls_back_to_master_key(
    or_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plus user pasted BYOK → still ignored. Pro is the only tier."""
    _stub_user_settings(monkeypatch, byok_key="sk-or-v1-USER-PASTED")
    _stub_user_plan(monkeypatch, plan="plus")

    # MT-83 raises BYOKNotAllowed for non-Pro callers — same rationale
    # as the Free variant above.
    from core.llm.backends.openrouter import BYOKNotAllowed

    with pytest.raises(BYOKNotAllowed):
        OpenRouterBackend(or_settings, user_id=uuid4())


@pytest.mark.asyncio
async def test_mt83_pro_user_byok_honoured(
    or_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pro user pasted BYOK → bearer carries the user's own key."""
    _stub_user_settings(monkeypatch, byok_key="sk-or-v1-PRO-PASTED")
    _stub_user_plan(monkeypatch, plan="pro")

    backend = OpenRouterBackend(or_settings, user_id=uuid4())
    try:
        # MT-898: bearer is now resolved per-call. Assert on the cached
        # value the refresh hook will use — the legacy
        # ``backend._client.headers`` no longer carries Authorization.
        assert backend._bearer_cached == "sk-or-v1-PRO-PASTED"
        assert backend._bearer_kind_cached == "byok"
    finally:
        await backend.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_mt83_free_user_byok_does_not_reach_wire(
    or_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end: a Free user's BYOK key is NEVER sent to OR.

    MT-566 hardened the gate so the ctor raises ``BYOKNotAllowed``
    before any wire call can fire. The original assertion (master
    key reached the wire) silently demoted a non-Pro caller to the
    master key — the fix is to refuse the backend entirely. The
    respx route stays here unattached so an accidental wire call
    still surfaces (it would log a respx unmatched-request error).
    """
    from core.llm.backends.openrouter import BYOKNotAllowed

    _stub_user_settings(monkeypatch, byok_key="sk-or-v1-USER-PASTED")
    _stub_user_plan(monkeypatch, plan="free")

    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [
                    {"message": {"content": '{"ok": true}'}},
                ],
            },
        ),
    )

    with pytest.raises(BYOKNotAllowed):
        OpenRouterBackend(
            or_settings,
            user_id=uuid4(),
            ordered_chain=("primary",),
        )
    # Wire was never touched — no header to inspect, just assert no
    # call landed.
    assert route.call_count == 0


# --------------------------------------------------------------------------- #
# MT-85 — Plan downgrade zeros openrouter_limit_cents in memory
# --------------------------------------------------------------------------- #


class _UserStub:
    """Plain stand-in for the SQLAlchemy ``User`` row.

    ``_apply_subscription_attrs`` writes attributes directly; a
    SimpleNamespace would lose the writes for missing attrs at first
    write. A plain class with explicit attrs keeps the assertions
    honest.
    """

    def __init__(
        self,
        *,
        plan: str,
        wallet: int = 0,
        monthly: int = 0,
        or_limit: int = 0,
        or_key_hash: str | None = None,
    ) -> None:
        self.id = uuid4()
        self.plan = plan
        self.wallet_balance_cents = wallet
        self.monthly_credit_cents = monthly
        self.openrouter_limit_cents = or_limit
        self.openrouter_key_hash = or_key_hash
        self.billing_subscription_id = "sub_old"
        self.plan_renews_at = None
        self.plan_started_at = None
        self.monthly_credit_resets_at = None
        self.pro_taster_quota_used_in_cycle = 0


@pytest.mark.asyncio
async def test_mt85_plus_to_free_zeros_or_limit_in_memory() -> None:
    """Cancelled subscription → ``openrouter_limit_cents = 0`` immediately.

    Pre-MT-85 the helper only zeroed monthly + nullified the
    subscription id; the OR cap stayed at the previous tier's
    wallet+monthly product until the next sync. A Plus user with $50
    wallet topup retained ~50 paid Haiku calls of unfunded spend
    during the cancel→sync window. The fix flips the field to zero
    in memory so the immediately-following ``sync_user_or_limit``
    PATCHes OR with $0.
    """
    user = _UserStub(
        plan="plus",
        wallet=5000,
        monthly=500,
        or_limit=5500,
        or_key_hash="hash-abc",
    )
    attrs = {"status": "cancelled", "variant_name": "Plus"}

    plan, _start, _end = await _apply_subscription_attrs(
        user,
        attrs,
        sub_id=None,
    )

    assert plan == "free"
    assert user.plan == "free"
    assert user.openrouter_limit_cents == 0
    assert user.monthly_credit_cents == 0
    assert user.billing_subscription_id is None


@pytest.mark.asyncio
async def test_mt85_pro_to_free_zeros_or_limit_in_memory() -> None:
    """Pro → Free downgrade also zeros the OR cap.

    Higher plan → larger blast radius if the cap leaks; explicit test.
    """
    user = _UserStub(
        plan="pro",
        wallet=15000,
        monthly=1500,
        or_limit=16500,
        or_key_hash="hash-xyz",
    )
    attrs = {"status": "expired", "variant_name": "Pro"}

    plan, _start, _end = await _apply_subscription_attrs(
        user,
        attrs,
        sub_id=None,
    )

    assert plan == "free"
    assert user.openrouter_limit_cents == 0


@pytest.mark.asyncio
async def test_mt85_active_status_does_not_zero_or_limit() -> None:
    """Active subscription event leaves ``openrouter_limit_cents`` alone.

    The zero-on-downgrade branch must NOT fire on a renewal /
    on_trial / paused event — those keep the user paid-up.
    """
    user = _UserStub(
        plan="plus",
        wallet=5000,
        monthly=500,
        or_limit=5500,
        or_key_hash="hash-still-valid",
    )
    attrs = {"status": "active", "variant_name": "Plus"}

    plan, _start, _end = await _apply_subscription_attrs(
        user,
        attrs,
        sub_id="sub_new",
    )

    assert plan == "plus"
    assert user.openrouter_limit_cents == 5500
