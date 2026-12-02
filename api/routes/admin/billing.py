"""Admin billing routes — payment-processor management UI (MT-947 Phase 3).

Endpoints
---------
``/admin/billing/processors``
    GET, POST, PATCH, DELETE — CRUD on ``payment_processors``. Atomic
    activation flip lives at ``POST /processors/{slug}/activate`` which
    runs ``UPDATE … SET is_active = (slug = $1)`` so only one row stays
    active.

``/admin/billing/products``
    GET, POST, PATCH, DELETE — CRUD on ``payment_processor_products`` —
    the ``(processor, hireex_slug, external_id)`` mapping table.

``/admin/billing/health``
    GET — calls every enabled adapter's ``health_check()`` in parallel
    via :func:`asyncio.gather` and returns a ``{slug: ProcessorHealth}``
    map. Cached 60 s in-process so dashboard polls do not hammer the
    provider APIs.

``/admin/billing/processors/{slug}/test-webhook``
    POST — fires a fake-but-signed webhook against the prod URL to
    verify end-to-end. Falls back to a friendly 503 when the registry /
    adapter is not yet wired (Phase 1 ships the abstraction; Phase 3 only
    consumes it).

All mutating routes gate on :func:`require_ultra_admin` and write an
``admin_audit`` row via :func:`write_audit(required=True)` so the
audit-and-mutation pair is atomic — a failed audit rolls back the
mutation. The admin-shell mount at :mod:`api.main` already gates the
GET surfaces on :func:`require_admin`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from core.admin import write_audit
from core.db.models import User

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Phase 1 abstraction — defensive import so Phase 3 can ship in parallel
# ---------------------------------------------------------------------------
#
# The processor abstraction (``core.billing.processors``) is owned by
# Phase 1. Phase 3 only consumes its registry / health-check surface. We
# defer the import behind a helper that returns ``None`` when the module
# is not yet on disk — health endpoint then degrades gracefully instead
# of 500-ing the entire admin tab. Tests inject a fake registry via the
# module-level hook below.

_REGISTRY_LOOKUP: Any = None  # populated by tests via override_registry()


def override_registry(lookup: Any) -> None:  # pragma: no cover — test seam
    """Test-only seam: substitute the live registry for a fake."""
    global _REGISTRY_LOOKUP
    _REGISTRY_LOOKUP = lookup


def _resolve_registry() -> Any | None:
    """Return the live processor registry or ``None`` when Phase 1 has
    not landed yet. Tests override via :func:`override_registry`."""
    if _REGISTRY_LOOKUP is not None:
        return _REGISTRY_LOOKUP
    try:
        from core.billing.processors import (
            registry as live_registry,  # type: ignore[import-not-found]
        )

        return live_registry
    except ImportError:
        return None


# ---------------------------------------------------------------------------
# In-process health cache
# ---------------------------------------------------------------------------

_HEALTH_TTL_SECONDS: float = 60.0
_health_cache: dict[str, Any] = {"expires_at": 0.0, "payload": None}


def _reset_health_cache() -> None:
    """Test-only — invalidate the in-process health cache."""
    _health_cache["expires_at"] = 0.0
    _health_cache["payload"] = None


# ---------------------------------------------------------------------------
# Common router
# ---------------------------------------------------------------------------

router = APIRouter(prefix="/billing", tags=["admin", "billing"])


# Repeat strings — extracted to satisfy Sonar python:S1192.
_PROCESSOR_NOT_FOUND = "Payment processor not found."
_PRODUCT_NOT_FOUND = "Payment processor product not found."
_PROCESSOR_COLS = (
    "id, slug, display_name, is_active, enabled, "
    "config_jsonb, created_at, updated_at"
)
_PRODUCT_COLS = (
    "p.id, p.processor_id, pp.slug AS processor_slug, "
    "p.hireex_slug, p.hireex_kind, p.external_id, p.created_at"
)


# ---------------------------------------------------------------------------
# Pydantic shapes
# ---------------------------------------------------------------------------


class _ProcessorIn(BaseModel):
    """Body for ``POST /admin/billing/processors``."""

    slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    display_name: str = Field(min_length=1, max_length=128)
    enabled: bool = True
    config_jsonb: dict[str, Any] = Field(default_factory=dict)


class _ProcessorPatch(BaseModel):
    """Body for ``PATCH /admin/billing/processors/{slug}`` — partial."""

    display_name: str | None = Field(default=None, min_length=1, max_length=128)
    enabled: bool | None = None
    config_jsonb: dict[str, Any] | None = None


class _ProductIn(BaseModel):
    """Body for ``POST /admin/billing/products``."""

    processor_slug: str = Field(min_length=1, max_length=64)
    hireex_slug: str = Field(min_length=1, max_length=128)
    hireex_kind: str = Field(pattern=r"^(plan|topup|addon)$")
    external_id: str = Field(min_length=1, max_length=256)


class _ProductPatch(BaseModel):
    """Body for ``PATCH /admin/billing/products/{id}`` — partial."""

    hireex_slug: str | None = Field(default=None, min_length=1, max_length=128)
    hireex_kind: str | None = Field(default=None, pattern=r"^(plan|topup|addon)$")
    external_id: str | None = Field(default=None, min_length=1, max_length=256)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _row_to_processor(row: Any) -> dict[str, Any]:
    """Normalise an asyncpg/SA mapping row to the JSON wire shape."""
    payload = dict(row)
    for ts_col in ("created_at", "updated_at"):
        ts = payload.get(ts_col)
        if ts is not None and hasattr(ts, "isoformat"):
            payload[ts_col] = ts.isoformat()
    cfg = payload.get("config_jsonb")
    if isinstance(cfg, str):
        # asyncpg returns JSONB as raw json text under some drivers.
        try:
            payload["config_jsonb"] = json.loads(cfg)
        except (TypeError, ValueError):
            payload["config_jsonb"] = {}
    if "id" in payload and payload["id"] is not None:
        payload["id"] = str(payload["id"])
    return payload


def _row_to_product(row: Any) -> dict[str, Any]:
    """Normalise a product row to the JSON wire shape."""
    payload = dict(row)
    if payload.get("created_at") is not None and hasattr(
        payload["created_at"], "isoformat",
    ):
        payload["created_at"] = payload["created_at"].isoformat()
    for uuid_col in ("id", "processor_id"):
        if payload.get(uuid_col) is not None:
            payload[uuid_col] = str(payload[uuid_col])
    return payload


async def _fetch_processor_by_slug(
    session: AsyncSession,
    slug: str,
) -> dict[str, Any] | None:
    """Return the processor row for ``slug`` or ``None``."""
    result = await session.execute(
        text(
            f"SELECT {_PROCESSOR_COLS} FROM payment_processors WHERE slug = :slug"
        ).bindparams(slug=slug),
    )
    row = result.mappings().one_or_none()
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# Processors CRUD
# ---------------------------------------------------------------------------


@router.get("/processors")
async def list_processors(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """List every ``payment_processors`` row (active flag, config, ts)."""
    result = await session.execute(
        text(
            f"SELECT {_PROCESSOR_COLS} FROM payment_processors ORDER BY slug"
        ),
    )
    rows = [_row_to_processor(r) for r in result.mappings().all()]
    return {"processors": rows}


@router.post("/processors", status_code=status.HTTP_201_CREATED)
async def create_processor(
    payload: _ProcessorIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Insert a new processor row. New rows land with ``is_active=false``;
    activation flips through the dedicated atomic endpoint."""
    existing = await _fetch_processor_by_slug(session, payload.slug)
    if existing:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Processor '{payload.slug}' already exists.",
        )
    cfg_json = json.dumps(payload.config_jsonb)
    await session.execute(
        text(
            "INSERT INTO payment_processors "
            "  (slug, display_name, enabled, is_active, config_jsonb) "
            "VALUES "
            "  (:slug, :display_name, :enabled, false, "
            "   CAST(:config_jsonb AS JSONB))"
        ).bindparams(
            slug=payload.slug,
            display_name=payload.display_name,
            enabled=payload.enabled,
            config_jsonb=cfg_json,
        ),
    )
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="billing_processor_create",
        target=payload.slug,
        payload={
            "display_name": payload.display_name,
            "enabled": payload.enabled,
        },
        required=True,
    )
    await session.commit()
    _reset_health_cache()
    row = await _fetch_processor_by_slug(session, payload.slug)
    return {"status": "ok", "processor": _row_to_processor(row) if row else None}


