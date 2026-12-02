"""MT-908: ``/onboarding/finalize`` background task must hold a strong reference.

Pre-fix the finalize route called ``asyncio.create_task(...)`` without
keeping a reference to the returned task. CPython 3.12 docs warn that
such tasks can be GC'd mid-flight; on a docker-compose redeploy the
api container's lifespan didn't await them either, so the
``recompute_user_embedding`` background work was silently abandoned
and the user's ``profile_embedding`` stayed NULL forever.

Coverage:

* ``test_finalize_anchors_task_on_app_state`` — the task lands on
  ``app.state.bg_tasks`` (production) so the lifespan teardown can
  drain it on shutdown.
* ``test_finalize_falls_back_to_module_set_without_app_state`` — when
  the request has no ``app.state.bg_tasks`` (test harness without the
  api lifespan), the task is anchored on the module-level
  ``_STANDALONE_BG_TASKS`` set as a safety net.
* ``test_finalize_route_uses_strong_reference`` — static source guard:
  the finalize body references ``bg_tasks`` and an ``add_done_callback``
  so a future refactor that drops the anchor pattern fails the build.
* ``test_lifespan_drains_bg_tasks_on_shutdown`` — the api lifespan
  teardown drains tasks anchored on ``app.state.bg_tasks`` (with a
  cancellation budget) so a graceful redeploy mid-finalize doesn't
  silently drop in-flight recomputes.
"""

from __future__ import annotations

import asyncio
import inspect

import pytest


def test_finalize_route_uses_strong_reference() -> None:
    """Static guard: finalize must anchor the bg task and tag a done callback.

    A future refactor that re-introduces the unanchored
    ``asyncio.create_task(...)`` pattern fails this guard so the MT-908
    regression cannot ship silently.
    """
    from api.routes import onboarding as onboarding_route

    src = inspect.getsource(onboarding_route.finalize)
    assert "bg_tasks" in src, (
        "MT-908: finalize must anchor the background task on the "
        "lifespan-managed app.state.bg_tasks set"
    )
    assert "add_done_callback" in src, (
        "MT-908: finalize must register a done-callback so completed "
        "tasks are removed from the anchor set (memory hygiene)"
    )
    # The fallback module-level set is the safety net for harnesses
    # that mount the router without the api lifespan.
    assert "_STANDALONE_BG_TASKS" in src


