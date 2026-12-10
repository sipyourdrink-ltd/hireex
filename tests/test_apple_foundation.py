"""Synthetic process and HTTP coverage for the native Apple adapter.

These tests exercise protocol, selection and errors. They do not claim a live
Apple Intelligence generation or use any paid model or host service.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.apple_foundation_bridge import create_bridge_app, validate_listener
from app.services.scoring import build_client
from domain.extract import build_selected_extractor
from domain.llm import (
    APPLE_LOCAL_BIN_ENV,
    APPLE_LOCAL_TOKEN_ENV,
    APPLE_LOCAL_URL_ENV,
    DEFAULT_APPLE_LOCAL_MODEL,
    AppleLocalModelClient,
    LlmSettingsPatch,
    LlmSettingsStore,
    LlmStoredSettings,
    ModelConfigurationError,
    ModelMessage,
    ModelRequest,
    ModelResponseError,
    ModelUnavailable,
)
from domain.onboarding import ExtractionRequest, ExtractionUnavailable
from domain.scoring import MissingScoreModel


@pytest.fixture(autouse=True)
def _isolated_apple_config(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (APPLE_LOCAL_BIN_ENV, APPLE_LOCAL_URL_ENV, APPLE_LOCAL_TOKEN_ENV):
        monkeypatch.delenv(name, raising=False)


def _binary(tmp_path: Path, body: str, *, ready: bool = True) -> Path:
    path = tmp_path / "hireex-apple-foundation"
    status = {"version": 1, "available": ready}
    if not ready:
        status["reason"] = "intelligence_disabled"
    path.write_text(
        "#!/usr/bin/env python3\nimport json, sys\n"
        "if '--check' in sys.argv:\n"
        f"    print({json.dumps(status)!r})\n    sys.exit(0)\n" + body,
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _reply(content: str, **overrides: Any) -> dict[str, Any]:
    return {"version": 1, "content": content, "finish_reason": "stop", **overrides}


def _request(**overrides: Any) -> ModelRequest:
    return ModelRequest(
        messages=[
            ModelMessage(role="system", content="Return a job fit assessment as JSON."),
            ModelMessage(role="user", content="Synthetic Python job and profile."),
        ],
        **{"model": DEFAULT_APPLE_LOCAL_MODEL, "json_object_mode": True, **overrides},
    )


async def test_generic_score_payload_and_generation_options_use_versioned_stdin(
    tmp_path: Path,
) -> None:
    capture = tmp_path / "captured.json"
    score = {"dimensions": {"skills": 8}, "reasoning": "Python is listed."}
    binary = _binary(
        tmp_path,
        f"open({str(capture)!r}, 'w').write(sys.stdin.read())\n"
        f"print({json.dumps(_reply(json.dumps(score)))!r})\n",
    )
    result = await AppleLocalModelClient(binary).complete(
        _request(max_output_tokens=700, temperature=0.2)
    )
    sent = json.loads(capture.read_text())
    assert sent == {
        "version": 1,
        "messages": [message.model_dump() for message in _request().messages],
        "temperature": 0.2,
        "max_output_tokens": 700,
        "json_object_mode": True,
    }
    assert json.loads(result.content) == score
    assert result.model == DEFAULT_APPLE_LOCAL_MODEL
    assert result.usage.measured is False
    assert result.usage.total_tokens is None


async def test_unknown_native_stop_reason_is_not_fabricated(tmp_path: Path) -> None:
    binary = _binary(tmp_path, f"print({json.dumps(_reply('ok', finish_reason='unknown'))!r})\n")
    result = await AppleLocalModelClient(binary).complete(_request(json_object_mode=False))
    assert result.content == "ok"
    assert result.finish_reason is None


async def test_shared_temperature_is_mapped_to_apples_supported_range(tmp_path: Path) -> None:
    capture = tmp_path / "request.json"
    binary = _binary(
        tmp_path,
        f"open({str(capture)!r}, 'w').write(sys.stdin.read())\n"
        f"print({json.dumps(_reply('{}'))!r})\n",
    )
    await AppleLocalModelClient(binary).complete(_request(temperature=2.0))
    assert json.loads(capture.read_text())["temperature"] == 1.0


@pytest.mark.parametrize("content", ["not json", "[]", "{} trailing", '{"fit":', '{"fit":NaN}'])
async def test_invalid_json_mode_output_fails(tmp_path: Path, content: str) -> None:
    binary = _binary(tmp_path, f"print({json.dumps(_reply(content))!r})\n")
    with pytest.raises(ModelResponseError, match="JSON object"):
        await AppleLocalModelClient(binary).complete(_request())


@pytest.mark.parametrize(
    "response",
    [
        {"full_name": "old extraction-only protocol"},
        _reply("{}", version=2),
        _reply("{}", finish_reason="length"),
        _reply(""),
        {"version": 1, "error": {"unexpected": "shape"}},
    ],
)
async def test_incompatible_truncated_empty_and_malformed_replies_fail(
    tmp_path: Path, response: dict[str, Any]
) -> None:
    binary = _binary(tmp_path, f"print({json.dumps(response)!r})\n")
    with pytest.raises(ModelResponseError):
        await AppleLocalModelClient(binary).complete(_request())


async def test_apple_model_name_cannot_silently_be_a_deepseek_model(tmp_path: Path) -> None:
    marker = tmp_path / "called"
    binary = _binary(tmp_path, f"open({str(marker)!r}, 'w').write('called')\n")
    with pytest.raises(ModelConfigurationError, match="system model"):
        await AppleLocalModelClient(binary).complete(_request(model="deepseek/example"))
    assert not marker.exists()


async def test_readiness_checks_the_model_without_generating(tmp_path: Path) -> None:
    marker = tmp_path / "generated"
    binary = _binary(tmp_path, f"open({str(marker)!r}, 'w').write('called')\n", ready=False)
    availability = await AppleLocalModelClient.availability(binary=binary)
    assert availability.model_dump() == {"available": False, "reason": "intelligence_disabled"}
    assert not marker.exists()


async def test_missing_binary_is_a_readiness_result(tmp_path: Path) -> None:
    status = await AppleLocalModelClient.availability(binary=tmp_path / "absent")
    assert status.model_dump() == {"available": False, "reason": "binary_missing"}


async def test_native_subprocess_is_reaped_on_timeout(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    binary = _binary(
        tmp_path,
        f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(30)\n",
    )
    with pytest.raises(ModelUnavailable, match="timed out"):
        await AppleLocalModelClient(binary, timeout=0.15).complete(_request())
    pid = int(pid_file.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


async def test_native_subprocess_is_reaped_on_request_cancellation(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    binary = _binary(
        tmp_path,
        f"import os, time\nopen({str(pid_file)!r}, 'w').write(str(os.getpid()))\ntime.sleep(30)\n",
    )
    task = asyncio.create_task(AppleLocalModelClient(binary).complete(_request()))
    for _ in range(100):
        if pid_file.exists():
            break
        await asyncio.sleep(0.01)
    assert pid_file.exists()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


async def test_http_companion_pins_the_validated_address_and_uses_server_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"version": 1, "available": True})
        assert json.loads(request.content)["json_object_mode"] is True
        return httpx.Response(200, json=_reply('{"fit":80}'))

    monkeypatch.setenv(APPLE_LOCAL_URL_ENV, "http://mac.internal:11435")
    monkeypatch.setenv(APPLE_LOCAL_TOKEN_ENV, "synthetic-companion-token")
    transport = httpx.MockTransport(handler)
    resolver = lambda host, port: ["192.168.10.20"]  # noqa: E731
    status = await AppleLocalModelClient.availability(transport=transport, resolver=resolver)
    result = await AppleLocalModelClient(transport=transport, resolver=resolver).complete(
        _request()
    )
    assert status.available is True
    assert json.loads(result.content) == {"fit": 80}
    assert len(seen) == 2
    for request in seen:
        assert request.url.host == "192.168.10.20"
        assert request.headers["host"] == "mac.internal:11435"
        assert request.headers["authorization"] == "Bearer synthetic-companion-token"


async def test_http_unauthorized_and_error_bodies_are_not_reflected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(APPLE_LOCAL_URL_ENV, "http://127.0.0.1:11435")
    transport = httpx.MockTransport(lambda request: httpx.Response(401, text="PRIVATE PROMPT"))
    status = await AppleLocalModelClient.availability(transport=transport)
    assert status.model_dump() == {"available": False, "reason": "bridge_unauthorized"}
    with pytest.raises(ModelUnavailable) as error:
        await AppleLocalModelClient(transport=transport).complete(_request())
    assert "PRIVATE PROMPT" not in str(error.value)


async def test_http_redirect_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(APPLE_LOCAL_URL_ENV, "http://127.0.0.1:11435")
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(307, headers={"location": "/other"})

    with pytest.raises(ModelUnavailable):
        await AppleLocalModelClient(transport=httpx.MockTransport(handler)).complete(_request())
    assert seen == ["http://127.0.0.1:11435/complete"]


async def test_companion_checks_auth_and_runs_native_protocol_even_with_client_url_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binary = _binary(tmp_path, f"print({json.dumps(_reply('{"fit":80}'))!r})\n")
    monkeypatch.setenv(APPLE_LOCAL_URL_ENV, "http://127.0.0.1:11435")
    token = "test-only-companion-token-32-chars"
    app = create_bridge_app(binary=binary, token=token)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://mac"
    ) as client:
        assert (await client.get("/health")).status_code == 401
        headers = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/health", headers=headers)).json()["available"] is True
        body = {
            "version": 1,
            "messages": [{"role": "user", "content": "Synthetic request"}],
            "json_object_mode": True,
        }
        response = await client.post("/complete", json=body, headers=headers)
        assert response.status_code == 200
        assert json.loads(response.json()["content"]) == {"fit": 80}
        body["version"] = 2
        assert (await client.post("/complete", json=body, headers=headers)).status_code == 422


def test_non_loopback_companion_requires_an_explicit_long_token() -> None:
    validate_listener("127.0.0.1", None)
    validate_listener("::1", None)
    with pytest.raises(ValueError, match="32"):
        validate_listener("0.0.0.0", None)
    with pytest.raises(ValueError, match="32"):
        validate_listener("192.168.10.20", "short")
    validate_listener("0.0.0.0", "a" * 32)


async def test_apple_is_wired_into_the_selected_cv_extraction_chain(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = {"full_name": "Ada Lovelace", "skills": ["Python"]}
    binary = _binary(tmp_path, f"print({json.dumps(_reply(json.dumps(profile)))!r})\n")
    monkeypatch.setenv(APPLE_LOCAL_BIN_ENV, str(binary))
    user_id = uuid4()
    store = LlmSettingsStore(tmp_path / "users")
    store.write(user_id, LlmSettingsPatch(provider="apple_local"))
    selected = build_selected_extractor(
        user_id, data_dir=tmp_path / "users", local_single_user=True
    )
    assert selected is not None
    assert selected.provider == "apple_local"
    result = await selected.extractor.extract(
        ExtractionRequest(
            text="Ada Lovelace, Python engineer", provider=selected.provider, model=selected.model
        )
    )
    assert result["full_name"] == "Ada Lovelace"
    assert result["skills"] == ["Python"]
    denied = build_selected_extractor(user_id, data_dir=tmp_path / "users", local_single_user=False)
    assert denied is not None
    with pytest.raises(ExtractionUnavailable):
        await denied.extractor.extract(
            ExtractionRequest(text="Synthetic CV", provider=denied.provider, model=denied.model)
        )


async def test_scoring_factory_uses_the_configured_companion_only_in_local_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(APPLE_LOCAL_URL_ENV, "http://127.0.0.1:11435")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=_reply('{"fit":80}')))
    settings = LlmStoredSettings(provider="apple_local", model=DEFAULT_APPLE_LOCAL_MODEL)
    client = build_client(settings, local_single_user=True, transport=transport)
    assert json.loads((await client.complete(_request())).content) == {"fit": 80}
    with pytest.raises(MissingScoreModel):
        build_client(settings, local_single_user=False, transport=transport)
