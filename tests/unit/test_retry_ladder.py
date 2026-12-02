"""Unit tests for :class:`core.sources.linkedin.RetryLadder`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.sources.linkedin.retry_ladder import (
    SCHEDULE,
    MaxRetriesExceeded,
    RetryLadder,
)


@pytest.fixture
def no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record ``asyncio.sleep`` delays without blocking."""
    recorded: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded.append(delay)

    import core.sources.linkedin.retry_ladder as rl

    monkeypatch.setattr(rl.asyncio, "sleep", fake_sleep)
    return recorded


@pytest.fixture
def state_file(tmp_path: Path) -> Path:
    return tmp_path / "retry_state.json"


def test_schedule_matches_spec() -> None:
    assert SCHEDULE == (180, 720, 2700)


def test_fresh_ladder_starts_at_zero(state_file: Path) -> None:
    ladder = RetryLadder(state_file)
    assert ladder.step == 0
    assert not state_file.exists()


async def test_walks_schedule_in_order(
    state_file: Path,
    no_real_sleep: list[float],
) -> None:
    ladder = RetryLadder(state_file)
    waited = [await ladder.wait_for_next("http_429") for _ in range(3)]
    assert waited == list(SCHEDULE)
    assert no_real_sleep == list(SCHEDULE)
    assert ladder.step == 3


async def test_exhausts_with_error(
    state_file: Path,
    no_real_sleep: list[float],
) -> None:
    ladder = RetryLadder(state_file)
    for _ in SCHEDULE:
        await ladder.wait_for_next("x")
    with pytest.raises(MaxRetriesExceeded):
        await ladder.wait_for_next("x")


async def test_persists_step_across_restarts(
    state_file: Path,
    no_real_sleep: list[float],
) -> None:
    first = RetryLadder(state_file)
    await first.wait_for_next("http_429")
    assert first.step == 1

    # Simulate process restart: a new instance must read back the step.
    second = RetryLadder(state_file)
    assert second.step == 1
    await second.wait_for_next("http_429")
    assert no_real_sleep == [SCHEDULE[0], SCHEDULE[1]]


async def test_ok_resets_and_rewrites_state(
    state_file: Path,
    no_real_sleep: list[float],
) -> None:
    ladder = RetryLadder(state_file)
    await ladder.wait_for_next("x")
    ladder.ok()
    assert ladder.step == 0
    assert json.loads(state_file.read_text()) == {"step": 0}


def test_ok_on_zero_is_noop(state_file: Path) -> None:
    ladder = RetryLadder(state_file)
    ladder.ok()
    # No file written because we never advanced.
    assert not state_file.exists()


def test_corrupt_state_file_restarts_at_zero(state_file: Path) -> None:
    state_file.write_text("{not valid json")
    ladder = RetryLadder(state_file)
    assert ladder.step == 0


def test_out_of_range_step_is_clamped(state_file: Path) -> None:
    state_file.write_text(json.dumps({"step": 99}))
    ladder = RetryLadder(state_file)
    assert ladder.step == len(SCHEDULE)


def test_creates_missing_parent_dir(tmp_path: Path) -> None:
    nested = tmp_path / "does" / "not" / "exist" / "retry.json"
    ladder = RetryLadder(nested)
    ladder._step = 2  # type: ignore[attr-defined]
    ladder._persist()  # type: ignore[attr-defined]
    assert nested.exists()
    assert json.loads(nested.read_text()) == {"step": 2}
