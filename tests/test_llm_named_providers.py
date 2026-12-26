"""Named provider acceptance with synthetic DNS/HTTP only; no model or paid calls."""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from app.services.scoring import build_client, score_posting
from domain import llm
from domain.extract import build_selected_extractor
from domain.llm import (
    CloudflareWorkersAiClient,
    HuggingFaceClient,
    LlmSettingsPatch,
    LlmSettingsStore,
    ModelConfigurationError,
    ModelMessage,
    ModelRequest,
    ModelResponseError,
    ModelUnavailable,
    OpenAiCompatibleClient,
    build_configured_client,
    configured_api_key,
)
from domain.onboarding import RemoteCvConsent
from domain.profile import CandidateProfile
from domain.scoring import MalformedScoreOutput
from test_llm_local_options import application

HF_MODEL = "deepseek-ai/DeepSeek-V4.1-Flash:novita"
CF_MODEL = "@cf/meta/llama-3.1-8b-instruct"
ACCOUNT = "a" * 32
TOKEN = "synthetic-provider-token"
PUBLIC_IP = "8.8.8.8"


def public_dns(_host, _port):
    return [PUBLIC_IP]


def reply(**overrides):
    result = {
        "model": "upstream-alias-must-not-replace-selection",
        "choices": [{"message": {"content": '{"fit":1}'}, "finish_reason": "stop"}],
    }
    result.update(overrides)
    return result


def request(**overrides):
    values = {
        "messages": [ModelMessage(role="user", content="Return JSON")],
        "json_object_mode": True,
        "max_output_tokens": 128,
    }
    values.update(overrides)
    return ModelRequest(**values)


def client_for(provider, transport, *, resolver=public_dns, timeout=60.0):
    if provider == "huggingface":
        return HuggingFaceClient(
            TOKEN, model=HF_MODEL, transport=transport, resolver=resolver, timeout=timeout
        )
    return CloudflareWorkersAiClient(
        TOKEN, ACCOUNT, model=CF_MODEL, transport=transport, resolver=resolver, timeout=timeout
    )


@pytest.mark.parametrize("provider", ["huggingface", "cloudflare_workers_ai"])
async def test_named_chat_pins_destination_and_preserves_exact_selection(provider):
    sent = []

    def respond(outgoing):
        sent.append(outgoing)
        return httpx.Response(200, json=reply())

    client = client_for(provider, httpx.MockTransport(respond))
    result = await client.complete(request())
    assert len(sent) == 1
    outgoing = sent[0]
    model = HF_MODEL if provider == "huggingface" else CF_MODEL
    host = "router.huggingface.co" if provider == "huggingface" else "api.cloudflare.com"
    path = (
        "/v1/chat/completions"
        if provider == "huggingface"
        else f"/client/v4/accounts/{ACCOUNT}/ai/v1/chat/completions"
    )
    assert outgoing.url == httpx.URL(f"https://{PUBLIC_IP}{path}")
    assert outgoing.headers["host"] == host
    assert outgoing.extensions["sni_hostname"] == host
    assert outgoing.headers["authorization"] == f"Bearer {TOKEN}"
    assert outgoing.headers["accept-encoding"] == "identity"
    assert "x-api-key" not in outgoing.headers
    body = json.loads(outgoing.content)
    assert body == {
        "model": model,
        "messages": [{"role": "user", "content": "Return JSON"}],
        "stream": False,
        "temperature": 0.0,
        "max_tokens": 128,
        "response_format": {"type": "json_object"},
    }
    assert result.provider == provider
    assert result.model == model
    assert result.endpoint == f"https://{host}{path}"
    assert result.usage.prompt_tokens is None
    assert result.usage.completion_tokens is None
    assert result.usage.cost_usd is None
    assert result.usage.measured is False


@pytest.mark.parametrize(
    "model",
    [
        "org/model",
        "org/model:auto",
        "org/model:fastest",
        "org/model:cheapest",
        "org/model:preferred",
        "org/model:unknown-upstream",
    ],
)
async def test_hf_unpinned_or_routing_policy_has_zero_calls(model):
    sent = []
    client = client_for("huggingface", httpx.MockTransport(lambda r: sent.append(r)))
    with pytest.raises(ModelConfigurationError, match="named provider"):
        await client.complete(request(model=model))
    assert sent == []


