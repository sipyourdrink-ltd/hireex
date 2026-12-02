"""MT-518 — request-scoped impersonation marker (context-var).

Pre-MT-518 the impersonation flag rode on two surfaces that both
leak across helper-opened sessions:

1. ``target_row._impersonating`` — a Python attribute on the
   SQLModel ORM object. With ``expire_on_commit=False`` the attribute
   survives commits, but a helper that re-fetches the row via
   ``select(User).where(User.id == ...)`` gets a fresh ORM instance
   without the flag — and a real debit lands on the target's wallet.
2. ``session.info["impersonating"]`` — a SQLAlchemy-side dict that
   Postgres / pgbouncer cannot see. Any helper that opens a NEW
   ``get_session()`` (e.g. the wallet's ``consume_call`` if the route
   ever reaches into a new session) gets an unmarked session and
   debits as if no impersonation were active.

The fix: a process-wide :class:`contextvars.ContextVar` set by the
auth dep when the impersonation cookie is honoured and read by
``consume_call`` (and any future surface). ``ContextVar`` is the
canonical async-safe way to thread request state across coroutines —
it propagates into any task spawned inside the request and reverts
automatically on token reset, so concurrent requests cannot pollute
each other.
"""

from __future__ import annotations

from contextvars import ContextVar, Token

# Default ``False`` so the wallet treats a missing context-var (i.e.
# any code path that runs OUTSIDE a request, such as a worker job or
# a CLI script) as a real debit. A regression that forgets to set the
# var inside a request fails OPEN (real debit) — the safer side for
# the operator: the audit log immediately surfaces the missed
# impersonation, versus a silent debit on the wrong account.
_IMPERSONATING: ContextVar[bool] = ContextVar(
    "hireex_impersonating",
    default=False,
)


def set_impersonating() -> Token[bool]:
    """Mark the current request as impersonating.

    Returns a :class:`Token` that the caller MAY use to roll the
    context-var back via :func:`reset_impersonating`. The auth dep
    typically does NOT reset — the request finishes, the context
    pops on its own when the FastAPI dep yield returns.

    Returns:
        Token reference for explicit rollback (rarely needed).
    """
    return _IMPERSONATING.set(True)


def reset_impersonating(token: Token[bool]) -> None:
    """Roll the impersonating flag back to its previous state.

    Args:
        token: The :class:`Token` returned by :func:`set_impersonating`.
    """
    _IMPERSONATING.reset(token)


def is_impersonating() -> bool:
    """Return ``True`` iff the current async context is impersonating.

    The wallet's :func:`consume_call` reads this BEFORE issuing any
    debit; when it returns ``True`` the call returns a synthetic
    :class:`ChargeReceipt` with no DB write — paid surfaces are still
    QA-able as the target without burning the target's wallet.

    Returns:
        ``True`` for an active impersonation context, ``False`` otherwise.
    """
    return _IMPERSONATING.get()


__all__ = (
    "is_impersonating",
    "reset_impersonating",
    "set_impersonating",
)
