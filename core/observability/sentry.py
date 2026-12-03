"""Sentry/Glitchtip SDK init (MT-191).

A single ``init_sentry()`` call wired from ``api.main.create_app`` (the
RQ worker entry point that also called it is removed,
not-available-in-this-version). The SDK uses Sentry's wire format which
Glitchtip mirrors verbatim — operators can swap a SaaS Sentry DSN for a
self-hosted Glitchtip DSN without touching code.

Privacy contract (MT-194 carryover):

* ``send_default_pii=False``  — IP, cookies, headers stripped.
* ``before_send`` strips any ``email`` / ``phone`` / ``token`` /
  ``password`` field surfaced via ``extra`` or breadcrumbs.
* The ``Authorization`` and ``Cookie`` request headers are always
  redacted regardless of ``send_default_pii``.

The init is a no-op when the DSN is empty so local dev / CI builds do
not need Sentry credentials. Returns ``True`` when the SDK actually
initialized so callers can log.
"""

from __future__ import annotations

import logging
import os
from typing import Any

log = logging.getLogger(__name__)


_PII_KEYS = frozenset(
    {
        "email",
        "phone",
        "token",
        "password",
        "secret",
        "api_key",
        "authorization",
        "cookie",
    },
)


def _strip_pii_from_event(
    event: dict[str, Any],
    _hint: dict[str, Any],
) -> dict[str, Any]:
    """Drop sensitive fields before the event hits the wire.

    Walks the standard Sentry payload shape:
    ``request.headers`` / ``request.cookies`` / ``extra`` / ``breadcrumbs``.

    Returns the mutated event (same object).
    """
    req = event.get("request") or {}
    headers = req.get("headers") or {}
    if isinstance(headers, dict):
        for key in list(headers.keys()):
            if key.lower() in _PII_KEYS:
                headers[key] = "[redacted]"
    if "cookies" in req:
        req["cookies"] = "[redacted]"

    extra = event.get("extra")
    if isinstance(extra, dict):
        for key in list(extra.keys()):
            if key.lower() in _PII_KEYS:
                extra[key] = "[redacted]"

    breadcrumbs = (event.get("breadcrumbs") or {}).get("values") or []
    for bc in breadcrumbs:
        data = bc.get("data") or {}
        if isinstance(data, dict):
            for key in list(data.keys()):
                if key.lower() in _PII_KEYS:
                    data[key] = "[redacted]"
    return event


def init_sentry(
    *,
    dsn: str | None = None,
    environment: str | None = None,
    release: str | None = None,
    traces_sample_rate: float = 0.05,
    workload: str = "api",
) -> bool:
    """Initialize the Sentry/Glitchtip SDK if a DSN is configured.

    Args:
        dsn: DSN URL. When falsy (the default), reads from
            ``HIREEX_OBSERVABILITY__SENTRY_DSN`` and falls back to the
            generic ``SENTRY_DSN`` env var.
        environment: ``"prod"`` / ``"staging"`` / ``"dev"``. Falls back
            to ``HIREEX_WEB__ENV`` then ``"unknown"``.
        release: Release identifier (typically the docker image tag).
            Falls back to ``IMAGE_TAG``.
        traces_sample_rate: Performance sampling rate; default 5%.
        workload: ``"api"`` / ``"worker"`` / ``"cli"`` — added as a tag
            so the same project can fan out to multiple processes.

    Returns:
        ``True`` when the SDK initialized; ``False`` when no DSN was
        configured (a normal local-dev case, not an error).
    """
    resolved_dsn = (
        dsn
        or os.getenv("HIREEX_OBSERVABILITY__SENTRY_DSN")
        or os.getenv("SENTRY_DSN")
        or ""
    ).strip()
    if not resolved_dsn:
        return False

    try:
        import sentry_sdk
        from sentry_sdk.integrations.asyncio import AsyncioIntegration
        from sentry_sdk.integrations.fastapi import FastApiIntegration
        from sentry_sdk.integrations.starlette import StarletteIntegration
    except Exception as exc:
        log.warning("sentry.skipped reason=import_failed err=%s", exc)
        return False

    resolved_env = (
        environment or os.getenv("HIREEX_WEB__ENV") or os.getenv("ENV") or "unknown"
    )
    resolved_release = (
        release or os.getenv("IMAGE_TAG") or os.getenv("GIT_SHA") or "unknown"
    )

    sentry_sdk.init(
        dsn=resolved_dsn,
        integrations=[
            FastApiIntegration(),
            StarletteIntegration(),
            AsyncioIntegration(),
        ],
        environment=resolved_env,
        release=resolved_release,
        send_default_pii=False,
        traces_sample_rate=max(0.0, min(1.0, traces_sample_rate)),
        profiles_sample_rate=0.0,
        before_send=_strip_pii_from_event,
    )
    sentry_sdk.set_tag("workload", workload)
    log.info(
        "sentry.initialized env=%s release=%s workload=%s",
        resolved_env,
        resolved_release,
        workload,
    )
    return True


__all__ = ("init_sentry",)
