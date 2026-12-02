"""MT-957 — write helper for the ``maintenance_run_log`` sidecar table.

Tiny shim that maintenance bodies call to push a breadcrumb the admin
"live logs" drawer can tail. Two call shapes:

* :func:`write_log` — caller already holds an :class:`AsyncSession`
  (the scheduler body inside :func:`with_advisory_lock`). Writes on
  that session so the breadcrumb shares the run's transaction; if the
  body raises, both the logs and the ``ok=true`` UPDATE roll back.
* :func:`write_log_detached` — caller does not own a session (e.g. the
  trigger endpoint that wants to seed an "operator triggered" line
  before the body picks up). Opens a fresh session, commits.

Both shapes share :func:`_normalise` (level → one of
``info``/``warn``/``error``; message capped at 4 KiB).

Existing job bodies that pre-date MT-957 simply do not call this
helper — the drawer's empty state covers that case.
"""

from __future__ import annotations

import logging
from typing import Final, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.engine import get_session

log = logging.getLogger(__name__)

_MESSAGE_MAX: Final[int] = 4096
_LEVELS: Final[frozenset[str]] = frozenset({"info", "warn", "error"})

LogLevel = Literal["info", "warn", "error"]

_INSERT_SQL: Final[str] = (
    "INSERT INTO maintenance_run_log (run_id, level, message) "
    "VALUES (:rid, :lvl, :msg)"
)


def _normalise(level: str, message: str) -> tuple[str, str]:
    """Coerce ``level`` to one of :data:`_LEVELS`; truncate ``message``."""
    norm = level.lower().strip()
    if norm == "warning":
        norm = "warn"
    if norm not in _LEVELS:
        norm = "info"
    if len(message) > _MESSAGE_MAX:
        message = message[: _MESSAGE_MAX - 1] + "…"
    return norm, message


async def write_log(
    session: AsyncSession,
    run_id: int,
    level: str,
    message: str,
) -> None:
    """Insert one row on the caller's session.

    Best-effort: a write failure is logged at ``warning`` and swallowed
    — observability noise must never fail a maintenance body. The
    caller's transaction semantics decide commit vs rollback.

    Args:
        session: live :class:`AsyncSession` (caller owns commits).
        run_id:  parent ``maintenance_runs.id``.
        level:   one of ``info``/``warn``/``error``.
        message: human-readable breadcrumb (capped at 4 KiB).
    """
    if not run_id:
        return
    norm_level, norm_message = _normalise(level, message)
    try:
        await session.execute(
            text(_INSERT_SQL),
            {"rid": run_id, "lvl": norm_level, "msg": norm_message},
        )
    except Exception as exc:
        log.warning(
            "log_tap.write_failed run_id=%s level=%s err=%s",
            run_id, norm_level, exc,
        )


async def write_log_detached(
    run_id: int,
    level: str,
    message: str,
) -> None:
    """Insert one row on a fresh session and commit independently.

    Best-effort with the same failure semantics as :func:`write_log`.
    """
    if not run_id:
        return
    norm_level, norm_message = _normalise(level, message)
    try:
        async with get_session() as session:
            await session.execute(
                text(_INSERT_SQL),
                {"rid": run_id, "lvl": norm_level, "msg": norm_message},
            )
            await session.commit()
    except Exception as exc:
        log.warning(
            "log_tap.write_detached_failed run_id=%s level=%s err=%s",
            run_id, norm_level, exc,
        )


__all__ = ["LogLevel", "write_log", "write_log_detached"]
