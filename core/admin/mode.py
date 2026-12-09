"""Preflight ↔ live mode resolver (MT-19).

The mode is the single switch that opens the public gate. Read order:

1. ``HIREEX_ADMIN__MODE`` env var (operator can hard-pin in prod ENV).
2. ``app_settings.mode`` row (operator UI writes here).
3. :class:`core.config.AdminSettings.mode` default (``preflight``).

Writes go to the ``app_settings`` row only — the env override stays
read-only by contract so a deploy-time pin can't be silently overridden
by an admin click.
"""

from __future__ import annotations

import json
import os
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings

AppMode = Literal["preflight", "live"]


_ENV_VAR = "HIREEX_ADMIN__MODE"
_MODE_KEY = "mode"


def _resolve_env() -> AppMode | None:
    """Return the env-pinned mode if any, else ``None``.

    Public despite the leading underscore — MT-621 surfaces the value
    on ``GET /admin/settings`` so the UI can render a "ENV PIN ACTIVE"
    badge and on ``POST /admin/settings/mode`` to refuse writes that
    would silently no-op against the env override.
    """
    raw = os.getenv(_ENV_VAR)
    if not raw:
        return None
    norm = raw.strip().lower()
    if norm in ("preflight", "live"):
        return norm  # type: ignore[return-value]
    return None


# MT-621: public alias so callers don't need to import a leading-
# underscore name.
resolve_env_pin = _resolve_env


async def get_mode(session: AsyncSession, settings: Settings) -> AppMode:
    """Resolve the current app mode (env → DB → default).

    Args:
        session: Per-request ``AsyncSession`` (used only when env is unset).
        settings: Parsed app settings; ``settings.admin.mode`` is the
            ultimate fallback.

    Returns:
        ``"preflight"`` or ``"live"``.
    """
    pinned = _resolve_env()
    if pinned is not None:
        return pinned
    row = await session.execute(
        text("SELECT value FROM app_settings WHERE key = :k").bindparams(
            k=_MODE_KEY,
        ),
    )
    raw = row.scalar_one_or_none()
    if raw is not None:
        # ``value`` is JSONB; psycopg returns it as a Python type
        # (str / dict / list) directly, but tolerate the string form
        # from drivers that don't auto-decode.
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                raw = raw.strip().strip('"')
        if isinstance(raw, str) and raw in ("preflight", "live"):
            return raw  # type: ignore[return-value]
    return settings.admin.mode


async def set_mode(
    session: AsyncSession,
    new_mode: AppMode,
    actor_user_id: str | None,
) -> None:
    """Persist a new mode value to ``app_settings`` (idempotent UPSERT).

    Args:
        session: Per-request ``AsyncSession`` — caller commits.
        new_mode: ``"preflight"`` or ``"live"``.
        actor_user_id: UUID of the user clicking the toggle (or ``None``
            for system writes).

    Raises:
        ValueError: ``new_mode`` is not one of the two allowed values.
    """
    if new_mode not in ("preflight", "live"):
        raise ValueError(f"Invalid mode {new_mode!r}; expected preflight|live")
    payload = json.dumps(new_mode)
    await session.execute(
        text(
            "INSERT INTO app_settings (key, value, updated_at, updated_by) "
            "VALUES (:k, CAST(:v AS JSONB), now(), CAST(:actor AS uuid)) "
            "ON CONFLICT (key) DO UPDATE SET "
            "value = EXCLUDED.value, "
            "updated_at = EXCLUDED.updated_at, "
            "updated_by = EXCLUDED.updated_by",
        ).bindparams(k=_MODE_KEY, v=payload, actor=actor_user_id),
    )
