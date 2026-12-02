"""MT-540 regression: ingest must NOT crash when an enabled source has
no credentials. The flow should log a structured ``ingest.source_skipped``
line and return a stat dict with ``source_init_failed=1`` instead of
re-raising the ``RuntimeError`` from ``LinkedInAdapter.initialize``.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import patch

import pytest

from core.sources import registry as source_registry
from flows.ingest import ingest_jobs


@pytest.mark.asyncio
async def test_linkedin_missing_creds_does_not_crash_wave(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A fresh tenant with LinkedIn enabled but no creds gets a
    skipped-source stat dict instead of a RuntimeError that aborts
    the entire wave.
    """
    # Strip env-var fallback so initialize() raises.
    for key in (
        "HIREEX_INGESTION__LINKEDIN_USERNAME",
        "HIREEX_INGESTION__LINKEDIN_PASSWORD",
    ):
        monkeypatch.delenv(key, raising=False)

    # Tenant has linkedin in source_enabled (mimics legacy default-on),
    # but no creds row.
    fake_settings: dict[str, Any] = {
        "source_enabled": {"linkedin": True},
        "linkedin_username": "",
        "linkedin_password": "",
    }
    monkeypatch.setattr(
        "core.sources.registry.load_user_settings",
        lambda *_a, **_kw: fake_settings,
    )
    monkeypatch.setattr(
        "core.sources.linkedin.adapter.load_user_settings",
        lambda *_a, **_kw: fake_settings,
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
        # MT-650: Prefect was ripped, so ``ingest_jobs`` is now a plain
        # async function — call it directly.
        result = await ingest_jobs(
            query="python",
            location="Remote",
            source="linkedin",
            limit=5,
            user_id="00000000-0000-0000-0000-000000000001",
        )

    assert result.get("source_init_failed") == 1
    assert result.get("saved", 0) == 0
    assert any(
        "ingest.source_skipped" in rec.getMessage() and "no_creds" in rec.getMessage()
        for rec in caplog.records
    )


def test_default_on_set_drops_linkedin_without_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LinkedIn must be default-OFF unless the operator opts in via
    ``HIREEX_LINKEDIN_GRANDFATHERED``. Reload the registry module so
    the env-flag rebinding takes effect on the frozenset.
    """
    import importlib

    monkeypatch.delenv("HIREEX_LINKEDIN_GRANDFATHERED", raising=False)
    importlib.reload(source_registry)
    assert "linkedin" not in source_registry._DEFAULT_ON

    monkeypatch.setenv("HIREEX_LINKEDIN_GRANDFATHERED", "true")
    importlib.reload(source_registry)
    assert "linkedin" in source_registry._DEFAULT_ON

    # Restore default for the rest of the suite.
    monkeypatch.delenv("HIREEX_LINKEDIN_GRANDFATHERED", raising=False)
    importlib.reload(source_registry)
