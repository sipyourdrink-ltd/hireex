"""MT-803 — score flow must hand SQL helpers the resolved UUID, not raw email.

Pre-fix the supervisor-driven score flow stored ``user`` as the admin
email (``admin@example.com``) and forwarded it straight into
``get_unscored_jobs(user, ...)`` and ``save_scores_batch(..., user_id=user)``.
Both helpers bind the value into ``CAST(:user_id AS uuid)`` /
``CAST(:uid AS uuid)``; Postgres responded with
``InvalidTextRepresentation`` and the blanket ``except Exception`` in
``_get_unscored_jobs_impl`` returned ``[]``. The pipeline reported
PIPELINE IDLE / 0 jobs scored even with thousands of unscored rows.

This regression pins the contract by intercepting the helpers and
asserting the SQL bind for ``:user_id`` / ``:uid`` is a UUID-shaped
string (parses as :class:`uuid.UUID`), never the raw email.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from flows import score as score_module

_USER_EMAIL = "admin@example.com"
_USER_UUID = UUID("11111111-2222-3333-4444-555555555555")


@pytest.fixture(autouse=True)
def _silence_run_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the run-logger shim with a stdlib logger so warnings don't blow."""
    import logging as _logging

    monkeypatch.setattr(
        score_module,
        "get_run_logger",
        lambda: _logging.getLogger("t"),
    )


class _StopFlow(RuntimeError):
    """Sentinel raised once we have captured the bind we care about."""


def _stub_settings() -> Any:
    """Minimal settings stub — only the attributes the flow reads pre-batch."""
    scoring = MagicMock(
        batch_size=10,
        concurrent_requests=1,
        user_sim_threshold=0.95,
        user_sim_shadow=False,
        user_sim_min_audit_rows=10,
        user_sim_max_disagreement=2.0,
    )
    return MagicMock(scoring=scoring, openrouter=MagicMock(), llm=MagicMock())


