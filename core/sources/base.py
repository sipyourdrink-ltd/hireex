"""Base interface for job source adapters.

Every provider registers a concrete subclass via ``@register_source`` in
``core/sources/registry.py``. The ingest flow iterates
``get_enabled_adapters()`` instead of hard-coding per-source branches,
so adding a new provider is a matter of dropping in one file.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from core.db.models import JobListing

#: HTTP statuses that mean "the provider refused this client". The source
#: is marked unavailable for the rest of the run; nothing is retried with
#: another address, User-Agent or key.
REFUSAL_STATUSES: frozenset[int] = frozenset({403, 429})


class SourceUnavailable(Exception):  # noqa: N818 — mirrors TavilyUnavailable
    """A provider refused the request (403 / 429) for this run."""

    def __init__(self, source: str, status: int) -> None:
        super().__init__(f"{source} refused the request (HTTP {status})")
        self.source = source
        self.status = status


def raise_if_refused(response: Any, source: str) -> None:
    """Raise :class:`SourceUnavailable` when ``response`` is a refusal."""
    status = int(getattr(response, "status_code", 0) or 0)
    if status in REFUSAL_STATUSES:
        raise SourceUnavailable(source, status)


class SourceAdapter(ABC):
    """Abstract interface for job data sources."""

    #: When True, ``initialize()`` is allowed to block on a login / session
    #: handshake. All login-free providers keep the default.
    requires_auth: ClassVar[bool] = False

    #: Keys the adapter expects to find in ``user_settings.json`` when
    #: ``requires_auth`` is True. Empty tuple = none required.
    credentials_keys: ClassVar[tuple[str, ...]] = ()

    #: Human-readable label shown in the settings UI. Falls back to
    #: ``source_name.replace('_',' ').title()`` when omitted.
    display_label: ClassVar[str] = ""

    @property
    @abstractmethod
    def source_name(self) -> str:
        """Return the name of the source."""
        pass

    @abstractmethod
    async def initialize(self) -> None:
        """Initialize the source adapter (authenticate, etc.)."""
        pass

    @abstractmethod
    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """Search for jobs; return a list of raw row dictionaries."""
        pass

    @abstractmethod
    async def get_job_details(self, job_id: str) -> dict:
        """Return a detailed job dict; providers that return full JDs in
        ``search_jobs`` may return ``{}`` here."""
        pass

    @abstractmethod
    def parse_job_listing(self, raw_data: dict) -> JobListing:
        """Convert raw job data to a JobListing model."""
        pass

    async def teardown(self) -> None:
        """Optional — close sessions, flush checkpoints. Default no-op."""
        return
