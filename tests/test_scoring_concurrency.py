"""Unit tests for bounded parallel bulk scoring in ``score_ids``.

No network and no database: the ``session_scope``/``score_posting`` boundary
is faked. Concurrency is proven with events/barriers, never with sleeps.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.services import scoring
from domain.llm import (
    LlmStoredSettings,
    ModelConfigurationError,
    ModelUnavailable,
    Usage,
)
from domain.profile import CandidateProfile
from domain.scoring import (
    MalformedScoreOutput,
    MissingScoreModel,
    ScoreResult,
    UnknownScoreJob,
)

USER_ID = uuid4()
NOW = datetime(2026, 12, 8, 12, tzinfo=UTC)


def _result(posting_id: UUID) -> ScoreResult:
    return ScoreResult(
        posting_id=posting_id,
        score=80.0,
        raw_score=80.0,
        model_fit=80.0,
        freshness=100.0,
        criteria=[],
        evidence=[],
        missing_requirements=[],
        reasoning="fits",
        tailoring="apply",
        model="fake-model",
        provider="own_key",
        profile_version=1,
        usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2, measured=True),
        cost_usd=Decimal("0.0001"),
        created_at=NOW,
        updated_at=NOW,
    )


class _FakeScope:
    def __init__(self, harness: _Harness) -> None:
        self._harness = harness

    @asynccontextmanager
    async def __call__(self, *, user_id: UUID) -> AsyncIterator[object]:
        self._harness.sessions.append(object())
        yield object()


class _Harness:
    """Records per-posting activity and blocks every item until released."""

    def __init__(
        self,
        outcomes: dict[UUID, Exception | None] | None = None,
        *,
        stall: set[UUID] | None = None,
    ) -> None:
        self.outcomes = outcomes or {}
        self.stall = stall or set()
        self.active = 0
        self.max_active = 0
        self.started: list[UUID] = []
        self.finished: list[UUID] = []
        self.sessions: list[object] = []
        self.sessions_per_posting: dict[UUID, int] = {}
        self.all_started = asyncio.Event()
        self.release = asyncio.Event()
        self.scope = _FakeScope(self)

    async def score_posting(self, session: object, **kwargs: Any) -> ScoreResult:
        posting_id: UUID = kwargs["posting_id"]
        self.sessions_per_posting[posting_id] = self.sessions_per_posting.get(posting_id, 0) + 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self.started.append(posting_id)
        if len(self.started) >= 2:
            self.all_started.set()
        try:
            if posting_id in self.stall:
                await self.release.wait()
            else:
                # Yield once so concurrent tasks overlap deterministically; a
                # sequential implementation still completes, just without fan-out.
                await asyncio.sleep(0)
            outcome = self.outcomes.get(posting_id)
            if outcome is not None:
                raise outcome
            self.finished.append(posting_id)
            return _result(posting_id)
        finally:
            self.active -= 1


def _install(monkeypatch: pytest.MonkeyPatch, harness: _Harness) -> None:
    monkeypatch.setattr(scoring, "session_scope", harness.scope)
    monkeypatch.setattr(scoring, "score_posting", harness.score_posting)


async def _run(
    ids: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
    harness: _Harness,
) -> scoring.BulkScoreResult:
    _install(monkeypatch, harness)
    return await scoring.score_ids(
        user_id=USER_ID,
        ids=ids,
        profile=CandidateProfile(summary="Backend engineer"),
        profile_version=1,
        settings=LlmStoredSettings(provider="own_key", model="fake-model"),
        client=SimpleNamespace(),  # type: ignore[arg-type]
    )


async def test_batch_of_20_fans_out_bounded_to_10(monkeypatch: pytest.MonkeyPatch) -> None:
    ids = [uuid4() for _ in range(scoring.MAX_SCORE_BATCH)]
    harness = _Harness()
    result = await _run(ids, monkeypatch, harness)
    assert 1 < harness.max_active <= 10
    assert len(result.results) == scoring.MAX_SCORE_BATCH
    assert result.errors == []
    # Every requested ID is preserved exactly once, regardless of completion order.
    assert [entry.posting_id for entry in result.results] == ids
    assert sorted(entry.posting_id for entry in result.results) == sorted(ids)
    assert harness.sessions_per_posting == {posting_id: 1 for posting_id in ids}
    assert len(harness.sessions) == scoring.MAX_SCORE_BATCH


async def test_mixed_failures_itemized_with_captured_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good, unknown, unavail, bad_shape, config = [uuid4() for _ in range(5)]
    outcomes: dict[UUID, Exception | None] = {
        unknown: UnknownScoreJob(unknown),
        unavail: ModelUnavailable("endpoint down"),
        bad_shape: MalformedScoreOutput("bad json"),
        config: ModelConfigurationError("no key"),
    }
    harness = _Harness(outcomes)
    result = await _run([good, unknown, unavail, bad_shape, config], monkeypatch, harness)
    assert [entry.posting_id for entry in result.results] == [good]
    assert {failure.posting_id: failure.status for failure in result.errors} == {
        unknown: 404,
        unavail: 503,
        bad_shape: 502,
        config: 422,
    }
    # Errors stay in input order, not completion order.
    assert [failure.posting_id for failure in result.errors] == [
        unknown,
        unavail,
        bad_shape,
        config,
    ]


async def test_missing_model_maps_to_422(monkeypatch: pytest.MonkeyPatch) -> None:
    pid = uuid4()
    harness = _Harness({pid: MissingScoreModel("no provider")})
    result = await _run([pid], monkeypatch, harness)
    assert result.results == []
    assert [(failure.posting_id, failure.status) for failure in result.errors] == [(pid, 422)]


async def test_cancellation_leaves_no_orphan_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ids = [uuid4() for _ in range(scoring.MAX_SCORE_BATCH)]
    harness = _Harness(stall=set(ids))
    _install(monkeypatch, harness)
    task = asyncio.create_task(
        scoring.score_ids(
            user_id=USER_ID,
            ids=ids,
            profile=CandidateProfile(summary="Backend engineer"),
            profile_version=1,
            settings=LlmStoredSettings(provider="own_key", model="fake-model"),
            client=SimpleNamespace(),  # type: ignore[arg-type]
        )
    )
    await asyncio.wait_for(harness.all_started.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    remaining = set(asyncio.all_tasks()) - {asyncio.current_task()}
    assert remaining == set()
    assert harness.active == 0


async def test_unexpected_exception_cancels_siblings_without_orphans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boom, stalled = uuid4(), uuid4()
    harness = _Harness({boom: RuntimeError("boom")}, stall={stalled})
    _install(monkeypatch, harness)
    with pytest.raises(BaseExceptionGroup) as excinfo:
        await scoring.score_ids(
            user_id=USER_ID,
            ids=[stalled, boom],
            profile=CandidateProfile(summary="Backend engineer"),
            profile_version=1,
            settings=LlmStoredSettings(provider="own_key", model="fake-model"),
            client=SimpleNamespace(),  # type: ignore[arg-type]
        )
    assert excinfo.group_contains(RuntimeError)
    remaining = set(asyncio.all_tasks()) - {asyncio.current_task()}
    assert remaining == set()
    assert harness.active == 0
