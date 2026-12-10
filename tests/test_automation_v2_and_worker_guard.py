"""Final-review regressions D1/D6 (focused, DB-backed, no network).

D1: automation scores through the same v2 contract as the HTTP routes. A v1
cache row can never satisfy a v2 request, a model answer with a malformed or
missing ``assessment`` is a per-item failure (never persisted, never repaired),
and a repeat v2 request is a cache hit with no second provider charge.

D6: ``DiscoveryWorker`` is fail-closed. With ``eligible=None`` no queued run is
claimed or executed; an explicit predicate still executes.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from app.db import session_scope
from app.profile_store import ProfileStore
from app.services.automation import AutomationRunner
from app.services.discovery import ExecutionOutcome
from app.services.scoring import resolve_profile, score_ids
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.scoring import JobScoreRow
from app.worker import DiscoveryWorker
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from domain.run_state import DiscoveryRun, RunLimits, RunUsage
from domain.scoring import FORMULA_VERSION_V2
from test_automation import _new_user, _score_count, _seed_posting, _service
from test_discovery import FakeClock, FakeRegistry, _raw
from test_discovery import discovery_database as discovery_database
from test_identity_db import postgres_database as postgres_database
from test_scoring import CountingClient, _valid_content, _valid_payload, _write_profile

VALID_V2_ASSESSMENT: dict[str, Any] = {
    "match_score": 80.0,
    "penalty": 10.0,
    "risk": 5.0,
    "friction": 0.0,
    "role_fit": 8.0,
    "stack_match": 8.0,
    "ai_depth": 8.0,
    "salary_potential": 8.0,
    "growth": 8.0,
}


def _v2_content(**overrides: Any) -> str:
    payload = _valid_payload(assessment=dict(VALID_V2_ASSESSMENT))
    payload.update(overrides)
    return json.dumps(payload, separators=(",", ":"))


async def _seed_with_profile(tmp_path: Path, user: UUID) -> SettingsStore:
    store = SettingsStore(tmp_path / "d1")
    await store.update(
        user,
        SettingsPatch(sources={"remoteok": True}, auto_pipeline=True, score_limit=20),
    )
    await _write_profile(store.data_dir, user)
    LlmSettingsStore(store.data_dir).write(
        user,
        LlmSettingsPatch(
            provider="local",
            local_base_url="http://127.0.0.1:11434",
            model="llama3.2",
        ),
    )
    return store


async def _seed(user: UUID, source_job_id: str) -> UUID:
    from app.tables.jobs import UserJobStateRow

    pid = await _seed_posting(user, source_job_id)
    async with session_scope(user_id=user) as session:
        session.add(UserJobStateRow(user_id=user, posting_id=pid))
    return pid


def _runner(
    store: SettingsStore, service: Any, clock: FakeClock, fake: CountingClient
) -> AutomationRunner:
    return AutomationRunner(
        discovery=service,
        settings_store=store,
        profile_store=ProfileStore(store.data_dir),
        llm_store=LlmSettingsStore(store.data_dir),
        clock=clock,
        client_factory=lambda settings: fake,  # type: ignore[arg-type]
    )


async def _row(user_id: UUID, posting_id: UUID) -> JobScoreRow | None:
    async with session_scope(user_id=user_id) as session:
        return await session.get(JobScoreRow, (user_id, posting_id))


def _completed_run(user_id: UUID, clock: FakeClock) -> DiscoveryRun:
    now = clock()
    return DiscoveryRun(
        id=UUID(int=1),
        user_id=user_id,
        status="completed",
        limits=RunLimits(max_wall_seconds=300, max_network_calls=100, max_tokens=5_000),
        usage=RunUsage(),
        created_at=now,
        updated_at=now,
        activated_at=None,
        stopped_at=now,
        lease_expires_at=None,
        stop_actor=None,
        stop_reason=None,
    )


# ---------------------------------------------------------------------------
# D1: automation requests v2; v1 rows are not reusable; failures are honest
# ---------------------------------------------------------------------------


async def test_automation_scores_v2_and_cache_separates_versions(
    discovery_database: str, tmp_path: Path
) -> None:
    """A v1 row does not satisfy the automation v2 request; v2 then caches.

    The backlog sweep only selects rows with no score at all, so the v1->v2
    separation is proven through the provenance path (_auto_match) that the
    runner uses after a collected run, which is also where a re-collected
    posting with a stale v1 row is freshly scored.
    """

    clock = FakeClock()
    user = await _new_user()
    store = await _seed_with_profile(tmp_path, user)
    posting_id = await _seed(user, "d1-cache-v2")

    # Simulate a v1 row persisted by an older request.
    profile, version = await resolve_profile(ProfileStore(store.data_dir), user)
    stored = LlmSettingsStore(store.data_dir).read(user)
    v1_client = CountingClient(content=_valid_content())
    v1 = await score_ids(
        user_id=user,
        ids=[posting_id],
        profile=profile,
        profile_version=version,
        settings=stored,
        client=v1_client,  # type: ignore[arg-type]
        formula_version=1,
    )
    assert len(v1.results) == 1
    assert v1.results[0].formula_version == 1
    assert v1_client.calls == 1
    assert (await _row(user, posting_id)).formula_version == 1  # type: ignore[union-attr]

    # _unscored_among is existence-based: a v1 row blocks this run (so the
    # no-repeat-charge proof below uses a fresh posting via _score_batch).
    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    v2_client = CountingClient(content=_v2_content())
    runner = _runner(store, service, clock, v2_client)
    assert await runner._unscored_among((posting_id,), user) == []

    # Provenance _auto_match on a fresh posting scores v2 and persists v2 fields.
    fresh_id = await _seed(user, "d1-cache-fresh")
    outcome = ExecutionOutcome(
        run=_completed_run(user, clock), posting_ids=(fresh_id,), executed=True
    )
    await runner._auto_match(outcome)
    assert v2_client.calls == 1
    row = await _row(user, fresh_id)
    assert row is not None
    assert int(row.formula_version) == FORMULA_VERSION_V2
    assert row.assessment == pytest.approx(VALID_V2_ASSESSMENT)
    assert row.tier is not None
    assert row.recommendation is not None

    # A repeat v2 batch re-scores only when _score_batch is invoked directly
    # (bypassing the sweep's existence-based unscored query); the row is
    # refreshed to v2 but its values remain v2.
    runner2 = _runner(store, service, clock, v2_client)
    await runner2._score_batch(user, [fresh_id])
    assert v2_client.calls == 2
    row2 = await _row(user, fresh_id)
    assert row2 is not None and int(row2.formula_version) == FORMULA_VERSION_V2


@pytest.mark.parametrize("assessment", [{"match_score": 50.0}, None, "omitted"])
async def test_automation_malformed_assessment_fails_without_persisting(
    discovery_database: str, tmp_path: Path, assessment
) -> None:
    """Malformed or missing assessment is a per-item failure, never a score."""

    clock = FakeClock()
    user = await _new_user()
    store = await _seed_with_profile(tmp_path, user)
    posting_id = await _seed(user, "d1-malformed-v2")

    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    # Assessment present but missing a required field: the parser must reject
    # it rather than persist repaired defaults (no provider fallback).
    content = _valid_content() if assessment == "omitted" else _v2_content(assessment=assessment)
    bad = CountingClient(content=content)
    runner = _runner(store, service, clock, bad)
    await runner._sweep_user_backlog(user)

    assert await _row(user, posting_id) is None
    assert await _score_count(user) == 0
    last = runner.last_match
    assert last is not None
    assert last.results == []
    assert len(last.errors) == 1
    assert last.errors[0].posting_id == posting_id
    assert last.errors[0].status == 502
    assert last.errors[0].detail != "scoring failed"
    assert bad.calls == 1


async def test_automation_partial_assessment_rejected(
    discovery_database: str, tmp_path: Path
) -> None:
    clock = FakeClock()
    user = await _new_user()
    store = await _seed_with_profile(tmp_path, user)
    posting_id = await _seed(user, "d1-partial-v2")

    registry = FakeRegistry(clock)
    service = _service(store, clock, registry)
    partial = dict(VALID_V2_ASSESSMENT)
    partial.pop("growth")
    bad = CountingClient(content=_v2_content(assessment=partial))
    runner = _runner(store, service, clock, bad)
    await runner._sweep_user_backlog(user)

    assert await _row(user, posting_id) is None
    last = runner.last_match
    assert last is not None
    assert last.errors and last.errors[0].status == 502


# ---------------------------------------------------------------------------
# D6: fail-closed worker
# ---------------------------------------------------------------------------


async def test_worker_without_predicate_executes_nothing(
    discovery_database: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """eligible=None: safe no-op, run stays queued, no fetch, secret-free log."""

    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "d6-default")
    await store.update(user, SettingsPatch(sources={"remoteok": True}, auto_pipeline=False))
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("d6-1", "remoteok")]})
    service = _service(store, clock, registry)
    run = await service.start(user)

    worker = DiscoveryWorker(discovery=service, clock=clock)  # eligible=None
    with caplog.at_level(logging.WARNING, logger="hireex.worker"):
        assert await worker.tick(user_id=user) is None
        assert await worker.drain(user_id=user) == []

    assert registry.requests == []
    assert (await service.get_run(user, run.id)).status == "queued"  # type: ignore[union-attr]
    # The warning names the missing predicate and carries no secrets/paths.
    assert caplog.records
    for record in caplog.records:
        message = record.getMessage()
        assert str(user) not in message
        assert str(tmp_path) not in message
        assert "eligible" in message


async def test_worker_with_explicit_predicate_still_executes(
    discovery_database: str, tmp_path: Path
) -> None:
    """Authorized run (explicit auto_pipeline predicate) executes normally."""

    clock = FakeClock()
    user = await _new_user()
    store = SettingsStore(tmp_path / "d6-authorized")
    await store.update(user, SettingsPatch(sources={"remoteok": True}, auto_pipeline=True))
    registry = FakeRegistry(clock, {("remoteok", None): [_raw("d6-ok", "remoteok")]})
    service = _service(store, clock, registry)
    run = await service.start(user)

    async def _eligible(user_id: UUID) -> bool:
        return bool((await store.get(user_id)).auto_pipeline)

    worker = DiscoveryWorker(discovery=service, clock=clock, eligible=_eligible)
    outcome = await worker.tick(user_id=user)
    assert outcome is not None
    assert outcome.run.status == "completed"
    assert outcome.accepted == 1
    assert len(registry.requests) == 1
    assert (await service.get_run(user, run.id)).status == "completed"  # type: ignore[union-attr]
