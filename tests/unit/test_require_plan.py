"""MT-08 — ``require_plan`` + ``consume_cap`` dep tests.

Covers:
* ``require_plan`` returns the user when at-or-above the required tier
  and raises 402 otherwise (NOT 403 — the body shape lets the client
  distinguish "needs upgrade" from "real auth failure" even if a proxy
  rewrites the status code).
* ``resolve_cap_metric`` widens caps with the user's tier.
* ``at_least`` ordering matches ``PLAN_ORDER`` byte-for-byte.

Routes are exercised against ``api.main.app`` with the fixture-level
auth override from ``tests/conftest.py``; we just swap the override
to return a synthetic user with the desired plan slug.
"""

from __future__ import annotations

from uuid import uuid4

from fastapi import HTTPException
import httpx
import pytest

from api.deps.auth import get_current_user
from api.deps.plans import consume_cap, require_plan
from api.main import app
from core.billing.features import resolve_cap_metric
from core.billing.plans import (
    DEFAULT_PLANS,
    PLAN_ORDER,
    PLUS_PRO_TASTER_QUOTA_DEFAULT,
    Plan,
    at_least,
)
from core.db.models import User


def _user_with_plan(plan: str) -> User:
    return User(
        id=uuid4(),
        email=f"{plan}@hireex.test",
        is_admin=False,
        plan=plan,
    )


# --- pure-Python tier helpers ----------------------------------------------


def test_plan_order_byte_for_byte() -> None:
    assert PLAN_ORDER == (Plan.FREE, Plan.PLUS, Plan.PRO)


def test_at_least_accepts_strings_and_enum() -> None:
    assert at_least("free", "free")
    assert at_least("plus", "free")
    assert at_least("pro", "plus")
    assert at_least(Plan.PRO, Plan.PRO)
    assert not at_least("free", "plus")
    assert not at_least("plus", "pro")


def test_default_plans_match_amendment_table() -> None:
    """Verbatim-match the constants table from ticket §"Plan constants table"."""
    free = DEFAULT_PLANS["free"]
    plus = DEFAULT_PLANS["plus"]
    pro = DEFAULT_PLANS["pro"]
    assert free.price_cents == 0
    assert free.queries_max == 1
    assert free.runs_per_day == 1
    assert free.ranked_jobs_per_day == 20
    assert free.agents is False
    assert free.advanced_edit is False
    assert free.retention_days == 7
    assert free.monthly_credit_cents == 0

    assert plus.price_cents == 0  # operator-set; no shipped price
    assert plus.queries_max == 3
    assert plus.runs_per_day == 2
    assert plus.ranked_jobs_per_day == 30
    assert plus.agents is False
    assert plus.advanced_edit == "partial"
    assert plus.retention_days == 30
    assert plus.monthly_credit_cents == 500

    assert pro.price_cents == 0  # operator-set; no shipped price
    assert pro.queries_max is None
    assert pro.runs_per_day == 4
    assert pro.ranked_jobs_per_day is None
    assert pro.agents is True
    assert pro.advanced_edit is True
    assert pro.retention_days == 180
    assert pro.monthly_credit_cents == 2500


def test_pro_taster_quota_default() -> None:
    """The 10-Pro-call/cycle Plus mechanic — amendment 2026-04-25-b."""
    assert PLUS_PRO_TASTER_QUOTA_DEFAULT == 10


def test_resolve_cap_metric_widens_with_tier() -> None:
    assert resolve_cap_metric("score.rescore", Plan.FREE) == "score.rescore"
    assert resolve_cap_metric("score.rescore", Plan.PLUS) == "score.rescore.plus"
    assert resolve_cap_metric("score.rescore", Plan.PRO) == "score.rescore.pro"
    # Unknown base metric → unchanged.
    assert resolve_cap_metric("nope.unknown", Plan.PRO) == "nope.unknown"
    # Metric without per-tier specialisation → fallback.
    assert resolve_cap_metric("agent.start", Plan.PRO) == "agent.start"


# --- HTTP-level: routes return 402 below tier, 200 at-or-above -------------


@pytest.mark.asyncio
async def test_agent_start_403_for_free() -> None:
    """``/agent/start`` is admin-only post-MT-334.

    The plan gate is still in the dep stack (audited via
    :func:`test_route_plan_gate_matrix`), but
    :func:`require_engine_room_writes` runs first so a non-admin Free
    user 403s on the lifecycle boundary instead of leaking plan info.
    The 402-with-required_plan body shape is preserved for admin paths.
    """
    app.dependency_overrides[get_current_user] = lambda: _user_with_plan("free")
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post("/agent/start")
        assert resp.status_code == 403
        assert "admin" in resp.json()["detail"].lower()
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_agent_start_403_for_plus_nerd_pack() -> None:
    """A Plus subscriber (Nerd-Pack tier) still 403s on /agent/start.

    Mirrors the Free-tier case: ``require_engine_room_writes`` is the
    outermost dep so any non-admin caller — Plus or Pro Nerd Pack —
    cannot mutate the agent lifecycle. This is the MT-334 fix.
    """
    app.dependency_overrides[get_current_user] = lambda: _user_with_plan("plus")
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post("/agent/start")
        assert resp.status_code == 403
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_settings_commit_score_prompt_402_for_plus() -> None:
    """``/settings/commit/score_prompt`` is Pro-only."""
    app.dependency_overrides[get_current_user] = lambda: _user_with_plan("plus")
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/settings/commit/score_prompt",
                json={"content": "x"},
            )
        assert resp.status_code == 402
        assert resp.json()["detail"]["required_plan"] == "pro"
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_settings_commit_search_queries_402_for_free() -> None:
    """``/settings/commit/search_queries`` is Plus-or-above."""
    app.dependency_overrides[get_current_user] = lambda: _user_with_plan("free")
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/settings/commit/search_queries",
                json={"content": "x"},
            )
        assert resp.status_code == 402
        assert resp.json()["detail"]["required_plan"] == "plus"
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_require_plan_passes_at_or_above_tier() -> None:
    """At-tier and above must pass through the dep cleanly."""
    dep = require_plan("plus")
    user_plus = _user_with_plan("plus")
    user_pro = _user_with_plan("pro")
    assert (await dep(user=user_plus)) is user_plus
    assert (await dep(user=user_pro)) is user_pro


@pytest.mark.asyncio
async def test_require_plan_402_below_tier() -> None:
    dep = require_plan("pro")
    user_free = _user_with_plan("free")
    with pytest.raises(HTTPException) as info:
        await dep(user=user_free)
    assert info.value.status_code == 402
    assert info.value.detail["required_plan"] == "pro"
    assert info.value.detail["current_plan"] == "free"


@pytest.mark.asyncio
async def test_consume_cap_passes_when_no_cap_configured() -> None:
    """``query.create.pro`` has ``daily_cap=None`` → dep is a pass-through."""
    dep = consume_cap("query.create")
    user_pro = _user_with_plan("pro")
    # Should not even call Redis when the resolved row has no cap.
    result = await dep(user=user_pro)
    assert result is user_pro