def _patch_common(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install the common stubs (settings, profile, OR backend, resolver)."""
    monkeypatch.setattr(
        score_module,
        "get_settings_for_user",
        lambda _u: _stub_settings(),
    )
    monkeypatch.setattr(
        score_module,
        "get_candidate_profile_for_user",
        lambda _u: object(),
    )
    monkeypatch.setattr(
        score_module,
        "_default_user_id",
        lambda: _USER_EMAIL,
    )

    class _Backend:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self._default = "test/model"
            self._fallback = "test/fallback"

        def pop_call_stats(self) -> tuple[int, int, int]:
            return 0, 0, 0

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(score_module, "OpenRouterBackend", _Backend)

    async def _fake_resolve(
        uid: str,
        _logger: Any,
    ) -> tuple[UUID, str, bool, bool]:
        # (uuid, plan, has_byok, is_admin)
        return _USER_UUID, "free", True, False

    monkeypatch.setattr(
        score_module,
        "_resolve_user_uuid_and_plan",
        _fake_resolve,
    )

    # Score as a regular tenant: admins are skipped before any SQL helper.
    async def _not_admin(_uid: Any) -> bool:
        return False

    monkeypatch.setattr(score_module, "_user_is_admin", _not_admin)
    monkeypatch.setattr(score_module, "_is_lite_owner", _not_admin)

    # The score path also runs ``proc_metrics.reset(...)`` and friends —
    # stub them so missing Redis doesn't crash the flow before our
    # helpers run.
    metrics = score_module.proc_metrics
    monkeypatch.setattr(
        metrics,
        "reset",
        AsyncMock(return_value=None),
        raising=False,
    )
    monkeypatch.setattr(
        metrics,
        "incr",
        AsyncMock(return_value=None),
        raising=False,
    )
    monkeypatch.setattr(
        metrics,
        "set_tokens_sample",
        AsyncMock(return_value=None),
        raising=False,
    )
    monkeypatch.setattr(
        metrics,
        "push_latency",
        AsyncMock(return_value=None),
        raising=False,
    )


@pytest.mark.asyncio
async def test_get_unscored_jobs_receives_uuid_not_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``get_unscored_jobs(user_id=...)`` must be called with a UUID-shaped string.

    Pre-fix the call site forwarded the email literally; the SQL CTE
    binds ``:user_id`` into ``CAST(:user_id AS uuid)`` and Postgres
    raises ``InvalidTextRepresentation``. The blanket exception handler
    swallowed it silently — the flow looked healthy but never scored.
    """
    _patch_common(monkeypatch)

    captured: dict[str, Any] = {}

    async def _stub_get_unscored_jobs(
        user_id: str,
        **_kwargs: Any,
    ) -> list[dict]:
        captured["user_id"] = user_id
        # Halt the flow before we hit the OR / DB layer.
        raise _StopFlow("captured")

    monkeypatch.setattr(
        score_module,
        "get_unscored_jobs",
        _stub_get_unscored_jobs,
    )

    with pytest.raises(_StopFlow):
        await score_module.score_jobs(
            user_id=_USER_EMAIL,
            one_pass=True,
            max_concurrent=1,
            batch_size=10,
        )

    bound = captured.get("user_id")
    assert bound is not None, "get_unscored_jobs must be invoked"
    assert bound != _USER_EMAIL, (
        "Email leaked into the SQL helper — Postgres will raise "
        "InvalidTextRepresentation on CAST(:user_id AS uuid). "
        "The flow must pass the resolved UUID string instead."
    )
    # The bind must parse cleanly as a UUID.
    parsed = UUID(bound)
    assert parsed == _USER_UUID


@pytest.mark.asyncio
async def test_save_scores_batch_receives_uuid_not_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``save_scores_batch(user_id=...)`` must also receive a UUID-shaped string.

    The bulk in-flight UPDATE binds ``:uid`` into
    ``CAST(:uid AS uuid)``. An email-shaped param raises and the flow
    silently leaves the per-(user, job) mutex held until the 15 min
    stale-claim sweeper kicks in.
    """
    _patch_common(monkeypatch)

    captured: dict[str, Any] = {}

    async def _stub_save(
        successful_ids: list[int],
        failed_ids: list[int],
        *,
        user_id: str,
    ) -> tuple[int, int]:
        captured["user_id"] = user_id
        captured["successful"] = list(successful_ids)
        captured["failed"] = list(failed_ids)
        return 0, 0

    monkeypatch.setattr(score_module, "save_scores_batch", _stub_save)

    # Inject a single fake job so the flow progresses past the queue
    # scan into the save-batch path.
    async def _one_job(user_id: str, **_kwargs: Any) -> list[dict]:
        return [
            {
                "id": 1,
                "role_title": "X",
                "company_title": "Y",
                "role_location": "Z",
                "role_description": "desc",
                "external_id": "ex1",
                "source": "src",
                "posting_date": None,
            }
        ]

    monkeypatch.setattr(score_module, "get_unscored_jobs", _one_job)

    # Stub the per-row scoring path (score + persist in one call).
    async def _fake_persist(*_a: Any, **_kw: Any) -> tuple[Any, str]:
        payload = MagicMock()
        payload.model_dump.return_value = {
            "match_score": 50,
            "unified_score": 5.0,
        }
        payload.ai_model_reasoning = "stub"
        payload.tailoring_hint = None
        return payload, "llm"

    monkeypatch.setattr(score_module, "score_and_persist", _fake_persist)

    class _SessionCtx:
        async def __aenter__(self) -> Any:
            session = MagicMock()
            session.execute = AsyncMock()
            session.commit = AsyncMock()
            return session

        async def __aexit__(self, *_a: object) -> None:
            return None

    monkeypatch.setattr(score_module, "get_session", _SessionCtx)

    await score_module.score_jobs(
        user_id=_USER_EMAIL,
        one_pass=True,
        max_concurrent=1,
        batch_size=1,
    )

    bound = captured.get("user_id")
    assert bound is not None, "save_scores_batch must be invoked"
    assert bound != _USER_EMAIL, (
        "Email leaked into save_scores_batch — Postgres will raise on "
        "CAST(:uid AS uuid) and the per-user mutex stays held."
    )
    parsed = UUID(bound)
    assert parsed == _USER_UUID