async def test_generic_hf_endpoint_cannot_bypass_named_upstream_policy():
    client = OpenAiCompatibleClient(
        TOKEN,
        "https://router.huggingface.co/v1",
        model="org/model:fastest",
        transport=httpx.MockTransport(lambda r: pytest.fail("must not send")),
        resolver=public_dns,
    )
    with pytest.raises(ModelConfigurationError, match="named provider"):
        await client.complete(request())


@pytest.mark.parametrize("provider", ["huggingface", "cloudflare_workers_ai"])
@pytest.mark.parametrize("status", [401, 403, 429, 500, 503, 307])
async def test_provider_failures_are_one_attempt_and_content_free(provider, status):
    sent = []

    def respond(outgoing):
        sent.append(outgoing)
        return httpx.Response(
            status,
            json={"error": {"message": f"{TOKEN} SYNTHETIC-CV"}},
            headers={"location": "https://other.example"},
        )

    client = client_for(provider, httpx.MockTransport(respond))
    with pytest.raises(ModelResponseError) as error:
        await client.complete(request())
    assert TOKEN not in str(error.value)
    assert "SYNTHETIC-CV" not in str(error.value)
    assert len(sent) == 1


@pytest.mark.parametrize(
    "bad",
    [
        "127.0.0.1",
        "::1",
        "169.254.169.254",
        "fd00:ec2::254",
        "100.100.100.200",
        "::ffff:169.254.169.254",
        "fe80::1",
        "0.0.0.0",
        "::",
        "224.0.0.1",
        "240.0.0.1",
    ],
)
async def test_named_provider_rejects_mixed_public_and_disallowed_dns(bad):
    sent = []
    client = client_for(
        "huggingface",
        httpx.MockTransport(lambda r: sent.append(r)),
        resolver=lambda h, p: [PUBLIC_IP, bad],
    )
    with pytest.raises(ModelConfigurationError):
        await client.complete(request())
    assert sent == []


async def test_rebinding_after_a_valid_request_is_refused():
    answers = [[PUBLIC_IP], ["169.254.169.254"]]
    sent = []

    def respond(outgoing):
        sent.append(outgoing)
        return httpx.Response(200, json=reply())

    client = client_for(
        "huggingface", httpx.MockTransport(respond), resolver=lambda h, p: answers.pop(0)
    )
    await client.complete(request())
    with pytest.raises(ModelConfigurationError):
        await client.complete(request())
    assert len(sent) == 1
    assert sent[0].url.host == PUBLIC_IP


@pytest.mark.parametrize("addresses", [["127.0.0.1", "::1"], ["::1", "127.0.0.1"]])
async def test_explicit_local_custom_endpoint_supports_dualstack(addresses):
    sent = []

    def respond(outgoing):
        sent.append(outgoing)
        return httpx.Response(200, json=reply())

    client = OpenAiCompatibleClient(
        TOKEN,
        "http://localhost:8000/v1",
        model="custom",
        allow_private=True,
        resolver=lambda h, p: addresses,
        transport=httpx.MockTransport(respond),
    )
    await client.complete(request())
    assert sent[0].url.host == addresses[0]
    assert sent[0].headers["host"] == "localhost:8000"


@pytest.mark.parametrize("provider", ["huggingface", "cloudflare_workers_ai"])
async def test_unsupported_reasoning_has_zero_calls(provider):
    client = client_for(provider, httpx.MockTransport(lambda r: pytest.fail("must not send")))
    with pytest.raises(ModelConfigurationError, match="reasoning"):
        await client.complete(request(reasoning="high"))


async def test_unknown_workers_ai_json_capability_has_zero_calls():
    client = client_for(
        "cloudflare_workers_ai", httpx.MockTransport(lambda r: pytest.fail("must not send"))
    )
    with pytest.raises(ModelConfigurationError, match="JSON mode"):
        await client.complete(request(model="@cf/example/unknown"))


@pytest.mark.parametrize(
    "payload",
    [
        {"error": {"message": TOKEN + " SYNTHETIC-CV"}},
        {"choices": [{"message": {"content": "text", "refusal": "no"}, "finish_reason": "stop"}]},
        {
            "choices": [
                {
                    "message": {"content": "text", "tool_calls": [{"id": "tool"}]},
                    "finish_reason": "stop",
                }
            ]
        },
        {"choices": [{"message": {"content": "partial"}, "finish_reason": "length"}]},
        {
            "choices": [{"message": {"content": "text"}, "finish_reason": "stop"}],
            "usage": "invalid",
        },
        {"choices": [{"message": {"content": "not JSON"}, "finish_reason": "stop"}]},
    ],
)
async def test_refusal_malformed_and_unsupported_output_are_errors(payload):
    client = client_for(
        "huggingface", httpx.MockTransport(lambda r: httpx.Response(200, json=payload))
    )
    with pytest.raises(ModelResponseError) as error:
        await client.complete(request())
    assert TOKEN not in str(error.value)
    assert "SYNTHETIC-CV" not in str(error.value)


