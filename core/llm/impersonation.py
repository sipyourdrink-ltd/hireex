"""Refuse model calls while an admin is impersonating a user.

Every model call made for a user runs on that user's own provider key.
While an admin impersonates the user, such a call would spend the
user's key on the operator's initiative, so it is refused at two layers:

- the API refuses LLM routes up front (``api.deps.auth``) with a 403;
- the backend constructor and the per-call bearer resolver refuse too
  (:func:`refuse_llm_during_impersonation`), using a request-scoped
  context variable that ``get_current_user`` sets on every request.

The marker is a :class:`contextvars.ContextVar`, so it follows the
request into tasks it spawns and never leaks into another request.
"""

from __future__ import annotations

import contextvars
from typing import Any

from core.llm.errors import LLMBlockedDuringImpersonationError

_IMPERSONATING_ACTOR: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "hireex_llm_impersonating_actor",
    default=None,
)


def set_impersonation_actor(actor_id: Any | None) -> None:
    """Record the real admin behind the current request, or clear it.

    ``get_current_user`` calls this on every request: with the admin's
    id when an impersonation swap is active, with ``None`` otherwise.
    """
    _IMPERSONATING_ACTOR.set(str(actor_id) if actor_id is not None else None)


def impersonation_actor() -> str | None:
    """Return the impersonating admin's id for this context, if any."""
    return _IMPERSONATING_ACTOR.get()


def refuse_llm_during_impersonation(user_id: Any | None = None) -> None:
    """Raise :class:`LLMBlockedDuringImpersonationError` under impersonation."""
    actor = _IMPERSONATING_ACTOR.get()
    if actor is not None:
        raise LLMBlockedDuringImpersonationError(user_id=user_id, actor_id=actor)


__all__ = (
    "impersonation_actor",
    "refuse_llm_during_impersonation",
    "set_impersonation_actor",
)
