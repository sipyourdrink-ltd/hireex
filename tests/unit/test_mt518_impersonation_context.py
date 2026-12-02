"""MT-518 — impersonation context-var + wallet dry-run regression.

Pre-MT-518 the impersonation marker rode on:

* ``target_row._impersonating`` — a Python attribute on the SQLModel
  ORM object. Any caller that re-fetched the row by id got a fresh
  instance without the flag — and a real debit landed on the target.
* ``session.info["impersonating"]`` — a SQLAlchemy-side dict that is
  invisible to a NEW session opened by a helper inside the request.

Both surfaces leak in the wild. The fix introduces
``core.billing.impersonation.set_impersonating`` — a process-wide
:class:`contextvars.ContextVar` that propagates into every coroutine
spawned from the request and reverts automatically when the dep
yields. ``consume_call`` reads it before any DB write; the dry-run
ChargeReceipt path is exercised here against a fresh session that
does NOT carry the legacy ``session.info`` flag.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import pytest

from core.billing import wallet as wallet_mod
from core.billing.impersonation import (
    is_impersonating,
    reset_impersonating,
    set_impersonating,
)


def test_context_var_default_is_false() -> None:
    """MT-518: a fresh context never claims impersonation.

    Workers, CLI scripts, and any code path that runs OUTSIDE a
    request must observe ``False`` so a real debit lands. The auth
    dep is the SOLE setter; a regression that forgets to call it
    fails OPEN (real debit + audit log surfaces the miss) — never
    closed (silent dry-run on a real billing path).
    """
    assert is_impersonating() is False


def test_set_then_reset_round_trips() -> None:
    """MT-518: explicit reset restores the previous state."""
    token = set_impersonating()
    try:
        assert is_impersonating() is True
    finally:
        reset_impersonating(token)
    assert is_impersonating() is False


@pytest.mark.asyncio
async def test_concurrent_tasks_do_not_share_context() -> None:
    """MT-518: a sibling coroutine without the flag must NOT inherit it.

    ``ContextVar`` propagates into tasks spawned INSIDE the current
    context (the right thing for an impersonated request), but a
    coroutine that runs in a parallel event-loop slot driven by a
    different request must observe its own default. Using
    ``asyncio.create_task`` without a parent context-var set proves
    the isolation: the child reads ``False`` even though we set the
    var on the parent AFTER the task was scheduled.
    """
    observations: dict[str, bool] = {}

    async def child() -> None:
        # Yield control so the parent has a chance to set the var.
        await asyncio.sleep(0)
        observations["child"] = is_impersonating()

    task = asyncio.create_task(child())
    token = set_impersonating()
    try:
        observations["parent"] = is_impersonating()
        await task
    finally:
        reset_impersonating(token)

    assert observations["parent"] is True
    # Child captured the parent's snapshot at create_task time, when
    # the var was still False — i.e. a sibling request's context is
    # immune to a peer's impersonation flag.
    assert observations["child"] is False


class _StubLockScope:
    """No-op async context manager for ``lock_scope``."""

    async def __aenter__(self) -> _StubLockScope:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


class _StubSession:
    """Minimal AsyncSession lookalike for ``consume_call`` happy-path."""

    def __init__(self) -> None:
        self.info: dict[str, Any] = {}
        self.executes: list[Any] = []

    async def execute(self, stmt: Any, params: Any = None) -> Any:
        self.executes.append((stmt, params))

        class _Result:
            def scalar(self) -> int:
                return 0

            def mappings(self) -> _Result:
                return self

            def first(self) -> dict[str, Any]:
                # Plenty of balance + fresh credits — a real debit
                # would otherwise short-circuit on InsufficientFunds
                # and never reach the impersonation guard.
                return {
                    "id": "00000000-0000-0000-0000-000000000001",
                    "plan": "pro",
                    "wallet_balance_cents": 10_000,
                    "wallet_lifetime_topup_cents": 10_000,
                    "monthly_credit_cents": 1_000,
                    "monthly_credit_resets_at": None,
                    "pro_taster_quota_used_in_cycle": 0,
                    "openrouter_key_hash": "h",
                    "plan_started_at": None,
                }

        return _Result()


@pytest.mark.asyncio
async def test_consume_call_dry_run_when_context_var_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-518: a fresh session with NO ``info["impersonating"]`` flag
    must still return a synthetic ChargeReceipt when the request
    context-var marks the request as impersonating.

    This is the regression: pre-MT-518 the wallet only checked
    ``session.info`` and a helper-opened session debited the target.
    The new ContextVar guards against any session boundary.
    """
    monkeypatch.setattr(wallet_mod, "lock_scope", lambda _s: _StubLockScope())

    session = _StubSession()
    # Invariant: the legacy ``session.info`` channel is empty so a
    # passing test PROVES the ContextVar is the load-bearing surface.
    assert "impersonating" not in session.info

    user_id = uuid4()
    token = set_impersonating()
    try:
        receipt = await wallet_mod.consume_call(
            session,  # type: ignore[arg-type]
            user_id=user_id,
            model="anthropic/claude-haiku-4.5",
            prompt_tokens=100,
            completion_tokens=50,
            or_generation_id="gen-1",
            job_id=None,
        )
    finally:
        reset_impersonating(token)

    # Synthetic receipt — no balance was actually debited.
    assert receipt.user_id == user_id
    assert receipt.balance_after_cents == 0
    assert receipt.monthly_credit_after_cents == 0
    assert receipt.ledger_id == 0
    assert receipt.model_call_id == 0
    # The dry-run path does NOT issue any UPDATE — only the read for
    # the quote runs. Two SELECTs land before the early return: the
    # advisory-lock attempt and the SELECT FOR UPDATE row read.
    update_calls = [s for (s, _p) in session.executes if "UPDATE users" in str(s)]
    assert update_calls == [], (
        "MT-518 regression: wallet must not UPDATE the user row on a "
        "dry-run impersonation path"
    )


@pytest.mark.asyncio
async def test_consume_call_real_debit_when_context_var_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-518: with the ContextVar cleared, the wallet path runs as
    normal (real debit). Sanity check that the guard does not flip
    ``True`` by default.
    """
    monkeypatch.setattr(wallet_mod, "lock_scope", lambda _s: _StubLockScope())

    session = _StubSession()
    assert "impersonating" not in session.info
    assert is_impersonating() is False

    # The full ``consume_call`` happy path needs more stubs than this
    # focused regression cares about — the key invariant is that the
    # early-return synthetic receipt branch is NOT taken when the
    # ContextVar is at its default value. We probe by checking that
    # the function attempts a real ``UPDATE users`` statement before
    # exiting (or fails with an attribute / DB error from the stub).
    # Any non-``ChargeReceipt(0,0,0,0)`` outcome confirms the guard
    # did not trip.
    try:
        await wallet_mod.consume_call(
            session,  # type: ignore[arg-type]
            user_id=uuid4(),
            model="anthropic/claude-haiku-4.5",
            prompt_tokens=100,
            completion_tokens=50,
            or_generation_id="gen-1",
            job_id=None,
        )
    except Exception:
        # A stub-shaped failure is fine — what matters is that we
        # got PAST the dry-run early return.
        pass
    update_attempts = [s for (s, _p) in session.executes if "UPDATE users" in str(s)]
    assert update_attempts, (
        "MT-518: with the ContextVar unset the wallet must enter the "
        "real-debit path (UPDATE users)."
    )