@pytest.mark.asyncio
async def test_finalize_anchors_task_on_app_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct unit test: the task lands on ``app.state.bg_tasks``.

    We exercise the route body by stubbing every collaborator the route
    touches (i18n, profile commit, recompute, settings store, cache).
    The test asserts that after the route returns, exactly one task was
    placed on the lifespan-managed set.
    """
    from types import SimpleNamespace
    from uuid import uuid4

    from api.routes import onboarding as onboarding_route

    # ``app.state.bg_tasks`` mirrors the lifespan wiring in api/main.py.
    bg_tasks: set[asyncio.Task[object]] = set()
    app = SimpleNamespace(state=SimpleNamespace(bg_tasks=bg_tasks))
    request = SimpleNamespace(app=app, cookies={})

    user_id = uuid4()
    current_user = SimpleNamespace(id=user_id, email="alice@example.com")

    # Real CandidateProfile would require a heavy schema mock; instead
    # we stub the body in-place with a single attribute the route
    # touches (``_validate_targets``).
    body = SimpleNamespace(
        profile=SimpleNamespace(),
        location_scope="city",
        location_targets=["NYC"],
        work_mode="remote",
        _validate_targets=lambda: None,
    )

    # Stub the disk write + cache + settings store. Each is a no-op
    # awaitable / no-op callable.
    monkeypatch.setattr(
        onboarding_route,
        "_commit_profile_to_disk",
        lambda *_a, **_k: 0,
    )
    monkeypatch.setattr(
        onboarding_route,
        "user_files_root",
        lambda *_a, **_k: __import__("pathlib").Path("/tmp"),
    )
    monkeypatch.setattr(
        onboarding_route,
        "load_user_settings",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        onboarding_route,
        "save_user_settings",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        onboarding_route,
        "i18n_t",
        lambda _locale, _key: "subject",
    )
    monkeypatch.setattr(
        onboarding_route,
        "locale_from_request",
        lambda *_a, **_k: "en",
    )

    # The recompute is what we are NOT racing against — make it a long
    # sleep so the route returns BEFORE the task finishes; the anchor
    # must keep the task alive until we explicitly cancel it below.
    started = asyncio.Event()

    async def _slow_recompute(*_a: object, **_k: object) -> None:
        started.set()
        await asyncio.sleep(0.5)

    monkeypatch.setattr(
        onboarding_route,
        "recompute_user_embedding",
        _slow_recompute,
    )

    # Cache invalidation is best-effort and imports lazily; stub the
    # import target so the module-level _PERSONALIZATION_CACHE is a
    # plain mock with the .delete contract.
    import api.routes.settings as settings_route

    settings_route._PERSONALIZATION_CACHE.clear()

    response = await onboarding_route.finalize(
        body=body,
        current_user=current_user,
        session=None,  # type: ignore[arg-type]
        request=request,
        accept_language=None,
    )

    assert response.first_run_id, "MT-06: finalize must mint a run id"
    assert len(bg_tasks) == 1, (
        f"MT-908: expected exactly one anchored task on app.state.bg_tasks, "
        f"got {len(bg_tasks)}"
    )

    # The task should still be running when the route returns (the
    # anchor keeps it alive). Cancel + drain so the test exits cleanly.
    task = next(iter(bg_tasks))
    assert not task.done()
    task.cancel()
    import contextlib

    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


@pytest.mark.asyncio
async def test_finalize_falls_back_to_module_set_without_app_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Standalone test client without lifespan: task lands on the module set."""
    from types import SimpleNamespace
    from uuid import uuid4

    from api.routes import onboarding as onboarding_route

    # No bg_tasks attribute on app.state — mirrors a TestClient mounted
    # without the api lifespan.
    app = SimpleNamespace(state=SimpleNamespace())
    request = SimpleNamespace(app=app, cookies={})

    body = SimpleNamespace(
        profile=SimpleNamespace(),
        location_scope="city",
        location_targets=["NYC"],
        work_mode="remote",
        _validate_targets=lambda: None,
    )

    monkeypatch.setattr(
        onboarding_route,
        "_commit_profile_to_disk",
        lambda *_a, **_k: 0,
    )
    monkeypatch.setattr(
        onboarding_route,
        "user_files_root",
        lambda *_a, **_k: __import__("pathlib").Path("/tmp"),
    )
    monkeypatch.setattr(
        onboarding_route,
        "load_user_settings",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        onboarding_route,
        "save_user_settings",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        onboarding_route,
        "i18n_t",
        lambda _locale, _key: "subject",
    )
    monkeypatch.setattr(
        onboarding_route,
        "locale_from_request",
        lambda *_a, **_k: "en",
    )

    async def _slow_recompute(*_a: object, **_k: object) -> None:
        await asyncio.sleep(0.5)

    monkeypatch.setattr(
        onboarding_route,
        "recompute_user_embedding",
        _slow_recompute,
    )

    import api.routes.settings as settings_route

    settings_route._PERSONALIZATION_CACHE.clear()
    onboarding_route._STANDALONE_BG_TASKS.clear()

    user_id = uuid4()
    response = await onboarding_route.finalize(
        body=body,
        current_user=SimpleNamespace(id=user_id, email="alice@example.com"),
        session=None,  # type: ignore[arg-type]
        request=request,
        accept_language=None,
    )
    assert response.first_run_id

    assert len(onboarding_route._STANDALONE_BG_TASKS) == 1, (
        "MT-908: without app.state.bg_tasks, finalize must fall back "
        "to the module-level standalone set as a safety net"
    )
    task = next(iter(onboarding_route._STANDALONE_BG_TASKS))
    task.cancel()
    import contextlib

    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


@pytest.mark.asyncio
async def test_lifespan_drains_bg_tasks_on_shutdown() -> None:
    """The api lifespan must await tasks anchored on ``app.state.bg_tasks``.

    Static-source guard against a regression that drops the drain
    block. We exercise the source rather than the lifespan body itself
    because the body opens a Redis connection and validates the auth
    cookie config — both of which require a live config harness.
    """
    from api import main as api_main

    src = inspect.getsource(api_main.lifespan)
    assert "bg_tasks" in src, (
        "MT-908: api lifespan must drain app.state.bg_tasks on shutdown"
    )
    assert "asyncio.wait_for" in src, (
        "MT-908: lifespan drain must use a wait_for budget so a stuck "
        "background task cannot block the container teardown"
    )
    assert "task.cancel()" in src, (
        "MT-908: tasks that overrun the drain budget must be cancelled"
    )