class BodyStream(httpx.AsyncByteStream):
    def __init__(self, chunks, *, stall=False):
        self.chunks = chunks
        self.stall = stall
        self.closed = False
        self.started = asyncio.Event()
        self.read_count = 0

    async def __aiter__(self):
        self.started.set()
        if self.stall:
            await asyncio.Event().wait()
        for chunk in self.chunks:
            self.read_count += 1
            yield chunk

    async def aclose(self):
        self.closed = True


async def test_response_limit_stops_stream_and_closes_resources(monkeypatch):
    monkeypatch.setattr(llm, "MAX_RESPONSE_BYTES", 100_000)
    stream = BodyStream([b"a" * 65_536] * 8)
    client = client_for(
        "huggingface", httpx.MockTransport(lambda r: httpx.Response(200, stream=stream))
    )
    with pytest.raises(ModelResponseError, match="too large"):
        await client.complete(request())
    assert stream.closed
    assert stream.read_count < 8


async def test_total_deadline_closes_a_stalled_response():
    stream = BodyStream([], stall=True)
    client = client_for(
        "huggingface",
        httpx.MockTransport(lambda r: httpx.Response(200, stream=stream)),
        timeout=0.05,
    )
    with pytest.raises(ModelUnavailable, match="timed out"):
        await client.complete(request())
    assert stream.closed


async def test_compressed_response_is_rejected_before_reading_stream():
    stream = BodyStream([b"untrusted-compressed-data"])
    client = client_for(
        "huggingface",
        httpx.MockTransport(
            lambda r: httpx.Response(200, headers={"content-encoding": "gzip"}, stream=stream)
        ),
    )
    with pytest.raises(ModelResponseError, match="unsupported encoding"):
        await client.complete(request())
    assert stream.closed and stream.read_count == 0


async def test_total_deadline_includes_nonblocking_dns():
    release = threading.Event()
    entered = threading.Event()

    def stalled_dns(host, port):
        entered.set()
        release.wait(timeout=1)
        return [PUBLIC_IP]

    client = client_for(
        "huggingface",
        httpx.MockTransport(lambda r: pytest.fail("must not send")),
        resolver=stalled_dns,
        timeout=0.05,
    )
    try:
        with pytest.raises(ModelUnavailable, match="timed out"):
            await client.complete(request())
        assert entered.is_set()
    finally:
        release.set()


async def test_request_client_disables_ambient_proxies_and_redirects(monkeypatch):
    seen = []
    original = httpx.AsyncClient

    def tracked_client(**kwargs):
        seen.append(kwargs)
        return original(**kwargs)

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    monkeypatch.setattr(httpx, "AsyncClient", tracked_client)
    await client_for(
        "huggingface", httpx.MockTransport(lambda r: httpx.Response(200, json=reply()))
    ).complete(request())
    assert len(seen) == 1
    assert seen[0]["trust_env"] is False and seen[0]["follow_redirects"] is False


