"""Liveness probe for the API.

Both ``/health`` and ``/healthz`` are exposed so callers can pick
whichever convention they prefer. The k8s-style ``/healthz`` is the
canonical name used by ``deploy.yml`` smoke, ``compose.yaml`` healthcheck,
``preflight_deploy.py``, the Caddyfile fragment, and the runbooks.
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health")
@router.get("/healthz")
async def health() -> dict[str, str]:
    """Return a static liveness payload."""
    return {"status": "ok"}
