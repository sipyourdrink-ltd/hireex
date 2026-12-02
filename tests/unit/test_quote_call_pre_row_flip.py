"""MT-899: pre-row flips to ``failed_llm`` on every non-credit-limit raise.

Pre-fix only the ``_looks_like_or_credit_limit`` path flipped the L3
pre-row out of ``'authorising'``. Every other failure (httpx timeout,
``OpenRouterPayloadError``, pydantic ``ValidationError``,
``AllTiersExhausted``, generic Python errors) left the pre-row stuck
until the 1-hour ``authorising_sweep`` cron caught it — so cost-canary
attribution stayed stale for up to 60 minutes per crash.

These tests parametrize the catch block over the realistic failure
classes and assert the pre-row flips to a new terminal status that is
excluded from the canary's unfunded math (any non-NULL status is).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


# Tiny in-memory schema covering ``model_calls`` + the rows that
# ``score_and_persist_with_wallet`` touches indirectly. We do NOT
# exercise the full wallet path; instead we verify the flip helper
# against the real SQL.
@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE model_calls ("
                " id INTEGER PRIMARY KEY,"
                " user_id TEXT,"
                " model TEXT,"
                " cost_cents_actual INTEGER,"
                " cost_cents_charged INTEGER,"
                " status TEXT,"
                " created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed_pre_row(
    session: AsyncSession,
    *,
    user_id: UUID,
    model: str,
) -> int:
    """Insert an ``'authorising'`` pre-row and return its id."""
    res = await session.execute(
        text(
            "INSERT INTO model_calls (user_id, model, cost_cents_charged, status) "
            "VALUES (:uid, :model, 0, 'authorising')",
        ),
        {"uid": str(user_id), "model": model},
    )
    await session.commit()
    # sqlite returns lastrowid; PG would use RETURNING.
    return int(res.lastrowid)  # type: ignore[union-attr]


async def _row_status(session: AsyncSession, *, pre_row_id: int) -> str | None:
    res = await session.execute(
        text("SELECT status FROM model_calls WHERE id = :rid"),
        {"rid": pre_row_id},
    )
    row = res.first()
    return row.status if row is not None else None


@pytest.mark.asyncio
async def test_flip_pre_row_status_to_failed_llm(session: AsyncSession) -> None:
    """The flip helper writes the new terminal status without touching cost.

    Direct unit test on ``_flip_pre_row_status`` — the with_quote
    catch block calls this on the generic-failure branch.
    """
    from core.scoring.with_quote import _flip_pre_row_status

    uid = uuid4()
    pre_row_id = await _seed_pre_row(session, user_id=uid, model="openai/gpt-5-mini")
    assert await _row_status(session, pre_row_id=pre_row_id) == "authorising"

    await _flip_pre_row_status(
        session,
        pre_row_id=pre_row_id,
        new_status="failed_llm",
    )
    await session.commit()
    assert await _row_status(session, pre_row_id=pre_row_id) == "failed_llm"


@pytest.mark.parametrize(
    "exc_factory",
    [
        pytest.param(
            lambda: httpx.TimeoutException("timeout reading body"),
            id="httpx_timeout",
        ),
        pytest.param(
            lambda: RuntimeError("AllTiersExhausted: all 5 tiers 502'd"),
            id="all_tiers_exhausted",
        ),
        pytest.param(
            lambda: ValueError("OpenRouterPayloadError: missing choices"),
            id="payload_error",
        ),
        pytest.param(
            lambda: RuntimeError("ValidationError: bad shape"),
            id="validation_error",
        ),
        pytest.param(
            lambda: RuntimeError("kaboom"),
            id="generic_python",
        ),
    ],
)
@pytest.mark.asyncio
async def test_with_quote_flips_pre_row_on_generic_failure(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Any,
) -> None:
    """``score_and_persist_with_wallet`` flips the pre-row to ``failed_llm``.

    Stubs the wallet quote helper to issue a known pre-row id, then
    raises the parametrised LLM exception inside ``score_and_persist``.
    The wrapper must catch + flip + re-raise as ``ScoringWithQuoteError``.
    """
    from core.billing import wallet as wallet_mod
    from core.scoring import with_quote as wq_mod
    from core.scoring.with_quote import (
        ScoringWithQuoteError,
        score_and_persist_with_wallet,
    )

    uid = uuid4()
    pre_row_id = await _seed_pre_row(
        session,
        user_id=uid,
        model="openai/gpt-5-mini",
    )

    class _FakeQuote:
        def __init__(self, rid: int) -> None:
            self.authorising_call_id = rid
            self.affordable = True
            self.charged_cents = 1

    async def _fake_quote_call(**_kw: Any) -> _FakeQuote:
        return _FakeQuote(pre_row_id)

    async def _failing_score_and_persist(*_a: Any, **_kw: Any) -> Any:
        raise exc_factory()

    monkeypatch.setattr(wallet_mod, "quote_call", _fake_quote_call)
    monkeypatch.setattr(wq_mod, "score_and_persist", _failing_score_and_persist)

    async def _llm_thunk() -> Any:  # never invoked
        raise AssertionError("llm_call should not run when score_and_persist raises")

    with pytest.raises(ScoringWithQuoteError):
        await score_and_persist_with_wallet(
            session,
            user_id=uid,
            job_id=42,
            plan="pro",
            threshold=0.5,
            shadow=False,
            model="openai/gpt-5-mini",
            llm_call=_llm_thunk,
        )
    # The wrapper rolls the txn forward implicitly via session.execute;
    # commit so the assertion sees the flipped state.
    await session.commit()
    final = await _row_status(session, pre_row_id=pre_row_id)
    assert final == "failed_llm", (
        f"pre-row must flip to 'failed_llm' on generic LLM failure; "
        f"got status={final!r}"
    )


@pytest.mark.asyncio
async def test_with_quote_keeps_credit_limit_branch_unchanged(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Credit-limit failures still flip to ``rejected_by_or`` (not failed_llm).

    Pinned by MT-23 design: the credit-limit branch is the canonical
    L4 alarm path; the new failed_llm flip must not regress it.
    """
    from core.billing import wallet as wallet_mod
    from core.scoring import with_quote as wq_mod
    from core.scoring.with_quote import (
        ScoringWithQuoteError,
        score_and_persist_with_wallet,
    )

    uid = uuid4()
    pre_row_id = await _seed_pre_row(
        session,
        user_id=uid,
        model="openai/gpt-5-mini",
    )

    class _FakeQuote:
        def __init__(self, rid: int) -> None:
            self.authorising_call_id = rid
            self.affordable = True
            self.charged_cents = 1

    async def _fake_quote_call(**_kw: Any) -> _FakeQuote:
        return _FakeQuote(pre_row_id)

    async def _failing_score_and_persist(*_a: Any, **_kw: Any) -> Any:
        # Mimic the OR 402 message shape that
        # ``_looks_like_or_credit_limit`` recognises.
        raise RuntimeError("OR returned 402 credit limit reached for sub-key")

    monkeypatch.setattr(wallet_mod, "quote_call", _fake_quote_call)
    monkeypatch.setattr(wq_mod, "score_and_persist", _failing_score_and_persist)

    async def _llm_thunk() -> Any:
        raise AssertionError("never reached")

    with pytest.raises(ScoringWithQuoteError):
        await score_and_persist_with_wallet(
            session,
            user_id=uid,
            job_id=42,
            plan="pro",
            threshold=0.5,
            shadow=False,
            model="openai/gpt-5-mini",
            llm_call=_llm_thunk,
        )
    await session.commit()
    final = await _row_status(session, pre_row_id=pre_row_id)
    assert final == "rejected_by_or", (
        f"credit-limit branch must keep flipping to 'rejected_by_or'; "
        f"got status={final!r}"
    )
