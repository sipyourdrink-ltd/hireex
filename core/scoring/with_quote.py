"""Wallet-aware scoring wrapper (MT-16).

Wraps :func:`core.scoring.per_user.score_and_persist` with the
quote → LLM call → consume cycle:

1. Quote the call against :func:`core.billing.wallet.quote_call`.
2. If the model is paid and the wallet can't cover, raise
   :class:`InsufficientFunds` immediately.
3. Run the wrapped LLM ``score_and_persist`` call.
4. On success: consume the wallet (one transaction insert into
   ``model_calls`` + ``wallet_ledger``), stamp ``model_used`` and
   ``cost_cents_*`` onto the matching ``job_scores`` row.
5. On failure: refund the optimistic decrement (if any) and re-raise.

The free-model path skips the wallet decrement but still writes the
``model_calls`` audit row so the daily-cap and analytics path stay
homogeneous.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.billing import wallet as _wallet
from core.billing.openrouter import (
    OpenRouterManagementError,
    fetch_generation_cost,
)
from core.billing.pricing import get_entry, is_free
from core.scoring.per_user import ScorePayload, score_and_persist

logger = logging.getLogger(__name__)


class ScoringWithQuoteError(RuntimeError):
    """Raised when the LLM call fails after a quote was issued."""


async def _stamp_job_score_audit(
    session: AsyncSession,
    *,
    user_id: UUID | str,
    job_id: int,
    model: str,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    cost_cents_actual: int | None,
    cost_cents_charged: int | None,
) -> None:
    """Write the per-row audit columns onto ``job_scores``.

    The ``UPDATE`` is keyed on ``(user_id, job_id)`` — the canonical
    upsert in :func:`core.scoring.per_user.upsert_job_score` already
    landed the row; we only annotate the audit columns.
    """
    await session.execute(
        text(
            f"""
            UPDATE job_scores
               SET model_used = :model,
                   prompt_tokens = :pt,
                   completion_tokens = :ct,
                   cost_cents_actual = :actual,
                   cost_cents_charged = :charged
             WHERE user_id = {_wallet._uid_cast(session)}
               AND job_id = :jid
            """,
        ),
        {
            "model": model,
            "pt": prompt_tokens,
            "ct": completion_tokens,
            "actual": cost_cents_actual,
            "charged": cost_cents_charged,
            "uid": str(user_id),
            "jid": job_id,
        },
    )


async def _flip_pre_row_status(
    session: AsyncSession,
    *,
    pre_row_id: int,
    new_status: str,
    actual_cents: int | None = None,
) -> None:
    """UPDATE the ``model_calls`` pre-row to its terminal status.

    L3→L4 hand-off: rows enter as ``'authorising'`` and flip to either
    ``'completed'`` (OR 2xx) or ``'rejected_by_or'`` (OR 402). The
    cost-canary uses the unfunded delta on ``'completed'`` rows; an
    unflipped ``'authorising'`` row past 1h is a stuck-worker signal.

    MT-123: ``actual_cents`` populates ``cost_cents_actual`` on the
    pre-row when the call lands successfully — mirrors the sweep's
    ``_FLIP_COMPLETED`` so the canary's ``sum(actual) - sum(charged)``
    nets to the real delta instead of a phantom ``-charged`` per call.
    Skipped on the rejection path (``actual_cents=None``) since OR
    never billed for a 402.
    """
    if actual_cents is not None:
        await session.execute(
            text(
                """
                UPDATE model_calls
                   SET status = :new_status,
                       cost_cents_actual = :actual
                 WHERE id = :rid
                """,
            ),
            {
                "new_status": new_status,
                "actual": int(actual_cents),
                "rid": int(pre_row_id),
            },
        )
        return
    await session.execute(
        text(
            """
            UPDATE model_calls
               SET status = :new_status
             WHERE id = :rid
            """,
        ),
        {"new_status": new_status, "rid": int(pre_row_id)},
    )


def _looks_like_or_credit_limit(exc: BaseException) -> bool:
    """Return ``True`` when ``exc`` carries OR's "credit limit reached" signal.

    OR responds 402 with body containing ``"credit limit"`` (case-
    insensitive) when a per-key cap is hit. We pattern-match on the
    string instead of the status code because the exception class
    flattens both into ``OpenRouterManagementError``.
    """
    msg = repr(exc).lower()
    return "credit limit" in msg or " 402 " in f" {msg} "


async def score_and_persist_with_wallet(
    session: AsyncSession,
    *,
    user_id: UUID,
    job_id: int,
    plan: str,
    threshold: float,
    shadow: bool,
    model: str,
    llm_call: Callable[[], Awaitable[ScorePayload]],
    extract_meta: Callable[[Any], tuple[int | None, int | None, str | None]]
    | None = None,
    min_audit_rows: int = 0,
    max_disagreement: float | None = None,
    has_byok: bool = False,
    is_admin: bool = False,
) -> tuple[ScorePayload, str, _wallet.ChargeReceipt | None]:
    """Wallet-aware variant of :func:`score_and_persist`.

    Behaviour matrix:

    * **Donor short-circuit (reuse-eligible + shadow=False + viable
      donor)** — :func:`score_and_persist` returns
      ``origin = "copied_from_user_<UUID>"`` and the LLM thunk never
      fires. The wallet is NOT debited; the Plus-tier optimistic
      taster increment from :func:`quote_call` is rolled back; the
      L3 pre-row flips to ``'orphaned'`` so the cost canary doesn't
      flag it. ``receipt`` returned is ``None``. Reuse eligibility
      is computed by :func:`core.scoring.per_user.reuse_policy` over
      ``(plan, has_byok, is_admin)``.
    * **LLM path (free or paid model)** — the thunk runs,
      :func:`consume_call` writes the ``model_calls`` audit row and
      decrements the wallet (zero-charge for free models, catalog
      ``charged_cents_per_call`` for paid). The L3 pre-row flips to
      ``'completed'``. ``receipt`` is the :class:`ChargeReceipt`.

    Args:
        session: Active :class:`AsyncSession`. Caller commits the
            transaction containing this call.
        user_id: UUID of the calling user.
        job_id: ``job_listings.id`` of the scored row.
        plan: Plan slug (``free`` / ``plus`` / ``pro``).
        threshold: Donor cosine floor (passed through).
        shadow: Donor shadow-mode flag (passed through).
        model: Catalog slug being charged for.
        llm_call: Awaitable producing the scored payload.
        extract_meta: Optional hook returning
            ``(prompt_tokens, completion_tokens, or_generation_id)``
            from the wrapped result. Called between the LLM result and
            the wallet consume step. Default returns three ``None``s.
        has_byok: ``True`` when the user has BYOK active. Routed
            through :func:`reuse_policy` so Pro+BYOK forces the LLM
            path (honour intent — they paid for the model).
        is_admin: ``True`` for admins / ultra-admins. Routed through
            :func:`reuse_policy` so admin debug runs hit the LLM.

    Returns:
        ``(payload, origin, receipt)`` — ``receipt`` is ``None`` for
        the donor short-circuit path; otherwise the
        :class:`ChargeReceipt` from :func:`consume_call`.

    Raises:
        InsufficientFunds: Wallet can't cover the quote.
        PlanGated / PlanCapExceeded: Re-raised from quote.
        ScoringWithQuoteError: Wraps an exception from ``llm_call``;
            the wallet has been refunded before this is raised.
    """
    # MT-23: ``write_pre_row=True`` — the L3 invariant. Paid + plan-clean
    # + affordable calls get an ``'authorising'`` ``model_calls`` row
    # before we hand off to L4 (the per-user OR sub-key). The pre-row
    # flips to ``'completed'`` on OR 2xx (below) or
    # ``'rejected_by_or'`` on the OR 402 (= L1/L2/L3 escape, klaxon).
    quote = await _wallet.quote_call(
        session=session,
        user_id=user_id,
        model=model,
        write_pre_row=True,
    )
    pre_row_id = quote.authorising_call_id
    if not quote.affordable:
        raise _wallet.InsufficientFunds(
            f"wallet cannot cover {quote.charged_cents}¢ for {model}",
        )

    try:
        payload, origin = await score_and_persist(
            session,
            user_id=user_id,
            job_id=job_id,
            plan=plan,
            threshold=threshold,
            shadow=shadow,
            llm_call=llm_call,
            min_audit_rows=min_audit_rows,
            max_disagreement=max_disagreement,
            has_byok=has_byok,
            is_admin=is_admin,
        )
    except Exception as exc:
        # If OR rejected the call with "credit limit reached", L4 has
        # caught a layer-1/2/3 escape — log CRITICAL so the operator
        # sees the breach immediately, then mark the pre-row.
        is_credit_limit = _looks_like_or_credit_limit(exc)
        if pre_row_id and is_credit_limit:
            try:
                await _flip_pre_row_status(
                    session,
                    pre_row_id=pre_row_id,
                    new_status="rejected_by_or",
                )
            except Exception:  # observational; never re-raise on audit failure
                logger.exception(
                    "scoring_with_quote.flip_pre_row_failed pre_row_id=%s",
                    pre_row_id,
                )
            logger.critical(
                "cost_runaway.l4_rejection user_id=%s job_id=%s model=%s "
                "pre_row_id=%s reason=or_credit_limit_reached",
                user_id,
                job_id,
                model,
                pre_row_id,
            )
        elif pre_row_id:
            # MT-899: flip the pre-row to ``failed_llm`` for every other
            # LLM-side failure (httpx timeout, OpenRouterPayloadError,
            # ValidationError, AllTiersExhausted, generic Python errors).
            # Pre-fix the pre-row stayed at ``'authorising'`` and the
            # 1-hour ``authorising_sweep`` cron was the only janitor —
            # cost-canary attribution stayed stale for up to 60 minutes.
            # The new terminal status is excluded from canary unfunded
            # math (same as the other terminal pre-row statuses) and
            # surfaces the crash gap immediately.
            try:
                await _flip_pre_row_status(
                    session,
                    pre_row_id=pre_row_id,
                    new_status="failed_llm",
                )
                logger.warning(
                    "scoring_with_quote.pre_row_flipped pre_row_id=%s "
                    "from=authorising to=failed_llm cause=%s",
                    pre_row_id,
                    exc.__class__.__name__,
                )
            except Exception:  # observational; never re-raise on audit failure
                logger.exception(
                    "scoring_with_quote.flip_pre_row_failed_llm pre_row_id=%s",
                    pre_row_id,
                )
        logger.exception(
            "scoring_with_quote.llm_failed user_id=%s job_id=%s model=%s",
            user_id,
            job_id,
            model,
        )
        # No decrement happened yet (the wallet is debited *after* the
        # LLM resolves), so there is nothing to refund. Surface a
        # canonical error type so callers can map it to 502.
        # MT-121: roll back the optimistic ``pro_taster_quota_used_in_cycle``
        # increment that ``quote_call(write_pre_row=True)`` applied. Without
        # this, every Plus-tier LLM failure permanently burns one taster.
        # Floor at zero so a stale fixture row cannot go negative.
        if plan == "plus":
            try:
                from sqlalchemy import text as _text

                await session.execute(
                    _text(
                        "UPDATE users "
                        "SET pro_taster_quota_used_in_cycle = "
                        "    GREATEST(pro_taster_quota_used_in_cycle - 1, 0) "
                        f"WHERE id = {_wallet._uid_cast(session)}",
                    ),
                    {"uid": str(user_id)},
                )
            except Exception:
                logger.exception(
                    "scoring_with_quote.taster_decrement_failed user_id=%s",
                    user_id,
                )
        raise ScoringWithQuoteError(
            f"LLM call failed for {model}: {exc!r}",
        ) from exc

    # MT-550: donor-reuse short-circuit detection. When ``origin``
    # starts with ``"copied_from_user_"`` the LLM was NOT invoked —
    # ``score_and_persist`` copied a peer's row instead. The donor
    # branch is gated on ``plan == "pro"`` upstream (no Plus or Free
    # caller can reach this state), so the only cleanup is:
    #   * skip the wallet ``consume_call`` entirely (no LLM cost);
    #   * mark the L3 pre-row as ``'orphaned'`` so the cost canary
    #     doesn't flag it as a stuck authorising row.
    # The per-row audit columns stay NULL on the copied row — the
    # upsert path already stamped ``score_origin = copied_from_user_<UUID>``
    # and ``score_origin_similarity``, which is the canonical signal
    # for finance reconciliation to identify the no-charge branch.
    if origin.startswith("copied_from_user_"):
        if pre_row_id:
            try:
                await _flip_pre_row_status(
                    session,
                    pre_row_id=pre_row_id,
                    new_status="orphaned",
                )
            except Exception:
                logger.exception(
                    "scoring_with_quote.flip_pre_row_donor_failed pre_row_id=%s",
                    pre_row_id,
                )
        logger.info(
            "scoring_with_quote.donor_short_circuit user_id=%s job_id=%s origin=%s",
            user_id,
            job_id,
            origin,
        )
        return payload, origin, None

    # Free models: write a model_calls audit row but do NOT touch the
    # wallet. The audit row goes through ``consume_call`` because that
    # function is the single writer for ``model_calls``.
    pt = ct = None
    gen_id: str | None = None
    if extract_meta is not None:
        try:
            pt, ct, gen_id = extract_meta(payload)
        except Exception:  # observational; never fail scoring on meta
            logger.exception("scoring_with_quote.extract_meta_failed")

    actual_cents: int | None = None
    if gen_id and not is_free(model):
        # Best-effort cost lookup. Failure → fall back to the catalog
        # rack rate so the ledger never carries a bogus zero.
        # MT-981: catch ``Exception`` (not just ``OpenRouterManagementError``)
        # so a tenacity wrapper, httpx network blip, JSON-decode error or
        # any other transient cost-lookup failure NEVER aborts the score
        # transaction. The LLM has already returned successfully; losing
        # the score because the post-completion ``/generation/{id}``
        # returned a 404 (OR replication lag) is the bug we shipped at
        # 14:40 UTC and watched stall the drain for 2+ hours.
        try:
            actual_cents = await fetch_generation_cost(gen_id)
        except Exception:
            logger.warning(
                "scoring_with_quote.cost_lookup_failed gen_id=%s",
                gen_id,
                exc_info=True,
            )

    receipt: _wallet.ChargeReceipt | None = None
    try:
        receipt = await _wallet.consume_call(
            session=session,
            user_id=user_id,
            model=model,
            prompt_tokens=pt,
            completion_tokens=ct,
            or_generation_id=gen_id,
            job_id=job_id,
            cost_cents_actual=actual_cents,
        )
    except Exception:
        # The LLM ran successfully — the user got a result. We must
        # refund nothing (no decrement happened) but the failure to
        # land the audit row is a real problem; let it surface.
        logger.exception(
            "scoring_with_quote.consume_failed user_id=%s model=%s",
            user_id,
            model,
        )
        raise

    entry = get_entry(model)
    await _stamp_job_score_audit(
        session,
        user_id=user_id,
        job_id=job_id,
        model=model,
        prompt_tokens=pt,
        completion_tokens=ct,
        cost_cents_actual=receipt.actual_cents if receipt else 0,
        cost_cents_charged=receipt.charged_cents if receipt else 0,
    )
    _ = entry  # entry already consumed inside consume_call; kept for clarity.

    # MT-23: flip the L3 pre-row to ``'completed'`` once the OR call
    # has landed and the wallet has been debited. The pre-row is a
    # *separate* ``model_calls`` row from the consume audit row above
    # — keeping them distinct lets the cost canary tell apart
    # "L3 authorised → L4 succeeded" from "L4 rejected (klaxon)".
    # MT-123: copy the receipt's ``actual_cents`` onto the pre-row so
    # the canary's ``sum(actual) - sum(charged)`` aggregate is honest
    # — pre-fix the pre-row stayed ``actual=NULL`` (= 0) and biased
    # daily ``unfunded`` strongly negative, masking real breaches.
    if pre_row_id:
        try:
            flip_actual: int | None = (
                receipt.actual_cents if receipt is not None else actual_cents
            )
            await _flip_pre_row_status(
                session,
                pre_row_id=pre_row_id,
                new_status="completed",
                actual_cents=flip_actual,
            )
        except Exception:  # observational; never fail scoring on audit miss
            logger.exception(
                "scoring_with_quote.flip_pre_row_failed pre_row_id=%s",
                pre_row_id,
            )

    return payload, origin, receipt


__all__ = ["ScoringWithQuoteError", "score_and_persist_with_wallet"]
