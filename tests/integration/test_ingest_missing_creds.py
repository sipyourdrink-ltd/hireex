"""MT-540 regression: ingest must NOT crash when an enabled source fails
to initialise (missing credentials, transient error). The flow should log
a structured ``ingest.source_skipped`` line and return a stat dict with
``source_init_failed=1`` instead of re-raising from ``initialize()``.
"""

from __future__ import annotations

import logging
from typing import Any, ClassVar
from unittest.mock import patch

import pytest

from core.db.models import JobListing
from core.sources import registry as source_registry
from core.sources.base import SourceAdapter
from flows.ingest import ingest_jobs


class _NoCredsAdapter(SourceAdapter):
    """Adapter whose ``initialize`` fails the way a credential-gated source would."""

    source_name: ClassVar[str] = "test_needs_creds"
    requires_auth: ClassVar[bool] = True

    async def initialize(self) -> None:
        raise RuntimeError("test_needs_creds enabled but credentials are empty")

    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        raise AssertionError("search_jobs must not run after a failed init")

    async def get_job_details(self, job_id: str) -> dict:
        return {}

    def parse_job_listing(self, raw_data: dict) -> JobListing:
        return JobListing(**raw_data)


@pytest.mark.asyncio
async def test_source_missing_creds_does_not_crash_wave(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An enabled source whose ``initialize`` raises yields a skipped-source
    stat dict instead of an exception that aborts the entire wave.
    """
    fake_settings: dict[str, Any] = {
        "source_enabled": {_NoCredsAdapter.source_name: True},
    }
    monkeypatch.setattr(
        "core.sources.registry.load_user_settings",
        lambda *_a, **_kw: fake_settings,
    )
    monkeypatch.setitem(
        source_registry._REGISTRY,
        _NoCredsAdapter.source_name,
        _NoCredsAdapter,
    )

    # Stub checkpoint + per-user settings/queries so the flow reaches
    # the adapter init path under test.
    with (
        patch("flows.ingest.IngestCheckpoint") as ckpt_cls,
        patch("flows.ingest.get_settings_for_user") as get_settings,
    ):
        ckpt_cls.return_value.load.return_value.is_done.return_value = False
        get_settings.return_value = type(
            "S",
            (),
            {"prefilter": type("P", (), {"enabled": False, "threshold": 0.45})()},
        )()

        caplog.set_level(logging.WARNING, logger="flows.ingest")
        result = await ingest_jobs(
            query="python",
            location="Remote",
            source=_NoCredsAdapter.source_name,
            limit=5,
            user_id="00000000-0000-0000-0000-000000000001",
        )

    assert result.get("source_init_failed") == 1
    assert result.get("saved", 0) == 0
    assert any(
        "ingest.source_skipped" in rec.getMessage() and "no_creds" in rec.getMessage()
        for rec in caplog.records
    )


@pytest.mark.asyncio
async def test_ingest_jobs_requires_explicit_source() -> None:
    """There is no default provider: omitting ``source`` is a caller error."""
    with pytest.raises(ValueError, match="explicit source"):
        await ingest_jobs(query="python", location="Remote")
