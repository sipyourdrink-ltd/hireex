"""Focused fake-transport tests for the explicit custom providers.

No live or paid calls: every client is constructed with a synthetic
``httpx`` transport injected by the test, so no network is ever touched.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

import domain.llm as llm
from domain.llm import (
    AnthropicCompatibleClient,
    LlmSettingsPatch,
    LlmSettingsStore,
    LlmStoredSettings,
    ModelConfigurationError,
    ModelMessage,
    ModelRequest,
    ModelResponseError,
    ModelUnavailable,
    OpenAiCompatibleClient,
    build_configured_client,
    model_configuration_fingerprint,
    model_configuration_verified,
    validate_custom_base_url,
)

OPENAI_KEY = "custom-openai-key-synthetic"
ANTHROPIC_KEY = "custom-anthropic-key-synthetic"
RESOLVER_CALLS: list[tuple[str, int]] = []


def _public_resolver(host: str, port: int) -> Sequence[str]:
    RESOLVER_CALLS.append((host, port))
    return ["8.8.8.8"]


def _loopback_resolver(host: str, port: int) -> Sequence[str]:
    RESOLVER_CALLS.append((host, port))
    return ["127.0.0.1"]


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, responder: Callable[[httpx.Request, dict[str, Any]], httpx.Response]):
        self.responder = responder
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raw = await request.aread()
        body = json.loads(raw or b"{}")
        self.requests.append(request)
        self.bodies.append(body)
        return self.responder(request, body)

    @property
    def calls(self) -> int:
        return len(self.requests)


def _openai_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": "custom-model-1",
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "hello"},
            }
        ],
        "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
    }
    payload.update(overrides)
    return payload


def _anthropic_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "msg_synthetic",
        "type": "message",
        "role": "assistant",
        "model": "custom-model-1",
        "content": [{"type": "text", "text": "hello"}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 8, "output_tokens": 4},
    }
    payload.update(overrides)
    return payload


def _responder(status: int, payload: dict[str, Any]):
    def respond(request: httpx.Request, _body: dict[str, Any]) -> httpx.Response:
        return httpx.Response(status, json=payload, request=request)

    return respond


def _request(**overrides: Any) -> ModelRequest:
    values: dict[str, Any] = {
        "messages": [ModelMessage(role="user", content="Say hello")],
        "model": "custom-model-1",
    }
    values.update(overrides)
    return ModelRequest(**values)


async def test_openai_client_posts_chat_completions_with_bearer() -> None:
    transport = RecordingTransport(_responder(200, _openai_payload()))
    client = OpenAiCompatibleClient(
        OPENAI_KEY, "https://api.example.com", transport=transport, resolver=_public_resolver
    )

    result = await client.complete(_request())

    assert transport.calls == 1
    sent = transport.requests[0]
    assert sent.method == "POST"
    assert sent.url == httpx.URL("https://8.8.8.8:443/chat/completions")
    assert sent.headers["authorization"] == f"Bearer {OPENAI_KEY}"
    body = transport.bodies[0]
    assert body["model"] == "custom-model-1"
    assert body["messages"] == [{"role": "user", "content": "Say hello"}]
    assert body["stream"] is False
    assert body["max_tokens"] == 1024

    assert result.provider == "openai_compatible"
    assert result.content == "hello"
    assert result.usage.prompt_tokens == 9
    assert result.usage.completion_tokens == 3
    assert result.usage.total_tokens == 12
    assert result.usage.measured is True
    assert result.endpoint == "https://api.example.com/chat/completions"


async def test_openai_client_does_not_duplicate_v1_prefix() -> None:
    transport = RecordingTransport(_responder(200, _openai_payload()))
    client = OpenAiCompatibleClient(
        OPENAI_KEY, "https://api.example.com/v1", transport=transport, resolver=_public_resolver
    )

    await client.complete(_request())

    assert str(transport.requests[0].url.path) == "/v1/chat/completions"
    assert "/v1/v1/" not in str(transport.requests[0].url)


async def test_openai_client_never_substitutes_a_model() -> None:
    transport = RecordingTransport(_responder(200, _openai_payload()))
    client = OpenAiCompatibleClient(
        OPENAI_KEY,
        "https://api.example.com",
        model="fallback-model",
        transport=transport,
        resolver=_public_resolver,
    )

    await client.complete(_request(model="exact-model-2"))

    assert transport.bodies[0]["model"] == "exact-model-2"
    assert transport.bodies[0]["model"] != "fallback-model"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"choices": []},
        {"choices": [{"message": {"content": ""}, "finish_reason": "stop"}]},
        {"choices": [{"message": {"content": "partial"}, "finish_reason": "length"}]},
        {"error": {"message": "upstream refused"}},
        {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": "bad"},
    ],
)
async def test_openai_client_rejects_invalid_or_truncated_responses(
    payload: dict[str, Any],
) -> None:
    transport = RecordingTransport(_responder(200, payload))
    client = OpenAiCompatibleClient(
        OPENAI_KEY, "https://api.example.com", transport=transport, resolver=_public_resolver
    )

    with pytest.raises(ModelResponseError):
        await client.complete(_request())


async def test_anthropic_client_posts_messages_with_api_key_header() -> None:
    transport = RecordingTransport(_responder(200, _anthropic_payload()))
    client = AnthropicCompatibleClient(
        ANTHROPIC_KEY,
        "https://api.example.com/v1",
        transport=transport,
        resolver=_public_resolver,
    )

    result = await client.complete(
        _request(
            messages=[
                ModelMessage(role="system", content="Be brief."),
                ModelMessage(role="user", content="Say hello"),
            ],
            max_output_tokens=256,
        )
    )

    assert transport.calls == 1
    sent = transport.requests[0]
    assert sent.method == "POST"
    assert sent.url == httpx.URL("https://8.8.8.8:443/v1/messages")
    assert sent.headers["x-api-key"] == ANTHROPIC_KEY
    assert sent.headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in sent.headers
    body = transport.bodies[0]
    assert body["model"] == "custom-model-1"
    assert body["max_tokens"] == 256
    assert body["system"] == "Be brief."
    assert body["messages"] == [{"role": "user", "content": "Say hello"}]

    assert result.provider == "anthropic_compatible"
    assert result.content == "hello"
    assert result.usage.prompt_tokens == 8
    assert result.usage.completion_tokens == 4
    assert result.usage.total_tokens == 12
    assert result.usage.measured is True
    assert result.finish_reason == "end_turn"


def _anthropic_settings(base_url: str) -> LlmStoredSettings:
    return LlmStoredSettings(
        provider="anthropic_compatible",
        model="synthetic-model",
        custom_base_url=base_url,
        api_key=ANTHROPIC_KEY,
        api_key_scope=f"anthropic_compatible:{validate_custom_base_url(base_url)}",
    )


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.anthropic.com",
        "https://api.anthropic.com/v1",
        "https://API.ANTHROPIC.COM:443/v1/",
    ],
)
async def test_official_anthropic_uses_current_wire_without_sampling(base_url: str) -> None:
    transport = RecordingTransport(_responder(200, _anthropic_payload()))
    client = build_configured_client(
        _anthropic_settings(base_url),
        local_single_user=False,
        transport=transport,
        resolver=_public_resolver,
    )
    try:
        result = await client.complete(
            _request(
                messages=[
                    ModelMessage(role="system", content="Be brief."),
                    ModelMessage(role="user", content="Say hello"),
                ],
                temperature=0.7,
                max_output_tokens=256,
            )
        )
    finally:
        await client.aclose()

    assert transport.calls == 1
    sent = transport.requests[0]
    assert sent.method == "POST"
    assert sent.url == httpx.URL("https://8.8.8.8:443/v1/messages")
    assert sent.headers["host"] == "api.anthropic.com"
    assert sent.extensions["sni_hostname"] == "api.anthropic.com"
    assert sent.headers["x-api-key"] == ANTHROPIC_KEY
    assert sent.headers["anthropic-version"] == "2026-10-21"
    assert transport.bodies[0] == {
        "model": "custom-model-1",
        "max_tokens": 256,
        "stream": False,
        "system": "Be brief.",
        "messages": [{"role": "user", "content": "Say hello"}],
    }
    assert result.content == "hello"
    assert result.usage.total_tokens == 12
    assert result.usage.measured is True


@pytest.mark.parametrize(
    "base_url", ["https://api.example.com/v1", "https://api.anthropic.com:8443/v1"]
)
async def test_custom_anthropic_endpoint_keeps_legacy_wire(base_url: str) -> None:
    transport = RecordingTransport(_responder(200, _anthropic_payload()))
    client = build_configured_client(
        _anthropic_settings(base_url),
        local_single_user=False,
        transport=transport,
        resolver=_public_resolver,
    )
    try:
        await client.complete(_request(temperature=0.7))
    finally:
        await client.aclose()

    assert transport.calls == 1
    assert transport.requests[0].headers["anthropic-version"] == "2023-06-01"
    assert transport.bodies[0]["temperature"] == 0.7


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
async def test_first_party_refusal_or_truncation_never_returns_a_model_result(
    stop_reason: str,
) -> None:
    transport = RecordingTransport(_responder(200, _anthropic_payload(stop_reason=stop_reason)))
    client = build_configured_client(
        _anthropic_settings("https://api.anthropic.com"),
        local_single_user=False,
        transport=transport,
        resolver=_public_resolver,
    )
    try:
        with pytest.raises(ModelResponseError):
            await client.complete(_request())
    finally:
        await client.aclose()
    assert transport.calls == 1


@pytest.mark.parametrize(
    "base_url,previous_fingerprint,changed",
    [
        (
            "https://api.anthropic.com",
            "f383c3a96b69a746ad2cf0393134cc09f9536d245c270a3c60138808eeec0cc6",
            True,
        ),
        (
            "https://api.anthropic.com/v1",
            "49cd34a0ed96e1b0f7563303c04f948635bb533f7ce150827d8efef834a96ea0",
            True,
        ),
        (
            "https://api.example.com/v1",
            "bf2fb1de1256044798953f9463c0be1004f824b7dc10092e427f8ab1b9369512",
            False,
        ),
        (
            "https://api.anthropic.com:8443/v1",
            "7891190b143fe6f4addb2e4a936d9add6f68c026d1a0fcc85a8a797c7cf11e75",
            False,
        ),
    ],
)
def test_anthropic_wire_fingerprints_invalidate_only_changed_requests(
    base_url: str, previous_fingerprint: str, changed: bool
) -> None:
    # Captured from the pre-migration implementation with these synthetic settings.
    settings = _anthropic_settings(base_url).model_copy(
        update={"verified_fingerprint": previous_fingerprint}
    )
    current = model_configuration_fingerprint(settings)
    assert (current != previous_fingerprint) is changed
    assert model_configuration_verified(settings) is not changed
    assert model_configuration_verified(
        settings.model_copy(update={"verified_fingerprint": current})
    )


def test_configuration_fingerprint_binds_first_party_wire_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    official = _anthropic_settings("https://api.anthropic.com")
    custom = _anthropic_settings("https://api.example.com/v1")
    before_official = model_configuration_fingerprint(official)
    before_custom = model_configuration_fingerprint(custom)

    monkeypatch.setattr(llm, "_ANTHROPIC_MESSAGES_VERSION", "2099-01-01")

    assert model_configuration_fingerprint(official) != before_official
    assert model_configuration_fingerprint(custom) == before_custom


async def test_anthropic_client_reads_text_blocks_and_no_fake_scores() -> None:
    payload = _anthropic_payload(
        content=[
            {"type": "text", "text": "hel"},
            {"type": "text", "text": "lo"},
        ]
    )
    transport = RecordingTransport(_responder(200, payload))
    client = AnthropicCompatibleClient(
        ANTHROPIC_KEY, "https://api.example.com", transport=transport, resolver=_public_resolver
    )

    result = await client.complete(_request())

    assert result.content == "hello"
    assert transport.requests[0].url.path == "/v1/messages"
    assert result.usage.cost_usd is None


@pytest.mark.parametrize(
    "payload",
    [
        {"type": "error", "error": {"type": "invalid_request_error", "message": "nope"}},
        {"content": [], "stop_reason": "end_turn"},
        {"content": [{"type": "text", "text": "hi"}], "stop_reason": "max_tokens"},
        {"content": [{"type": "tool_use", "name": "unsupported"}], "stop_reason": "end_turn"},
        {"content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn", "usage": 42},
    ],
)
async def test_anthropic_client_rejects_error_empty_truncated_or_bad_usage(
    payload: dict[str, Any],
) -> None:
    transport = RecordingTransport(_responder(200, payload))
    client = AnthropicCompatibleClient(
        ANTHROPIC_KEY, "https://api.example.com", transport=transport, resolver=_public_resolver
    )

    with pytest.raises(ModelResponseError):
        await client.complete(_request())


@pytest.mark.parametrize(
    "base_url",
    [
        "https://user:pass@api.example.com",
        "https://api.example.com?next=1",
        "https://api.example.com#fragment",
        "ftp://api.example.com",
        "https://api.example.com/extra",
        "https://api.example.com/v2",
    ],
)
def test_custom_base_url_rejects_credentials_query_fragment_and_subpaths(base_url: str) -> None:
    with pytest.raises(ModelConfigurationError):
        validate_custom_base_url(base_url, resolver=_public_resolver)


def test_custom_base_url_requires_https_for_remote_hosts() -> None:
    with pytest.raises(ModelConfigurationError):
        OpenAiCompatibleClient(OPENAI_KEY, "http://api.example.com", resolver=_public_resolver)

    # The same shape is accepted over HTTPS.
    assert (
        validate_custom_base_url("https://api.example.com/v1", resolver=_public_resolver)
        == "https://api.example.com/v1"
    )


def test_custom_base_url_allows_http_on_loopback() -> None:
    assert (
        validate_custom_base_url("http://127.0.0.1:8000/v1", resolver=_loopback_resolver)
        == "http://127.0.0.1:8000/v1"
    )
    assert (
        validate_custom_base_url("http://ollama.lan:8000", resolver=_loopback_resolver)
        == "http://ollama.lan:8000"
    )


async def test_custom_client_refuses_http_to_public_on_request() -> None:
    transport = RecordingTransport(_responder(200, _openai_payload()))
    with pytest.raises(ModelConfigurationError):
        OpenAiCompatibleClient(
            OPENAI_KEY,
            "http://api.example.com",
            transport=transport,
            resolver=_public_resolver,
        )
    assert transport.calls == 0


async def test_custom_client_rejects_dns_rebinding_between_check_and_call() -> None:
    # Construction is shape-only; each request resolves once and pins that
    # validated address. A later public answer is refused before sending.
    seq: list[list[str]] = [["127.0.0.1"], ["8.8.8.8"]]

    def flipping_resolver(_host: str, _port: int) -> Sequence[str]:
        return seq.pop(0)

    transport = RecordingTransport(_responder(200, _openai_payload()))
    client = OpenAiCompatibleClient(
        OPENAI_KEY,
        "http://ollama.lan:8000",
        transport=transport,
        resolver=flipping_resolver,
        allow_private=True,
    )

    await client.complete(_request())
    assert transport.calls == 1

    with pytest.raises(ModelConfigurationError):
        await client.complete(_request())
    assert transport.calls == 1


async def test_custom_client_never_follows_redirects() -> None:
    def redirect(request: httpx.Request, _body: dict[str, Any]) -> httpx.Response:
        return httpx.Response(307, headers={"location": "https://evil.example/"}, request=request)

    transport = RecordingTransport(redirect)
    client = OpenAiCompatibleClient(
        OPENAI_KEY, "https://api.example.com", transport=transport, resolver=_public_resolver
    )

    with pytest.raises(ModelResponseError):
        await client.complete(_request())
    assert transport.calls == 1


async def test_custom_client_timeout_is_unavailable() -> None:
    def timeout(request: httpx.Request, _body: dict[str, Any]) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    transport = RecordingTransport(timeout)
    client = AnthropicCompatibleClient(
        ANTHROPIC_KEY, "https://api.example.com", transport=transport, resolver=_public_resolver
    )

    with pytest.raises(ModelUnavailable):
        await client.complete(_request())


async def test_provider_errors_do_not_leak_keys() -> None:
    transport = RecordingTransport(
        _responder(
            500,
            {
                "error": {
                    "code": "overloaded",
                    "message": f"Bearer {OPENAI_KEY} x-api-key: {ANTHROPIC_KEY}",
                }
            },
        )
    )
    client = OpenAiCompatibleClient(
        OPENAI_KEY, "https://api.example.com", transport=transport, resolver=_public_resolver
    )

    with pytest.raises(ModelResponseError) as excinfo:
        await client.complete(_request())

    detail = str(excinfo.value)
    assert OPENAI_KEY not in detail
    assert ANTHROPIC_KEY not in detail
    assert detail == "model endpoint returned status 500"


def test_settings_store_round_trips_custom_provider(tmp_path: Path) -> None:
    store = LlmSettingsStore(tmp_path / "users")
    user_id = uuid4()

    stored = store.write(
        user_id,
        LlmSettingsPatch(
            provider="openai_compatible",
            model="custom-model-1",
            custom_base_url="https://api.example.com/v1",
            api_key=OPENAI_KEY,
        ),
    )
    assert stored.provider == "openai_compatible"
    assert stored.custom_base_url == "https://api.example.com/v1"
    assert stored.api_key == OPENAI_KEY
    assert OPENAI_KEY not in repr(stored)

    view = store.view(user_id)
    assert view.custom_base_url == "https://api.example.com/v1"
    assert view.api_key_configured is True
    assert OPENAI_KEY not in view.model_dump_json()
    assert "custom_base_url" in view.model_dump()


def test_settings_store_requires_base_model_and_key_for_custom(tmp_path: Path) -> None:
    store = LlmSettingsStore(tmp_path / "users")
    user_id = uuid4()

    with pytest.raises(ModelConfigurationError):
        store.write(user_id, LlmSettingsPatch(provider="anthropic_compatible"))

    store.write(
        user_id,
        LlmSettingsPatch(
            provider="anthropic_compatible",
            model="custom-model-1",
            custom_base_url="https://api.example.com",
            api_key=ANTHROPIC_KEY,
        ),
    )
    # Clearing the key then leaves the provider unusable without a new key.
    store.write(user_id, LlmSettingsPatch(api_key=""))
    assert store.read(user_id).api_key is None


def test_custom_provider_preserves_own_key_defaults(tmp_path: Path) -> None:
    store = LlmSettingsStore(tmp_path / "users")
    user_id = uuid4()
    store.write(
        user_id,
        LlmSettingsPatch(provider="own_key", api_key=OPENAI_KEY),
    )
    stored = store.read(user_id)
    assert stored.provider == "own_key"
    assert stored.custom_base_url is None
    assert stored.local_base_url is None


def test_timeouts_are_bounded_for_custom_clients() -> None:
    for timeout in (0, -1, 10_000, float("nan")):
        with pytest.raises(ValueError):
            OpenAiCompatibleClient(
                OPENAI_KEY,
                "https://api.example.com",
                transport=RecordingTransport(_responder(200, _openai_payload())),
                resolver=_public_resolver,
                timeout=timeout,
            )
        with pytest.raises(ValueError):
            AnthropicCompatibleClient(
                ANTHROPIC_KEY,
                "https://api.example.com",
                transport=RecordingTransport(_responder(200, _anthropic_payload())),
                resolver=_public_resolver,
                timeout=timeout,
            )
