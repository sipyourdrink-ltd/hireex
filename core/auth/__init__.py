"""App-side auth primitives that complement GoTrue (MT-21).

The ``sessions`` submodule projects every issued GoTrue JWT into a
``user_sessions`` row so we can:

* Track ``last_active_at`` per token without GoTrue's refresh window.
* Revoke a single JWT on logout (``revoke_session``).
* Force-logout every active session for a user (``revoke_all_for_user``)
  — consumed by the admin "kill all sessions" button in MT-19.

The auth dep in :mod:`api.deps.auth` upserts the row on JWT verify and
short-circuits to 401 when ``revoked_at IS NOT NULL`` for the presented
``jti``. A revoked JWT therefore stops working immediately, even though
its signature is still cryptographically valid until ``exp``.
"""

from __future__ import annotations

from core.auth.sessions import (
    is_revoked,
    record_session,
    revoke_all_for_user,
    revoke_session,
)

__all__ = [
    "is_revoked",
    "record_session",
    "revoke_all_for_user",
    "revoke_session",
]
