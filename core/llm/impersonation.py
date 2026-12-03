"""Refuse model calls that would spend a user's key on someone else's initiative.

Every model call made for a user runs on that user's own provider key (or
their own local model server), and a user's key is spent only by that
user's own actions. Two context markers enforce this at the backend layer:

- **Impersonation.** While an admin impersonates a user, any model call
  is refused. The API refuses LLM routes up front (``api.deps.auth``) with
  a 403, and the backend constructor and per-call bearer resolver refuse
  too (:func:`refuse_llm_during_impersonation`), using a request-scoped
  marker that ``get_current_user`` sets on every request.
- **Admin tools.** On an admin route (``require_admin`` /
  ``require_ultra_admin``), in a process an admin route or the admin
  pipeline starts, and in the operator CLI, model work may run only for
  the acting admin's own account. The marker holds that account's
  identifiers (id and e-mail); a backend built for any other user, or for
  no user, is refused with :class:`LLMBlockedForAdminToolError`. Child
  processes inherit the marker through :data:`ADMIN_TOOL_ENV`.

The markers are :class:`contextvars.ContextVar` values, so they follow the
request into tasks it spawns and never leak into another request.
"""

from __future__ import annotations

from collections.abc import Iterable
import contextvars
import os
from typing import Any

from core.llm.errors import (
    LLMBlockedDuringImpersonationError,
    LLMBlockedForAdminToolError,
)

#: Environment variable carrying the admin-tool marker into a child process
#: (comma-separated identifiers of the account it may run model work for).
ADMIN_TOOL_ENV = "HIREEX_LLM_ADMIN_TOOL_ACTOR"

_IMPERSONATING_ACTOR: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "hireex_llm_impersonating_actor",
    default=None,
)


def _norm(value: Any) -> str:
    return str(value).strip().lower()


def _identities(values: Iterable[Any] | None) -> frozenset[str] | None:
    if values is None:
        return None
    return frozenset(_norm(v) for v in values if v is not None and _norm(v))


def _admin_tool_from_env() -> frozenset[str] | None:
    raw = os.environ.get(ADMIN_TOOL_ENV)
    if raw is None:
        return None
    return _identities(raw.split(","))


_ADMIN_TOOL_ACTOR: contextvars.ContextVar[frozenset[str] | None] = (
    contextvars.ContextVar("hireex_llm_admin_tool_actor", default=None)
)
# A process started by an admin tool inherits the marker from its environment.
if (_inherited := _admin_tool_from_env()) is not None:
    _ADMIN_TOOL_ACTOR.set(_inherited)


def set_impersonation_actor(actor_id: Any | None) -> None:
    """Record the real admin behind the current request, or clear it.

    ``get_current_user`` calls this on every request: with the admin's
    id when an impersonation swap is active, with ``None`` otherwise.
    """
    _IMPERSONATING_ACTOR.set(str(actor_id) if actor_id is not None else None)


def impersonation_actor() -> str | None:
    """Return the impersonating admin's id for this context, if any."""
    return _IMPERSONATING_ACTOR.get()


def set_admin_tool_actor(identities: Iterable[Any] | None) -> None:
    """Mark the current context as an admin tool acting for ``identities``.

    ``identities`` are the acting admin's own account identifiers (id,
    e-mail). ``None`` clears the marker; ``get_current_user`` clears it on
    every request and the admin dependencies set it.
    """
    _ADMIN_TOOL_ACTOR.set(_identities(identities))


def admin_tool_actor() -> frozenset[str] | None:
    """Return the identifiers the current admin tool may use, if marked."""
    return _ADMIN_TOOL_ACTOR.get()


def admin_tool_env(identities: Iterable[Any]) -> dict[str, str]:
    """Return the environment entry that carries the marker to a child."""
    return {ADMIN_TOOL_ENV: ",".join(sorted(_identities(identities) or ()))}


def admin_tool_may_use(user_id: Any | None, identities: Iterable[Any]) -> bool:
    """Whether an admin tool acting for ``identities`` may run for ``user_id``."""
    allowed = _identities(identities) or frozenset()
    return user_id is not None and _norm(user_id) in allowed


def refuse_llm_during_impersonation(user_id: Any | None = None) -> None:
    """Refuse a model call for ``user_id`` that is not that user's own action.

    Raises:
        LLMBlockedDuringImpersonationError: an admin is impersonating the
            user in the current request.
        LLMBlockedForAdminToolError: the current context is an admin tool
            and ``user_id`` is not the acting admin's own account.
    """
    actor = _IMPERSONATING_ACTOR.get()
    if actor is not None:
        raise LLMBlockedDuringImpersonationError(user_id=user_id, actor_id=actor)
    allowed = _ADMIN_TOOL_ACTOR.get()
    if allowed is not None and not admin_tool_may_use(user_id, allowed):
        raise LLMBlockedForAdminToolError(user_id=user_id, actor_id=sorted(allowed))


__all__ = (
    "ADMIN_TOOL_ENV",
    "admin_tool_actor",
    "admin_tool_env",
    "admin_tool_may_use",
    "impersonation_actor",
    "refuse_llm_during_impersonation",
    "set_admin_tool_actor",
    "set_impersonation_actor",
)
