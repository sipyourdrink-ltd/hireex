"""OpenRouter is told not to collect data, and unattended sending needs a stored yes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.services.automation import AutomationRunner
from domain.llm import (
    LlmSettingsPatch,
    LlmSettingsStore,
    LlmStoredSettings,
    ModelMessage,
    ModelRequest,
    OwnKeyClient,
)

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

    assert store.write(user, LlmSettingsPatch(background_consent=True)).background_consent
    assert store.view(user).background_consent is True
    assert store.write(user, LlmSettingsPatch(model=_FREE, num_ctx=8192)).background_consent

    assert not store.write(user, LlmSettingsPatch(model="vendor/other:free")).background_consent
    assert not store.write(user, LlmSettingsPatch(model=_FREE)).background_consent
    store.write(user, LlmSettingsPatch(background_consent=True))
    assert not store.write(user, LlmSettingsPatch(provider="none")).background_consent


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
