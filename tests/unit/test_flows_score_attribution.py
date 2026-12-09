"""MT-561: ``flows.score`` must thread ``user_id`` into ``OpenRouterBackend``.

Pre-fix the flow built ``OpenRouterBackend(settings)`` with no actor,
so the ctor fell through to ``load_user_settings()`` (admin defaults).
That bypassed the per-user OR sub-key (L4 cap) on every scored job and
billed the master key with zero attribution.

This unit test intercepts the backend ctor and asserts ``user_id`` is
non-None on every ``score_jobs`` invocation. The test stays at the
ctor seam so it doesn't have to mock the entire scoring pipeline.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from flows import score as score_module


@pytest.fixture(autouse=True)
def _silence_prefect_logger(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace Prefect's ``get_run_logger`` with a stdlib logger."""
    import logging as _logging

    monkeypatch.setattr(
        score_module,
        "get_run_logger",
        lambda: _logging.getLogger("t"),
    )


class _AbortAfterCtor(RuntimeError):
    """Sentinel raised by the backend stub to short-circuit the flow."""


def _make_capturing_ctor(captured: dict[str, Any]) -> type:
    """Return a stub backend class that records ``user_id`` then aborts.

    The flow body keeps going after ctor (profile load, queue scan); we
    only care about the kwargs the ctor saw, so the stub raises a
    sentinel exception to halt the flow without needing DB / OR mocks.
    """

    class _Stub:
        def __init__(self, settings: Any, **kwargs: Any) -> None:
            captured["user_id"] = kwargs.get("user_id")
            raise _AbortAfterCtor("captured")

    return _Stub


@pytest.mark.asyncio
async def test_score_flow_threads_user_id_into_backend_ctor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit ``user_id`` arg lands on the OR backend ctor."""
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        score_module,
        "OpenRouterBackend",
        _make_capturing_ctor(captured),
    )
    # The flow loads per-user settings + profile after the backend ctor;
    # we never reach those because the stub aborts. Stub them anyway in
    # case ordering shifts.
    monkeypatch.setattr(
        score_module,
        "get_settings_for_user",
        lambda _u: MagicMock(scoring=MagicMock(batch_size=10, concurrent_requests=1)),
    )

    with pytest.raises(_AbortAfterCtor):
        await score_module.score_jobs(
            user_id="alice@example.com",
            one_pass=True,
        )

    assert captured.get("user_id") == "alice@example.com"


@pytest.mark.asyncio
async def test_score_flow_threads_default_user_id_when_arg_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legacy call site (no ``user_id``) still resolves a non-None actor.

    Pre-fix the ctor saw ``user_id=None`` and tripped the
    ``openrouter.user_id_missing`` warning. Post-fix the flow resolves
    the admin default email via ``_default_user_id`` and threads that.
    """
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        score_module,
        "OpenRouterBackend",
        _make_capturing_ctor(captured),
    )
    monkeypatch.setattr(
        score_module,
        "get_settings_for_user",
        lambda _u: MagicMock(scoring=MagicMock(batch_size=10, concurrent_requests=1)),
    )
    monkeypatch.setattr(
        score_module,
        "_default_user_id",
        lambda: "admin@example.com",
    )

    with pytest.raises(_AbortAfterCtor):
        await score_module.score_jobs(one_pass=True)

    assert captured.get("user_id") == "admin@example.com"
    assert captured["user_id"] is not None