@router.patch("/processors/{slug}")
async def patch_processor(
    slug: str,
    payload: _ProcessorPatch,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Partially update a processor (display_name / enabled / config_jsonb).

    The active flag is intentionally NOT mutable here — use
    ``POST /processors/{slug}/activate`` for the atomic flip."""
    existing = await _fetch_processor_by_slug(session, slug)
    if existing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _PROCESSOR_NOT_FOUND)
    fields: dict[str, Any] = {}
    if payload.display_name is not None:
        fields["display_name"] = payload.display_name
    if payload.enabled is not None:
        fields["enabled"] = payload.enabled
    set_config = payload.config_jsonb is not None
    if not fields and not set_config:
        return {"status": "noop", "slug": slug}
    set_clauses: list[str] = [f"{k} = :{k}" for k in fields]
    params: dict[str, Any] = {"slug": slug, **fields}
    if set_config:
        set_clauses.append("config_jsonb = CAST(:config_jsonb AS JSONB)")
        params["config_jsonb"] = json.dumps(payload.config_jsonb or {})
    set_clauses.append("updated_at = now()")
    sql = (
        f"UPDATE payment_processors SET {', '.join(set_clauses)} "
        "WHERE slug = :slug"
    )
    await session.execute(text(sql).bindparams(**params))
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="billing_processor_patch",
        target=slug,
        payload=dict(fields.items()),
        required=True,
    )
    await session.commit()
    _reset_health_cache()
    return {"status": "ok", "slug": slug}


@router.delete("/processors/{slug}")
async def delete_processor(
    slug: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Hard-delete a processor row. Refuses to delete the active row —
    the operator must flip activation first to keep the one-active
    invariant well-defined."""
    existing = await _fetch_processor_by_slug(session, slug)
    if existing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _PROCESSOR_NOT_FOUND)
    if existing.get("is_active"):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Cannot delete the active processor; activate another first.",
        )
    await session.execute(
        text(
            "DELETE FROM payment_processors WHERE slug = :slug"
        ).bindparams(slug=slug),
    )
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="billing_processor_delete",
        target=slug,
        payload={},
        required=True,
    )
    await session.commit()
    _reset_health_cache()
    return {"status": "ok", "slug": slug}