async def test_cancellation_closes_response_and_propagates():
    stream = BodyStream([], stall=True)
    client = client_for(
        "huggingface", httpx.MockTransport(lambda r: httpx.Response(200, stream=stream))
    )
    task = asyncio.create_task(client.complete(request()))
    await asyncio.wait_for(stream.started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stream.closed


def test_client_configuration_can_be_used_on_two_event_loops():
    loops = []

    def respond(outgoing):
        loops.append(asyncio.get_running_loop())
        return httpx.Response(200, json=reply())

    client = client_for("huggingface", httpx.MockTransport(respond))
    asyncio.run(client.complete(request()))
    asyncio.run(client.complete(request()))
    assert loops[0] is not loops[1]
    assert all(loop.is_closed() for loop in loops)


def test_credentials_are_bound_and_preserved_without_cross_provider_reuse(tmp_path):
    store, user = LlmSettingsStore(tmp_path), uuid4()
    original = store.write(user, LlmSettingsPatch(provider="own_key", api_key="openrouter-key"))
    with pytest.raises(ModelConfigurationError, match="API key"):
        store.write(user, LlmSettingsPatch(provider="huggingface", model=HF_MODEL))
    assert store.read(user) == original
    hf = store.write(user, LlmSettingsPatch(provider="huggingface", model=HF_MODEL, api_key=TOKEN))
    assert configured_api_key(hf) == TOKEN
    assert store.read(user).model == HF_MODEL
    assert TOKEN not in store.view(user).model_dump_json()
    assert "openrouter-key" not in repr(hf)
    cf = store.write(
        user,
        LlmSettingsPatch(
            provider="cloudflare_workers_ai",
            model=CF_MODEL,
            cloudflare_account_id=ACCOUNT,
            api_key="cloudflare-key",
        ),
    )
    assert configured_api_key(cf) == "cloudflare-key"
    with pytest.raises(ModelConfigurationError, match="API key"):
        store.write(user, LlmSettingsPatch(cloudflare_account_id="b" * 32))
    assert store.read(user) == cf
    restored = store.write(user, LlmSettingsPatch(provider="own_key"))
    assert configured_api_key(restored) == "openrouter-key"
    assert restored.model == llm.DEFAULT_OWN_KEY_MODEL
    returned = store.write(user, LlmSettingsPatch(provider="huggingface", model=HF_MODEL))
    assert configured_api_key(returned) == TOKEN


def test_custom_endpoint_change_requires_its_own_credential(tmp_path):
    store, user = LlmSettingsStore(tmp_path), uuid4()
    saved = store.write(
        user,
        LlmSettingsPatch(
            provider="openai_compatible",
            model="exact",
            custom_base_url="https://first.example/v1",
            api_key=TOKEN,
        ),
    )
    with pytest.raises(ModelConfigurationError, match="API key"):
        store.write(user, LlmSettingsPatch(custom_base_url="https://second.example/v1"))
    assert store.read(user) == saved
    cleared = store.write(user, LlmSettingsPatch(api_key=""))
    assert configured_api_key(cleared) is None
    with pytest.raises(ModelConfigurationError, match="API key"):
        build_configured_client(cleared, local_single_user=True)


@pytest.mark.parametrize(
    "provider,model,extra",
    [
        ("huggingface", HF_MODEL, {}),
        ("cloudflare_workers_ai", CF_MODEL, {"cloudflare_account_id": ACCOUNT}),
    ],
)
async def test_api_save_test_catalog_and_cv_use_same_bound_selection(
    tmp_path, provider, model, extra
):
    sent = []

    def respond(outgoing):
        sent.append(outgoing)
        return httpx.Response(200, json=reply())

    app, user = application(tmp_path, httpx.MockTransport(respond), local=False)
    app.state.llm_resolver = public_dns
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as api:
        saved = await api.put(
            "/api/llm/settings",
            json={"provider": provider, "model": model, "api_key": TOKEN, **extra},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["model"] == model
        assert saved.json()["api_key_configured"] is True
        assert TOKEN not in saved.text
        before = await api.get("/api/llm/models")
        selected = next(p for p in before.json()["providers"] if p["id"] == provider)
        assert selected["configured"] and selected["supported"] and not selected["verified"]
        assert selected["supports_json_mode"]
        assert sent == []
        tested = await api.post("/api/llm/test")
        assert tested.status_code == 200, tested.text
        assert tested.json()["provider"] == provider
        assert tested.json()["model"] == model
        after = await api.get("/api/llm/models")
        assert next(p for p in after.json()["providers"] if p["id"] == provider)["verified"]
        assert len(sent) == 1
    selection = build_selected_extractor(
        user.id,
        data_dir=tmp_path,
        local_single_user=False,
        transport=httpx.MockTransport(respond),
        resolver=public_dns,
    )
    assert selection is not None
    assert selection.model == model and selection.provider == provider
    target = selection.consent_target
    assert target is not None
    assert target.cloudflare_account_id == extra.get("cloudflare_account_id")
    assert RemoteCvConsent().consent_error(provider, target) == "remote_cv_consent_required"
    consent = RemoteCvConsent(confirm_remote_cv=True, remote_cv_consent_for=target)
    assert consent.consent_error(provider, target) is None
    assert len(sent) == 1  # Building an extractor never sends a prompt.


@pytest.mark.parametrize(
    "provider,model,extra",
    [
        ("huggingface", HF_MODEL, {}),
        ("cloudflare_workers_ai", CF_MODEL, {"cloudflare_account_id": ACCOUNT}),
        ("openai_compatible", "exact-model", {"custom_base_url": "https://custom.example/v1"}),
        ("anthropic_compatible", "exact-model", {"custom_base_url": "https://custom.example/v1"}),
    ],
)
async def test_scoring_preserves_selected_route_and_rejects_invalid_score_schema(
    tmp_path, provider, model, extra
):
    sent = []

    def respond(outgoing):
        sent.append(outgoing)
        payload = reply()
        if provider == "anthropic_compatible":
            payload = {
                "content": [{"type": "text", "text": '{"fit":1}'}],
                "stop_reason": "end_turn",
            }
        return httpx.Response(200, json=payload)

    user = uuid4()
    settings = LlmSettingsStore(tmp_path).write(
        user, LlmSettingsPatch(provider=provider, model=model, api_key=TOKEN, **extra)
    )
    client = build_client(
        settings,
        local_single_user=False,
        transport=httpx.MockTransport(respond),
        resolver=public_dns,
    )
    posting = SimpleNamespace(
        title="Synthetic job",
        company="Synthetic",
        description="Python",
        location="Remote",
        posted_at=datetime.now(UTC),
        collected_at=datetime.now(UTC),
    )
    session = SimpleNamespace(
        execute=AsyncMock(), get=AsyncMock(side_effect=[None, posting]),
        scalar=AsyncMock(return_value=False),  # No source closure for this synthetic job.
    )
    with pytest.raises(MalformedScoreOutput):
        await score_posting(
            session,
            user_id=user,
            posting_id=uuid4(),
            profile=CandidateProfile(),
            profile_version=1,
            settings=settings,
            client=client,
        )
    assert len(sent) == 1
    assert session.execute.await_count == 1  # Lock only: invalid scores never reach persistence.
    body = json.loads(sent[0].content)
    assert body["model"] == model
    if provider == "anthropic_compatible":
        assert sent[0].url.path == "/v1/messages"
        assert sent[0].headers["x-api-key"] == TOKEN
        assert "response_format" not in body
    else:
        assert body["response_format"] == {"type": "json_object"}
        assert sent[0].headers["authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize("changed", [{"model": "other/model:novita"}, {"api_key": "replacement"}])
def test_changed_configuration_cannot_keep_old_test_verification(tmp_path, changed):
    user, store = uuid4(), LlmSettingsStore(tmp_path)
    tested = store.write(
        user, LlmSettingsPatch(provider="huggingface", model=HF_MODEL, api_key=TOKEN)
    )
    store.mark_verified(user, tested)
    assert llm.model_configuration_verified(store.read(user))
    store.write(user, LlmSettingsPatch(**changed))
    store.mark_verified(user, tested)  # A stale in-flight test must not verify the new selection.
    assert not llm.model_configuration_verified(store.read(user))


def test_legacy_unbound_custom_key_does_not_become_an_openrouter_key(tmp_path):
    user, store = uuid4(), LlmSettingsStore(tmp_path)
    store._atomic_write(
        user,
        {
            "provider": "openai_compatible",
            "model": "exact-model",
            "custom_base_url": "https://old.example/v1",
            "api_key": TOKEN,
        },
    )
    assert configured_api_key(store.read(user)) is None
    with pytest.raises(ModelConfigurationError, match="API key"):
        store.write(user, LlmSettingsPatch(provider="own_key"))


def test_workers_ai_prefix_does_not_exceed_persisted_model_limit():
    model = "@cf/" + "x" * 117
    assert len(model) == 121
    with pytest.raises(ValueError, match="model is malformed"):
        LlmSettingsPatch(provider="cloudflare_workers_ai", model=model)


def test_non_ascii_credentials_fail_safely_before_headers_or_network():
    with pytest.raises(ModelConfigurationError, match="API key is malformed"):
        HuggingFaceClient("synthetic-\u05de\u05e4\u05ea\u05d7", model=HF_MODEL)


@pytest.mark.parametrize(
    "url", ["https://models.github.ai/v1", "https://models.inference.ai.azure.com"]
)
def test_retired_github_endpoint_is_refused_before_dns(url):
    with pytest.raises(ModelConfigurationError, match="retired"):
        OpenAiCompatibleClient(TOKEN, url, resolver=lambda h, p: pytest.fail("no DNS"))
