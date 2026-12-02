"""LinkedIn ``SourceAdapter`` facade.

Delegates to the existing LinkedIn client code. This file is the only
LinkedIn-specific change in T-401; everything else in
``core/sources/linkedin/`` stays as-is.
"""

from __future__ import annotations

import logging
import os
from typing import Any, ClassVar
from uuid import UUID

from core.db.models import JobListing
from core.settings_store import load_user_settings
from core.sources.base import SourceAdapter
from core.sources.linkedin import LinkedInAdapter as _Voyager
from core.sources.registry import register_source

logger = logging.getLogger(__name__)


def _mask_username(value: str) -> str:
    """Return a privacy-safe label for ``logger.info``."""
    if not value:
        return ""
    local = value.split("@", 1)[0]
    return f"{local[:2]}***" if len(local) >= 2 else f"{local}***"


@register_source
class LinkedInAdapter(SourceAdapter):
    """Registry-facing LinkedIn adapter. Pure delegate — no new logic.

    MT-637: the inner adapter (``core.sources.linkedin.api:LinkedInAdapter``)
    is the **guest-endpoint** client by default — no cookies, no login,
    no Playwright (it pulls from
    ``/jobs-guest/jobs/api/seeMoreJobPostings/search``). Credentials are
    therefore optional, not required; the legacy ``requires_auth=True``
    plus the empty-creds-raise in ``initialize()`` were artefacts of a
    prior Voyager-only era and were silently breaking ingest for every
    tenant who hadn't pasted LinkedIn creds into ``/settings``.
    """

    source_name: ClassVar[str] = "linkedin"
    # Guest endpoint needs no auth; creds are optional. ``credentials_keys``
    # stays declared so ``/settings`` still surfaces the input fields for
    # tenants who *want* the authenticated Voyager path (kept off by
    # default until that path is re-flagged).
    requires_auth: ClassVar[bool] = False
    credentials_keys: ClassVar[tuple[str, ...]] = (
        "linkedin_username",
        "linkedin_password",
    )
    display_label: ClassVar[str] = "LinkedIn"

    def __init__(self, *, user_id: UUID | str | None = None) -> None:
        # MT-115: per-tenant credential resolution. ``None`` keeps the
        # legacy single-user CLI working via env-var fallback.
        self._inner: _Voyager | None = None
        self._user_id = user_id

    def _resolve_credentials(self) -> dict[str, str]:
        """Resolve LinkedIn creds: per-user row → env-var → empty.

        MT-115: dropped ``@staticmethod`` so the instance can pin its
        ``user_id`` and ``load_user_settings`` returns this tenant's
        row. Operator's master env vars stay as a fallback only.
        """
        user = (
            load_user_settings(self._user_id) if self._user_id else load_user_settings()
        )
        username = user.get("linkedin_username") or os.environ.get(
            "HIREEX_INGESTION__LINKEDIN_USERNAME", ""
        )
        password = user.get("linkedin_password") or os.environ.get(
            "HIREEX_INGESTION__LINKEDIN_PASSWORD", ""
        )
        return {"username": username, "password": password}

    async def initialize(self) -> None:
        """Initialise the inner LinkedIn client.

        MT-637: when credentials are absent the inner adapter still works
        — it falls back to the guest-endpoint code path which needs no
        auth. The empty-creds branch used to ``raise`` and the ingest
        flow caught it as ``reason=no_creds`` source-skip; that suppressed
        every LinkedIn pull on every tenant that hadn't pasted a login.
        Now the empty-creds branch logs once at INFO and continues; the
        inner adapter handles the guest fallback.
        """
        creds = self._resolve_credentials()
        if not creds["username"] or not creds["password"]:
            logger.info(
                "LinkedIn adapter starting in guest mode (no creds) for user_id=%s",
                self._user_id or "<env-fallback>",
            )
        else:
            logger.info(
                "LinkedIn adapter starting in authenticated mode "
                "for user_id=%s (login=%s)",
                self._user_id or "<env-fallback>",
                _mask_username(creds["username"]),
            )
        self._inner = _Voyager(creds)
        await self._inner.initialize()

    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 50,
        **kwargs: Any,
    ) -> list[dict]:
        """Delegate to the inner Voyager/guest client.

        ``**kwargs`` forwards ingest-flow extras (``offset``, ``time_filter``,
        ``listed_at_hours``, ``experience_levels``, ``workplace_types``,
        ``easy_apply``, ``under_10_applicants``, ``geo_id``) unchanged.
        """
        assert self._inner is not None, "initialize() first"
        return await self._inner.search_jobs(
            query=query,
            location=location,
            limit=limit,
            **kwargs,
        )

    async def get_job_details(self, job_id: str) -> dict:
        assert self._inner is not None, "initialize() first"
        return await self._inner.get_job_details(job_id)

    def parse_job_listing(self, raw_data: dict) -> JobListing:
        """Parse without needing initialize() — the inner method is pure."""
        inner = self._inner if self._inner is not None else _Voyager({})
        return inner.parse_job_listing(raw_data)

    async def teardown(self) -> None:
        if self._inner is not None and hasattr(self._inner, "aclose"):
            try:
                await self._inner.aclose()
            except Exception:
                logger.debug("LinkedIn adapter aclose failed", exc_info=True)