@router.post("/processors/{slug}/activate")
async def activate_processor(
    slug: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Atomically flip ``is_active`` so exactly one row holds the flag.

    Single SQL statement —
    ``UPDATE payment_processors SET is_active = (slug = :target)`` —
    so the partial-unique index can never observe two active rows
    mid-flight even on a slow DB cluster. Disabled rows refuse
    activation (operator must re-enable first).
    """
    existing = await _fetch_processor_by_slug(session, slug)
    if existing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _PROCESSOR_NOT_FOUND)
    if not existing.get("enabled", True):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Processor is disabled; re-enable it before activation.",
        )
    await session.execute(
        text(
            "UPDATE payment_processors "
            "SET is_active = (slug = :target), updated_at = now()"
        ).bindparams(target=slug),
    )
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="billing_processor_activate",
        target=slug,
        payload={"previous_active": _previous_active_slug(existing, slug)},
        required=True,
    )
    await session.commit()
    _reset_health_cache()
    return {"status": "ok", "slug": slug, "is_active": True}


def _previous_active_slug(existing: dict[str, Any], new_slug: str) -> str | None:
    """Return the slug whose flag is being cleared (or None on first activation).

    The processor row we inspect is the one we are flipping ON — so its
    pre-image already tells us whether it was active. The "previous"
    slug we audit is the OTHER row's slug, but the route does not have
    that handy without an extra query. We log a best-effort hint:
    ``self`` if this row was already active (no-op), or ``None`` when
    we cannot tell. The DB-side update remains authoritative.
    """
    if existing.get("is_active") and existing.get("slug") == new_slug:
        return new_slug
    return None


@router.post("/processors/{slug}/test-webhook")
async def test_webhook(
    slug: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Fire a fake-but-signed webhook against the prod URL to verify
    end-to-end signing + dispatch. Returns the adapter's response so the
    operator can debug a config issue without leaving the UI."""
    existing = await _fetch_processor_by_slug(session, slug)
    if existing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _PROCESSOR_NOT_FOUND)
    registry = _resolve_registry()
    outcome: dict[str, Any]
    if registry is None:
        outcome = {
            "ok": False,
            "reason": "registry_unavailable",
            "message": (
                "Phase 1 abstraction not yet on disk; no adapter to dispatch "
                "the test webhook through."
            ),
        }
    else:
        try:
            adapter = registry.get(slug)
            test_fn = getattr(adapter, "send_test_webhook", None)
            if test_fn is None:
                outcome = {
                    "ok": False,
                    "reason": "unsupported",
                    "message": "Adapter does not implement send_test_webhook.",
                }
            else:
                result = await test_fn()
                outcome = {"ok": True, "result": result}
        except Exception as err:  # pragma: no cover — registry errors
            logger.exception("billing.test_webhook.failed slug=%s", slug)
            outcome = {"ok": False, "reason": "adapter_error", "message": str(err)}
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="billing_processor_test_webhook",
        target=slug,
        payload=outcome,
        required=True,
    )
    await session.commit()
    return {"status": "ok", "slug": slug, "outcome": outcome}


