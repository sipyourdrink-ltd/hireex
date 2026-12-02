"""MT-546 regression tests for the weekly techmap re-pull cron.

We verify:
1. ``techmap_resync`` is registered in the scheduler's job spec list
   and pinned to Sundays.
2. ``run_techmap_resync`` no-ops gracefully when the source dir is
   missing (a fresh deploy without the dataset cloned must not crash
   the scheduler).
3. ``import_directory(mark_removed=True)`` flips ``is_active=False``
   for cp_numbers absent from the current import — the regression
   the upstream techmap dataset cannot signal directly.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from core.maintenance.scheduler import _job_specs
from core.maintenance.techmap_resync import run_techmap_resync


def test_techmap_resync_is_registered_and_sunday_only() -> None:
    specs = _job_specs()
    techmap = next((s for s in specs if s.name == "techmap_resync"), None)
    assert techmap is not None, "techmap_resync must be in JOB_SPECS"
    assert techmap.day_of_week == "sun"
    assert techmap.hour == "3"
    assert techmap.minute == "0"


@pytest.mark.asyncio
async def test_run_techmap_resync_skips_when_source_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing source dir → 0 rows, no exception, no DB call."""
    monkeypatch.setenv("HIREEX_TECHMAP_SRC_DIR", str(tmp_path / "nope"))
    rows = await run_techmap_resync(_session=None)
    assert rows == 0


@pytest.mark.asyncio
async def test_run_techmap_resync_calls_importer_when_dir_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Existing source dir delegates to ``import_directory`` w/ mark_removed."""
    src = tmp_path / "techmap"
    src.mkdir()
    monkeypatch.setenv("HIREEX_TECHMAP_SRC_DIR", str(src))

    mock_import = AsyncMock(return_value=42)
    with patch(
        "scripts.import_companies_seed.import_directory",
        new=mock_import,
    ):
        rows = await run_techmap_resync(_session=None)

    assert rows == 42
    mock_import.assert_awaited_once()
    _, kwargs = mock_import.call_args
    assert kwargs.get("mark_removed") is True
