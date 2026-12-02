"""Admin settings route — mode toggle + plan overview (MT-19, MT-40).

Endpoints:

* ``GET  /admin/settings``               — current mode + effective plan values.
* ``POST /admin/settings/mode``          — flip preflight ↔ live (ULTRA-admin).
* ``POST /admin/settings/self-magic-link`` — operator self-service magic link.

Plan values are now DB-backed via ``pricing_config`` (MT-40). The GET
returns effective values (DB overrides merged over DEFAULT_PLANS). To
edit values, the operator uses ``PUT /admin/plans/{slug}``.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from api.deps.auth import CurrentUser
from core.admin import get_mode, set_mode, write_audit
from core.admin.mode import resolve_env_pin as _resolve_env_pin
from core.billing.plans import get_all_plans
from core.config import Settings, get_settings
from core.db.models import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/settings", tags=["admin", "settings"])


@router.get("")
async def settings_get(
    session: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Return the operator-tab payload (mode + effective plans + admin allowlist).

    MT-621: surface ``mode_source`` (``env``/``db``/``default``) and
    ``env_pin_active`` so the UI can render a "ENV PIN ACTIVE"
    warning + render the toggle as a non-interactive status badge
    when the env pin is in effect.
    """
    pinned_env = _resolve_env_pin()
    mode = await get_mode(session, settings)
    if pinned_env is not None:
        mode_source = "env"
    else:
        # Probe whether the DB has a row, otherwise the value came
        # from the static fallback in ``settings.admin.mode``.
        from sqlalchemy import text

        row = await session.execute(
            text("SELECT 1 FROM app_settings WHERE key = 'mode' LIMIT 1"),
        )
        mode_source = "db" if row.scalar_one_or_none() is not None else "default"
    effective = await get_all_plans(session)
    return {
        "mode": mode,
        "mode_source": mode_source,
        "env_pin_active": pinned_env is not None,
        "ultra_admins": list(settings.admin.ultra_admins),
        "plans": {
            slug: {
                "price_cents": entry.price_cents,
                "queries_max": entry.queries_max,
                "runs_per_day": entry.runs_per_day,
                "ranked_jobs_per_day": entry.ranked_jobs_per_day,
                "agents": entry.agents,
                "advanced_edit": entry.advanced_edit,
                "retention_days": entry.retention_days,
                "monthly_credit_cents": entry.monthly_credit_cents,
            }
            for slug, entry in effective.items()
        },
    }


class _ModeIn(BaseModel):
    """Body of ``POST /admin/settings/mode``."""

    mode: Literal["preflight", "live"]


@router.post("/mode")
async def settings_set_mode(
    payload: _ModeIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, str]:
    """Flip the gate. Ultra-admin only.

    MT-621: refuse the write with 409 when ``HIREEX_ADMIN__MODE`` is
    pinned in the environment. Letting the UPSERT succeed silently
    while ``get_mode`` keeps reading the env pin made the UI lie —
    the audit said "switched to live", the toast said "switched to
    live", but every subsequent signup still hit the preflight
    branch.
    """
    pinned_env = _resolve_env_pin()
    if pinned_env is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={
                "error": "env_pin_active",
                "pinned_value": pinned_env,
                "message": (
                    "HIREEX_ADMIN__MODE is pinned in the deployment "
                    "environment; the UI cannot override it. Unset the "
                    "env var (or change it) and redeploy."
                ),
            },
        )
    await set_mode(session, payload.mode, actor_user_id=str(actor.id))
    # MT-625: gate flip changes who can sign up — paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="flip_mode",
        target=payload.mode,
        payload={"new_mode": payload.mode},
        required=True,
    )
    await session.commit()
    return {"status": "ok", "mode": payload.mode}


@router.post("/self-magic-link")
async def settings_self_magic_link(
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
) -> dict[str, str]:
    """Audit-only — operator clicks "send myself a link" then visits /login.

    The actual GoTrue call happens via the public auth route so the
    admin path doesn't need its own GoTrue credential.
    """
    # MT-917 sweep: the audit row IS the mutation here (no GoTrue call);
    # required=True so a failed INSERT rolls back and returns 5xx.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="self_magic_link",
        target=actor.email,
        payload={},
        required=True,
    )
    await session.commit()
    return {"status": "ok", "email": actor.email}