# ---------------------------------------------------------------------------
# Products CRUD
# ---------------------------------------------------------------------------


@router.get("/products")
async def list_products(
    session: Annotated[AsyncSession, Depends(get_db)],
    processor_slug: str | None = None,
) -> dict[str, Any]:
    """List ``payment_processor_products`` joined to its processor slug."""
    sql = (
        f"SELECT {_PRODUCT_COLS} FROM payment_processor_products p "
        "JOIN payment_processors pp ON pp.id = p.processor_id"
    )
    params: dict[str, Any] = {}
    if processor_slug:
        sql += " WHERE pp.slug = :slug"
        params["slug"] = processor_slug
    sql += " ORDER BY pp.slug, p.hireex_slug"
    result = await session.execute(text(sql).bindparams(**params))
    rows = [_row_to_product(r) for r in result.mappings().all()]
    return {"products": rows}


@router.post("/products", status_code=status.HTTP_201_CREATED)
async def create_product(
    payload: _ProductIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Insert a ``(processor, hireex_slug, external_id)`` mapping row."""
    processor = await _fetch_processor_by_slug(session, payload.processor_slug)
    if processor is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Processor '{payload.processor_slug}' not found.",
        )
    await session.execute(
        text(
            "INSERT INTO payment_processor_products "
            "  (processor_id, hireex_slug, hireex_kind, external_id) "
            "VALUES "
            "  (CAST(:pid AS uuid), :hireex_slug, :hireex_kind, :external_id)"
        ).bindparams(
            pid=str(processor["id"]),
            hireex_slug=payload.hireex_slug,
            hireex_kind=payload.hireex_kind,
            external_id=payload.external_id,
        ),
    )
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="billing_product_create",
        target=f"{payload.processor_slug}:{payload.hireex_slug}",
        payload={
            "external_id": payload.external_id,
            "hireex_kind": payload.hireex_kind,
        },
        required=True,
    )
    await session.commit()
    _reset_health_cache()
    return {
        "status": "ok",
        "processor_slug": payload.processor_slug,
        "hireex_slug": payload.hireex_slug,
    }


@router.patch("/products/{product_id}")
async def patch_product(
    product_id: str,
    payload: _ProductPatch,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Partially update a product mapping row by id."""
    existing = await session.execute(
        text(
            "SELECT id, hireex_slug, external_id "
            "FROM payment_processor_products WHERE id = CAST(:pid AS uuid)"
        ).bindparams(pid=product_id),
    )
    row = existing.mappings().one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _PRODUCT_NOT_FOUND)
    fields: dict[str, Any] = {}
    if payload.hireex_slug is not None:
        fields["hireex_slug"] = payload.hireex_slug
    if payload.hireex_kind is not None:
        fields["hireex_kind"] = payload.hireex_kind
    if payload.external_id is not None:
        fields["external_id"] = payload.external_id
    if not fields:
        return {"status": "noop", "id": product_id}
    set_clauses = ", ".join(f"{k} = :{k}" for k in fields)
    sql = (
        f"UPDATE payment_processor_products SET {set_clauses} "
        "WHERE id = CAST(:pid AS uuid)"
    )
    await session.execute(text(sql).bindparams(pid=product_id, **fields))
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="billing_product_patch",
        target=product_id,
        payload=fields,
        required=True,
    )
    await session.commit()
    _reset_health_cache()
    return {"status": "ok", "id": product_id}


