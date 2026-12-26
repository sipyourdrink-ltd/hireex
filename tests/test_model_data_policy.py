"""OpenRouter is told not to collect data, and unattended sending needs a stored yes."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from app.services.automation import AutomationRunner
from domain.llm import (
    BackgroundConsentConflict,
    LlmSettingsPatch,
    LlmSettingsStore,
    LlmStoredSettings,
    ModelMessage,
    ModelRequest,
    OwnKeyClient,
)
from test_llm_local_options import application

_FREE = "vendor/model:free"


def _capture(sent: list[dict[str, Any]]) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
        )

    return httpx.MockTransport(handle)


def _request() -> ModelRequest:
    return ModelRequest(messages=[ModelMessage(role="user", content="hello")], reasoning="off")


def _grant(store: LlmSettingsStore, user: UUID) -> LlmSettingsPatch:
    view = store.view(user)
    return LlmSettingsPatch.model_validate(
        {
            "background_consent": True,
            "background_consent_for": view.model_dump(include={"provider", "model", "updated_at"}),
        }
    )


async def test_openrouter_requests_deny_data_collection() -> None:
    sent: list[dict[str, Any]] = []

    await OwnKeyClient("synthetic-key", model=_FREE, transport=_capture(sent)).complete(_request())

    assert sent[0]["provider"] == {"data_collection": "deny"}


def test_consent_is_off_by_default_and_ends_when_the_model_changes(tmp_path: Path) -> None:
    store = LlmSettingsStore(tmp_path)
    user = uuid4()
    chosen = store.write(
        user, LlmSettingsPatch(provider="own_key", model=_FREE, api_key="synthetic-key")
    )
    assert chosen.background_consent is False

    assert store.write(user, _grant(store, user)).background_consent
    assert store.view(user).background_consent is True
    assert store.write(user, LlmSettingsPatch(model=_FREE, num_ctx=8192)).background_consent

    assert not store.write(user, LlmSettingsPatch(model="vendor/other:free")).background_consent
    assert not store.write(user, LlmSettingsPatch(model=_FREE)).background_consent
    store.write(user, _grant(store, user))
    assert not store.write(user, LlmSettingsPatch(provider="none")).background_consent


def test_stale_grant_cannot_change_or_restore_a_destination(tmp_path: Path) -> None:
    user = uuid4()
    first, second = LlmSettingsStore(tmp_path), LlmSettingsStore(tmp_path)
    first.write(user, LlmSettingsPatch(provider="own_key", model=_FREE, api_key="synthetic-key"))
    grant = _grant(first, user)
    with pytest.raises(BackgroundConsentConflict):
        first.write(user, LlmSettingsPatch(background_consent=True))
    with pytest.raises(BackgroundConsentConflict):
        first.write(user, grant.model_copy(update={"model": "vendor/other:free"}))

    changed = second.write(user, LlmSettingsPatch(model="vendor/other:free"))
    with pytest.raises(BackgroundConsentConflict):
        first.write(user, grant)
    assert first.read(user) == changed
    assert not changed.background_consent

    second.write(user, LlmSettingsPatch(model=_FREE))
    with pytest.raises(BackgroundConsentConflict):
        first.write(user, grant)
    assert not first.read(user).background_consent
    assert first.write(user, _grant(first, user)).background_consent


def test_grant_waiting_for_a_concurrent_model_change_rechecks_the_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = uuid4()
    browser, writer = LlmSettingsStore(tmp_path), LlmSettingsStore(tmp_path)
    writer.write(user, LlmSettingsPatch(provider="own_key", model=_FREE, api_key="synthetic-key"))
    grant = _grant(browser, user)
    writing, release, granting = threading.Event(), threading.Event(), threading.Event()
    replace = writer._atomic_write

    def pause_before_replace(identifier: UUID, document: dict[str, Any]) -> None:
        writing.set()
        assert release.wait(10)
        replace(identifier, document)

    def submit_consent() -> None:
        granting.set()
        browser.write(user, grant)

    monkeypatch.setattr(writer, "_atomic_write", pause_before_replace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        change = pool.submit(writer.write, user, LlmSettingsPatch(model="vendor/other:free"))
        try:
            assert writing.wait(10)
            pending = pool.submit(submit_consent)
            assert granting.wait(10)
        finally:
            release.set()
        changed = change.result(timeout=10)
        with pytest.raises(BackgroundConsentConflict):
            pending.result(timeout=10)
    assert browser.read(user) == changed
    assert not changed.background_consent


async def test_settings_api_rejects_stale_grant_and_allows_revocation(tmp_path: Path) -> None:
    app, user = application(tmp_path, httpx.MockTransport(lambda _: pytest.fail("unexpected call")))
    store = LlmSettingsStore(tmp_path)
    store.write(user.id, LlmSettingsPatch(provider="own_key", model=_FREE, api_key="synthetic-key"))
    path = "/api/llm/settings"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        displayed = (await client.get(path)).json()
        grant = {
            "background_consent": True,
            "background_consent_for": {
                key: displayed[key] for key in ("provider", "model", "updated_at")
            },
        }
        assert (await client.put(path, json={"background_consent": True})).status_code == 409
        changed = await client.put(path, json={"model": "vendor/other:free"})
        assert changed.status_code == 200
        stale = await client.put(path, json=grant)
        assert stale.status_code == 409
        assert stale.headers["cache-control"] == "no-store"
        assert "synthetic-key" not in stale.text
        assert (await client.get(path)).json() == changed.json()
        assert not store.read(user.id).background_consent
        accepted = await client.put(
            path, json=_grant(store, user.id).model_dump(mode="json", exclude_unset=True)
        )
        assert accepted.status_code == 200
        assert accepted.json()["background_consent"] is True
        revoked = await client.put(path, json={"background_consent": False})
        assert revoked.status_code == 200
        assert not store.read(user.id).background_consent


class _Store:
    def __init__(self, stored: LlmStoredSettings) -> None:
        self.stored = stored

    def read(self, _user_id: object) -> LlmStoredSettings:
        return self.stored


@pytest.mark.parametrize("consented", [False, True])
async def test_background_scoring_waits_for_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, consented: bool
) -> None:
    built: list[LlmStoredSettings] = []
    loaded: list[object] = []

    async def profile(_store: object, user_id: object) -> tuple[object, int]:
        loaded.append(user_id)
        return object(), 1

    async def score(**_kwargs: Any) -> object:
        from app.services.automation import BulkScoreResult

        return BulkScoreResult(results=[], errors=[])

    monkeypatch.setattr("app.services.automation.resolve_profile", profile)
    monkeypatch.setattr("app.services.automation.score_ids", score)
    runner = AutomationRunner(
        discovery=None,  # type: ignore[arg-type]
        scheduler=None,
        settings_store=None,  # type: ignore[arg-type]
        profile_store=None,  # type: ignore[arg-type]
        llm_store=_Store(
            LlmStoredSettings(provider="own_key", model=_FREE, background_consent=consented)
        ),  # type: ignore[arg-type]
        client_factory=lambda stored: built.append(stored),
    )

    await runner._score_batch(uuid4(), [uuid4()])

    assert bool(built) is consented
    assert bool(loaded) is consented