@router.delete("/products/{product_id}")
async def delete_product(
    product_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Hard-delete a product mapping row by id."""
    existing = await session.execute(
        text(
            "SELECT id FROM payment_processor_products "
            "WHERE id = CAST(:pid AS uuid)"
        ).bindparams(pid=product_id),
    )
    if existing.mappings().one_or_none() is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, _PRODUCT_NOT_FOUND)
    await session.execute(
        text(
            "DELETE FROM payment_processor_products "
            "WHERE id = CAST(:pid AS uuid)"
        ).bindparams(pid=product_id),
    )
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="billing_product_delete",
        target=product_id,
        payload={},
        required=True,
    )
    await session.commit()
    _reset_health_cache()
    return {"status": "ok", "id": product_id}


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


def _shape_health(value: Any) -> dict[str, Any]:
    """Coerce an adapter ``ProcessorHealth`` into the JSON wire shape.

    Accepts a dataclass, a Pydantic model, or a plain dict so the route
    works against the eventual Phase 1 type without an import-time
    coupling. Unexpected shapes degrade to ``{"ok": False, ...}`` so the
    UI grid renders something rather than 500-ing the whole page.
    """
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if hasattr(value, "__dict__"):
        return {k: v for k, v in value.__dict__.items() if not k.startswith("_")}
    return {"ok": False, "reason": "unknown_shape", "raw": repr(value)}


async def _gather_health(registry: Any, slugs: list[str]) -> dict[str, Any]:
    """Run every adapter's ``health_check`` concurrently and collect results."""

    async def _one(slug: str) -> tuple[str, dict[str, Any]]:
        try:
            adapter = registry.get(slug)
            health = await adapter.health_check()
            return slug, _shape_health(health)
        except Exception as err:
            logger.exception("billing.health.failed slug=%s", slug)
            return slug, {"ok": False, "reason": "adapter_error", "message": str(err)}

    results = await asyncio.gather(*(_one(s) for s in slugs))
    return dict(results)


@router.get("/health")
async def billing_health(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Per-adapter health snapshot for the dashboard grid (60 s cache)."""
    now = time.monotonic()
    if (
        _health_cache["payload"] is not None
        and _health_cache["expires_at"] > now
    ):
        return {"processors": _health_cache["payload"], "cached": True}

    enabled = await session.execute(
        text(
            "SELECT slug FROM payment_processors WHERE enabled = true ORDER BY slug"
        ),
    )
    slugs = [r["slug"] for r in enabled.mappings().all()]
    registry = _resolve_registry()
    if not slugs or registry is None:
        payload: dict[str, Any] = {
            slug: {
                "ok": False,
                "reason": "registry_unavailable",
                "message": "Phase 1 abstraction not yet wired.",
            }
            for slug in slugs
        }
    else:
        payload = await _gather_health(registry, slugs)

    _health_cache["payload"] = payload
    _health_cache["expires_at"] = now + _HEALTH_TTL_SECONDS
    return {"processors": payload, "cached": False}


__all__ = [
    "_reset_health_cache",
    "override_registry",
    "router",
]
