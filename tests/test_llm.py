from __future__ import annotations

import json
import logging
import stat
from collections.abc import AsyncIterator, Callable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.routes.llm import router as llm_router
from app.services.scoring import build_client
from app.settings_store import UserSettings
from app.tables.identity import User
from domain.llm import (
    DEFAULT_APPLE_LOCAL_MODEL,
    DEFAULT_OWN_KEY_MODEL,
    OPENROUTER_ENDPOINT,
    OWN_KEY_MODEL_ALIAS,
    AppleLocalModelClient,
    LlmSettingsPatch,
    LlmSettingsStore,
    LlmStoredSettings,
    LocalModelClient,
    ModelConfigurationError,
    ModelMessage,
    ModelRequest,
    ModelResponseError,
    ModelUnavailable,
    NoneModelClient,
    OwnKeyClient,
    UnsafeLlmPath,
    validate_local_base_url,
)
from domain.scoring import MissingScoreModel
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_settings import settings_database as settings_database

SECRET_KEY = "sk-or-v1-this-is-a-synthetic-secret-key"
RESOLVER_CALLS: list[tuple[str, int]] = []


class RecordingTransport(httpx.AsyncBaseTransport):
    """A transport that records every request and answers from a callback."""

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


def _local_resolver(host: str, port: int) -> Sequence[str]:
    RESOLVER_CALLS.append((host, port))
    return ["127.0.0.1"]


def _ollama_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": "llama3.2",
        "created_at": "2026-12-08T10:00:00Z",
        "message": {
            "role": "assistant",
            "content": "hello",
            "thinking": "deliberation",
        },
        "done": True,
        "done_reason": "stop",
        "prompt_eval_count": 11,
        "eval_count": 7,
    }
    payload.update(overrides)
    return payload


def _openrouter_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": "gen-synthetic-1",
        "model": DEFAULT_OWN_KEY_MODEL,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": "hello",
                    "reasoning_details": [
                        {"type": "reasoning.text", "text": "think one"},
                        {"type": "reasoning.text", "text": "think two"},
                    ],
                },
            }
        ],
        "usage": {
            "prompt_tokens": 12,
            "completion_tokens": 5,
            "total_tokens": 17,
            "cost": 0.00042,
        },
    }
    payload.update(overrides)
    return payload


def _responder(mapping: dict[str, tuple[int, dict[str, Any]]]):
    def respond(request: httpx.Request, _body: dict[str, Any]) -> httpx.Response:
        path = request.url.path
        if path not in mapping:
            raise AssertionError(f"unexpected outbound request to {request.url}")
        status, payload = mapping[path]
        return httpx.Response(status, json=payload, request=request)

    return respond


def _request(**overrides: Any) -> ModelRequest:
    values: dict[str, Any] = {
        "messages": [ModelMessage(role="user", content="Say hello")],
        "model": "llama3.2",
    }
    values.update(overrides)
    return ModelRequest(**values)


# ---------------------------------------------------------------------------
# Model routing
# ---------------------------------------------------------------------------


async def test_none_model_client_performs_zero_calls() -> None:
    transport = RecordingTransport(_responder({}))
    client = NoneModelClient()

    with pytest.raises(ModelUnavailable):
        await client.complete(_request())

    assert transport.calls == 0


async def test_local_client_uses_ollama_chat_with_num_ctx() -> None:
    transport = RecordingTransport(_responder({"/api/chat": (200, _ollama_payload())}))
    client = LocalModelClient(
        "http://127.0.0.1:11434", transport=transport, resolver=_local_resolver
    )

    result = await client.complete(_request(num_ctx=8192))

    assert transport.calls == 1
    sent = transport.requests[0]
    assert sent.method == "POST"
    assert sent.url == httpx.URL("http://127.0.0.1:11434/api/chat")
    assert "authorization" not in sent.headers
    body = transport.bodies[0]
    assert body["model"] == "llama3.2"
    assert body["stream"] is False
    assert body["messages"] == [{"role": "user", "content": "Say hello"}]
    assert body["options"]["num_ctx"] == 8192

    assert result.provider == "local"
    assert result.content == "hello"
    assert result.reasoning == "deliberation"
    assert result.usage.prompt_tokens == 11
    assert result.usage.completion_tokens == 7
    assert result.usage.measured is True
    assert result.usage.cost_usd is None


@pytest.mark.parametrize(
    ("base_url", "addresses", "pinned_host"),
    [
        ("http://localhost:11434", ["127.0.0.1", "::1"], "127.0.0.1"),
        ("http://localhost:11434", ["::1", "127.0.0.1"], "[::1]"),
        ("http://[::1]:11434", [], "[::1]"),
    ],
)
async def test_local_loopback_urls_support_dualstack_and_ipv6(
    base_url: str, addresses: list[str], pinned_host: str
) -> None:
    resolutions: list[tuple[str, int]] = []

    def resolver(host: str, port: int) -> Sequence[str]:
        resolutions.append((host, port))
        return addresses

    assert validate_local_base_url(base_url, resolver=resolver) == base_url
    transport = RecordingTransport(_responder({"/api/chat": (200, _ollama_payload())}))
    client = LocalModelClient(base_url, transport=transport, resolver=resolver)

    result = await client.complete(_request())

    assert result.content == "hello"
    assert transport.calls == 1
    sent = transport.requests[0]
    assert sent.url == httpx.URL(f"http://{pinned_host}:11434/api/chat")
    assert sent.headers["host"] == httpx.URL(base_url).netloc.decode()
    assert sent.extensions["sni_hostname"] == httpx.URL(base_url).host
    assert resolutions == ([("localhost", 11434)] * 2 if addresses else [])


async def test_own_key_client_uses_fixed_openrouter_endpoint_and_auth() -> None:
    transport = RecordingTransport(
        _responder({"/api/v1/chat/completions": (200, _openrouter_payload())})
    )
    client = OwnKeyClient(SECRET_KEY, transport=transport)

    result = await client.complete(_request(model=None, reasoning="high", max_output_tokens=256))

    assert transport.calls == 1
    sent = transport.requests[0]
    assert sent.url == httpx.URL(OPENROUTER_ENDPOINT)
    assert sent.headers["authorization"] == f"Bearer {SECRET_KEY}"
    body = transport.bodies[0]
    assert body["model"] == DEFAULT_OWN_KEY_MODEL
    assert body["reasoning"] == {"effort": "high"}
    assert body["max_tokens"] == 256
    assert body["stream"] is False

    assert result.provider == "own_key"
    assert result.content == "hello"
    assert result.reasoning is not None
    assert "think one" in result.reasoning
    assert "think two" in result.reasoning
    assert result.usage.prompt_tokens == 12
    assert result.usage.completion_tokens == 5
    assert result.usage.cost_usd == Decimal("0.00042")
    assert result.usage.measured is True


async def test_own_key_never_silently_substitutes_a_requested_model() -> None:
    transport = RecordingTransport(
        _responder({"/api/v1/chat/completions": (200, _openrouter_payload())})
    )
    client = OwnKeyClient(SECRET_KEY, transport=transport)

    await client.complete(_request(model=OWN_KEY_MODEL_ALIAS))

    assert transport.bodies[0]["model"] == OWN_KEY_MODEL_ALIAS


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
async def test_own_key_rejects_invalid_truncated_or_fabricated_responses(
    payload: dict[str, Any],
) -> None:
    transport = RecordingTransport(_responder({"/api/v1/chat/completions": (200, payload)}))
    client = OwnKeyClient(SECRET_KEY, transport=transport)

    with pytest.raises(ModelResponseError):
        await client.complete(_request(model=DEFAULT_OWN_KEY_MODEL))


async def test_own_key_http_error_is_not_a_success() -> None:
    transport = RecordingTransport(
        _responder({"/api/v1/chat/completions": (500, {"error": "boom"})})
    )
    client = OwnKeyClient(SECRET_KEY, transport=transport)

    with pytest.raises(ModelResponseError):
        await client.complete(_request(model=DEFAULT_OWN_KEY_MODEL))


async def test_local_truncated_and_redirected_responses_are_errors() -> None:
    truncated = RecordingTransport(_responder({"/api/chat": (200, _ollama_payload(done=False))}))
    client = LocalModelClient(
        "http://127.0.0.1:11434", transport=truncated, resolver=_local_resolver
    )
    with pytest.raises(ModelResponseError):
        await client.complete(_request())

    redirect = RecordingTransport(
        lambda request, _body: httpx.Response(
            307,
            headers={"location": "http://169.254.169.254/latest/meta-data"},
            request=request,
        )
    )
    redirecting = LocalModelClient(
        "http://127.0.0.1:11434", transport=redirect, resolver=_local_resolver
    )
    with pytest.raises(ModelResponseError):
        await redirecting.complete(_request())
    assert redirect.calls == 1


async def test_local_timeout_is_an_unavailable_error() -> None:
    def timeout(request: httpx.Request, _body: dict[str, Any]) -> httpx.Response:
        raise httpx.ReadTimeout("slow upstream", request=request)

    client = LocalModelClient(
        "http://127.0.0.1:11434", transport=RecordingTransport(timeout), resolver=_local_resolver
    )

    with pytest.raises(ModelUnavailable):
        await client.complete(_request())


async def test_local_dns_rebinding_is_refused_on_every_request() -> None:
    answers: list[list[str]] = [["127.0.0.1"], ["169.254.169.254"]]

    def flipping_resolver(_host: str, _port: int) -> Sequence[str]:
        return answers.pop(0)

    transport = RecordingTransport(_responder({"/api/chat": (200, _ollama_payload())}))
    client = LocalModelClient(
        "http://ollama.internal:11434", transport=transport, resolver=flipping_resolver
    )

    await client.complete(_request())
    with pytest.raises(ModelConfigurationError):
        await client.complete(_request())

    assert transport.calls == 1
    assert transport.requests[0].headers["host"] == "ollama.internal:11434"


@pytest.mark.parametrize(
    "base_url",
    [
        "http://169.254.169.254",
        "http://[fd00:ec2::254]:11434",
        "http://169.254.0.10:11434",
        "http://user:pass@127.0.0.1:11434",
        "http://127.0.0.1:11434/?next=1",
        "http://127.0.0.1:11434/#fragment",
        "http://8.8.8.8:11434",
        "ftp://127.0.0.1:11434",
        "http://0.0.0.0:11434",
        "http://127.0.0.1:11434/extra",
    ],
)
def test_local_base_url_rejects_ssrf_shapes(base_url: str) -> None:
    with pytest.raises(ModelConfigurationError):
        validate_local_base_url(base_url, resolver=_local_resolver)


@pytest.mark.parametrize(
    "unsafe_address",
    [
        "8.8.8.8",
        "2606:4700:4700::1111",
        "169.254.169.254",
        "fd00:ec2::254",
        "::ffff:169.254.169.254",
        "169.254.0.10",
        "fe80::1",
        "0.0.0.0",
        "::",
        "ff02::1",
        "240.0.0.1",
    ],
)
async def test_local_base_url_rejects_mixed_safe_and_unsafe_answers(
    unsafe_address: str,
) -> None:
    def resolver(_host: str, _port: int) -> Sequence[str]:
        return ["127.0.0.1", "::1", unsafe_address]

    with pytest.raises(ModelConfigurationError):
        validate_local_base_url("http://ollama.internal:11434", resolver=resolver)

    transport = RecordingTransport(_responder({}))
    client = LocalModelClient(
        "http://ollama.internal:11434", transport=transport, resolver=resolver
    )
    with pytest.raises(ModelConfigurationError):
        await client.complete(_request())
    assert transport.calls == 0


def test_local_and_own_key_timeouts_are_bounded() -> None:
    for timeout in (0, -1, 10_000, float("nan")):
        with pytest.raises(ValueError):
            LocalModelClient("http://127.0.0.1:11434", timeout=timeout)
        with pytest.raises(ValueError):
            OwnKeyClient(SECRET_KEY, timeout=timeout)


def test_model_request_is_bounded() -> None:
    with pytest.raises(ValidationError):
        ModelRequest(messages=[])
    with pytest.raises(ValidationError):
        ModelRequest(messages=[ModelMessage(role="user", content="hi")], num_ctx=1)
    with pytest.raises(ValidationError):
        ModelRequest(messages=[ModelMessage(role="user", content="hi")], reasoning="always")
    with pytest.raises(ValidationError, match="batch"):
        ModelRequest(
            messages=[ModelMessage(role="user", content="hi")],
            model=f"{DEFAULT_OWN_KEY_MODEL}:batch",
        )


# ---------------------------------------------------------------------------
# Write-only per-user secret storage
# ---------------------------------------------------------------------------


def test_secret_store_is_atomic_private_and_write_only(tmp_path: Path) -> None:
    store = LlmSettingsStore(tmp_path / "users")
    user_id = uuid4()

    store.write(
        user_id,
        LlmSettingsPatch(
            provider="own_key",
            model=DEFAULT_OWN_KEY_MODEL,
            reasoning="high",
            api_key=SECRET_KEY,
        ),
    )

    secret_file = tmp_path / "users" / str(user_id) / "llm.json"
    assert secret_file.is_file()
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(secret_file.parent.stat().st_mode) == 0o700
    assert SECRET_KEY in secret_file.read_text(encoding="utf-8")

    stored = store.read(user_id)
    assert stored.api_key == SECRET_KEY
    assert SECRET_KEY not in repr(stored)
    assert SECRET_KEY not in repr(store)

    view = store.view(user_id)
    assert view.api_key_configured is True
    assert SECRET_KEY not in view.model_dump_json()

    store.write(user_id, LlmSettingsPatch(model=DEFAULT_OWN_KEY_MODEL))
    assert store.read(user_id).api_key == SECRET_KEY

    store.write(user_id, LlmSettingsPatch(api_key=""))
    assert store.read(user_id).api_key is None
    assert store.view(user_id).api_key_configured is False


def test_secret_store_rejects_non_uuid_and_symlinked_paths(tmp_path: Path) -> None:
    store = LlmSettingsStore(tmp_path / "users")

    with pytest.raises(UnsafeLlmPath):
        store.read("not-a-uuid")  # type: ignore[arg-type]

    user_id = uuid4()
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"api_key": SECRET_KEY}), encoding="utf-8")
    user_dir = tmp_path / "users" / str(user_id)
    user_dir.mkdir(parents=True)
    (user_dir / "llm.json").symlink_to(outside)

    with pytest.raises(UnsafeLlmPath):
        store.read(user_id)
    with pytest.raises(UnsafeLlmPath):
        store.write(user_id, LlmSettingsPatch(api_key="another-secret"))

    linked_root = tmp_path / "linked-users"
    linked_root.symlink_to(tmp_path / "users")
    with pytest.raises(UnsafeLlmPath):
        LlmSettingsStore(linked_root)


def test_secret_store_requires_configuration_before_selecting_a_provider(
    tmp_path: Path,
) -> None:
    store = LlmSettingsStore(tmp_path / "users")
    user_id = uuid4()

    with pytest.raises(ModelConfigurationError):
        store.write(user_id, LlmSettingsPatch(provider="own_key"))
    with pytest.raises(ModelConfigurationError):
        store.write(user_id, LlmSettingsPatch(provider="local"))


# ---------------------------------------------------------------------------
# HTTP surface
# ---------------------------------------------------------------------------


async def _grant_user_settings(database_url: str) -> None:
    engine = create_async_engine(database_url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("GRANT SELECT, INSERT, UPDATE, DELETE ON user_settings TO hireex_app")
            )
    finally:
        await engine.dispose()


@pytest.fixture
async def llm_api(
    settings_database: str, tmp_path: Path
) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    await _grant_user_settings(settings_database)
    app = create_app(
        Settings(database_url=settings_database),
        require_web=False,
        data_dir=tmp_path / "users",
    )
    app.include_router(llm_router)
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield app, client


async def test_model_routing_privacy_and_ssrf(
    llm_api: tuple[Any, httpx.AsyncClient],
) -> None:
    app, client = llm_api
    fake = RecordingTransport(
        _responder(
            {
                "/api/v1/chat/completions": (200, _openrouter_payload()),
                "/api/chat": (200, _ollama_payload()),
            }
        )
    )
    app.state.llm_transport = fake
    app.state.llm_resolver = _local_resolver

    initial = await client.get("/api/llm/settings")
    assert initial.status_code == 200
    assert initial.headers["cache-control"] == "no-store"
    assert initial.json()["provider"] == "none"
    assert initial.json()["api_key_configured"] is False

    not_configured = await client.post("/api/llm/test")
    assert not_configured.status_code == 422
    assert fake.calls == 0

    missing_key = await client.put(
        "/api/llm/settings", json={"provider": "own_key", "model": DEFAULT_OWN_KEY_MODEL}
    )
    assert missing_key.status_code == 422
    assert fake.calls == 0

    saved = await client.put(
        "/api/llm/settings",
        json={
            "provider": "own_key",
            "model": DEFAULT_OWN_KEY_MODEL,
            "reasoning": "high",
            "api_key": SECRET_KEY,
        },
    )
    assert saved.status_code == 200
    assert SECRET_KEY not in saved.text
    assert saved.json()["api_key_configured"] is True

    settings = await client.get("/api/llm/settings")
    assert SECRET_KEY not in settings.text
    assert "api_key" not in settings.json()

    catalog = await client.get("/api/llm/models")
    assert catalog.status_code == 200
    own_key = next(item for item in catalog.json()["providers"] if item["id"] == "own_key")
    assert own_key["available"] is True
    model_ids = {item["id"] for item in own_key["models"]}
    assert {DEFAULT_OWN_KEY_MODEL, OWN_KEY_MODEL_ALIAS} <= model_ids

    tested = await client.post("/api/llm/test")
    assert tested.status_code == 200
    assert SECRET_KEY not in tested.text
    assert tested.json()["ok"] is True
    assert fake.calls == 1
    assert fake.requests[0].url == httpx.URL(OPENROUTER_ENDPOINT)
    assert fake.requests[0].headers["authorization"] == f"Bearer {SECRET_KEY}"
    assert fake.bodies[0]["model"] == DEFAULT_OWN_KEY_MODEL
    assert "reasoning" not in fake.bodies[0]
    assert fake.bodies[0]["max_tokens"] >= 64

    rejected = await client.put(
        "/api/llm/settings",
        json={"provider": "local", "local_base_url": "http://169.254.169.254:11434"},
    )
    assert rejected.status_code == 422
    assert fake.calls == 1

    local_saved = await client.put(
        "/api/llm/settings",
        json={
            "provider": "local",
            "model": "llama3.2",
            "local_base_url": "http://127.0.0.1:11434",
            "num_ctx": 8192,
        },
    )
    assert local_saved.status_code == 200
    assert SECRET_KEY not in local_saved.text

    local_tested = await client.post("/api/llm/test")
    assert local_tested.status_code == 200
    assert fake.calls == 2
    assert fake.requests[1].url.path == "/api/chat"
    assert fake.bodies[1]["options"]["num_ctx"] == 8192
    assert "authorization" not in fake.requests[1].headers

    general = await client.get("/api/settings")
    assert general.status_code == 200
    assert SECRET_KEY not in general.text
    assert "api_key" not in UserSettings.model_fields

    disabled = await client.put("/api/llm/settings", json={"provider": "none"})
    assert disabled.status_code == 200
    assert (await client.post("/api/llm/test")).status_code == 422
    assert fake.calls == 2

    secret_file = (
        Path(app.state.settings_store.data_dir)
        / str(UUID((await client.get("/api/account")).json()["id"]))
        / "llm.json"
    )
    assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600


async def test_remote_user_cannot_choose_a_local_base_url(
    identity_database: str, tmp_path: Path
) -> None:
    async with session_scope() as session:
        owner = User()
        session.add(owner)
        await session.flush()
        user_id = owner.id

    async def verifier(request: Any, session: Any) -> User | None:
        return await session.get(User, user_id)

    app = create_app(
        Settings(
            database_url=identity_database,
            local_single_user=False,
            allow_remote=True,
            allowed_hosts=("hireex.ai",),
            jwt_secret="llm-remote-secret-" + "s" * 32,
            data_dir=tmp_path / "users",
        ),
        require_web=False,
        verifier=verifier,
    )
    app.include_router(llm_router)
    fake = RecordingTransport(_responder({}))
    app.state.llm_transport = fake
    app.state.llm_resolver = _local_resolver

    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://hireex.ai") as client:
        for body in (
            {"provider": "local", "local_base_url": "http://127.0.0.1:11434"},
            {"local_base_url": "http://127.0.0.1:11434"},
            {"provider": "local", "model": "llama3.2"},
        ):
            response = await client.put("/api/llm/settings", json=body)
            assert response.status_code == 422

        settings = await client.get("/api/llm/settings")
        assert settings.status_code == 200
        assert settings.json()["local_base_url"] is None
        assert fake.calls == 0


async def test_remote_mode_cannot_use_prewritten_local_settings(
    identity_database: str, tmp_path: Path
) -> None:
    async with session_scope() as session:
        owner = User()
        session.add(owner)
        await session.flush()
        user_id = owner.id

    data_dir = tmp_path / "users"
    user_dir = data_dir / str(user_id)
    user_dir.mkdir(parents=True)
    (user_dir / "llm.json").write_text(
        json.dumps(
            {
                "provider": "local",
                "model": "llama3.2",
                "local_base_url": "http://127.0.0.1:11434",
                "num_ctx": 4096,
                "reasoning": "off",
                "api_key": None,
                "updated_at": None,
            }
        ),
        encoding="utf-8",
    )

    async def verifier(request: Any, session: Any) -> User | None:
        return await session.get(User, user_id)

    app = create_app(
        Settings(
            database_url=identity_database,
            local_single_user=False,
            allow_remote=True,
            allowed_hosts=("hireex.ai",),
            jwt_secret="llm-remote-secret-" + "s" * 32,
            data_dir=data_dir,
        ),
        require_web=False,
        verifier=verifier,
    )
    app.include_router(llm_router)
    fake = RecordingTransport(_responder({"/api/chat": (200, _ollama_payload())}))
    app.state.llm_transport = fake
    app.state.llm_resolver = _local_resolver

    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(transport=transport, base_url="http://hireex.ai") as client:
        tested = await client.post("/api/llm/test")
        assert tested.status_code == 422
        assert fake.calls == 0

        catalog = await client.get("/api/llm/models")
        assert catalog.status_code == 200
        local = next(item for item in catalog.json()["providers"] if item["id"] == "local")
        assert local["available"] is False


async def test_secrets_do_not_leak_into_logs_or_exported_settings(
    llm_api: tuple[Any, httpx.AsyncClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, client = llm_api
    fake = RecordingTransport(_responder({"/api/v1/chat/completions": (500, {"error": "refused"})}))
    app.state.llm_transport = fake

    with caplog.at_level(logging.DEBUG):
        saved = await client.put(
            "/api/llm/settings",
            json={
                "provider": "own_key",
                "model": DEFAULT_OWN_KEY_MODEL,
                "api_key": SECRET_KEY,
            },
        )
        assert saved.status_code == 200
        tested = await client.post("/api/llm/test")
        assert tested.status_code == 502

    assert SECRET_KEY not in caplog.text
    assert SECRET_KEY not in saved.text
    assert SECRET_KEY not in tested.text
    assert SECRET_KEY not in (await client.get("/api/llm/settings")).text
    assert SECRET_KEY not in (await client.get("/api/llm/models")).text

    exported = (await client.get("/api/settings")).json()
    assert SECRET_KEY not in json.dumps(exported)


async def test_healthcheck_probe_disables_reasoning_with_a_64_token_budget(
    llm_api: tuple[Any, httpx.AsyncClient],
) -> None:
    app, client = llm_api
    fake = RecordingTransport(
        _responder({"/api/v1/chat/completions": (200, _openrouter_payload())})
    )
    app.state.llm_transport = fake

    saved = await client.put(
        "/api/llm/settings",
        json={
            "provider": "own_key",
            "model": DEFAULT_OWN_KEY_MODEL,
            "reasoning": "high",
            "api_key": SECRET_KEY,
        },
    )
    assert saved.status_code == 200
    assert saved.json()["reasoning"] == "high"

    tested = await client.post("/api/llm/test")
    assert tested.status_code == 200
    assert fake.calls == 1
    probe = fake.bodies[0]
    assert probe["max_tokens"] >= 64
    assert "reasoning" not in probe


# ---------------------------------------------------------------------------
# On-device Apple Foundation Models provider
# ---------------------------------------------------------------------------


def _fake_apple_binary(directory: Path, body: str) -> Path:
    script = directory / "hireex-apple-foundation"
    script.write_text(
        "#!/usr/bin/env python3\nimport sys\n"
        "if '--check' in sys.argv:\n"
        '    print(\'{"version":1,"available":true}\')\n'
        "    sys.exit(0)\n" + body,
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _apple_request(**overrides: Any) -> ModelRequest:
    values: dict[str, Any] = {
        "messages": [
            ModelMessage(role="system", content="Extract a candidate profile."),
            ModelMessage(role="user", content="Ada Lovelace, engineer, London"),
        ],
        "model": DEFAULT_APPLE_LOCAL_MODEL,
    }
    values.update(overrides)
    return ModelRequest(**values)


async def test_apple_local_client_passes_messages_on_stdin(tmp_path: Path) -> None:
    capture = tmp_path / "stdin.txt"
    binary = _fake_apple_binary(
        tmp_path,
        "import json, sys\n"
        f"open({str(capture)!r}, 'w').write(sys.stdin.read())\n"
        "content = json.dumps({'full_name': 'Ada Lovelace', 'skills': ['Python']})\n"
        "print(json.dumps({'version': 1, 'content': content, 'finish_reason': 'stop'}))\n",
    )
    client = AppleLocalModelClient(binary)

    result = await client.complete(_apple_request())

    sent = capture.read_text(encoding="utf-8")
    assert "Extract a candidate profile." in sent
    assert "Ada Lovelace, engineer, London" in sent
    assert result.provider == "apple_local"
    assert result.model == DEFAULT_APPLE_LOCAL_MODEL
    assert json.loads(result.content) == {
        "full_name": "Ada Lovelace",
        "skills": ["Python"],
    }
    assert result.finish_reason == "stop"
    assert result.usage.measured is False
    assert result.endpoint == str(binary)


def test_apple_local_binary_path_is_configurable_and_checked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    binary = _fake_apple_binary(tmp_path, "import json\nprint(json.dumps({'full_name': 'x'}))\n")
    monkeypatch.setenv("HIREEX_APPLE_LOCAL_BIN", str(binary))
    assert AppleLocalModelClient().provider == "apple_local"

    with pytest.raises(ModelConfigurationError):
        AppleLocalModelClient(tmp_path / "missing-binary")
    with pytest.raises(ModelConfigurationError):
        AppleLocalModelClient(Path("relative/auto-extract-swift"))
    for timeout in (0, -1, 10_000, float("nan")):
        with pytest.raises(ValueError):
            AppleLocalModelClient(binary, timeout=timeout)


async def test_apple_local_malformed_stdout_is_a_response_error(tmp_path: Path) -> None:
    binary = _fake_apple_binary(tmp_path, "print('not json')\n")
    with pytest.raises(ModelResponseError):
        await AppleLocalModelClient(binary).complete(_apple_request())


@pytest.mark.parametrize(
    "body",
    [
        "print('{}')\n",
        'print(\'{"error": "input_empty"}\')\n',
        'print(\'{"unexpected": "value"}\')\n',
        'print(\'{"full_name": "Ada"}\\n second line\')\n',
        "import sys\nsys.exit(3)\n",
    ],
)
async def test_apple_local_rejects_invalid_output(tmp_path: Path, body: str) -> None:
    binary = _fake_apple_binary(tmp_path, body)
    with pytest.raises(ModelResponseError):
        await AppleLocalModelClient(binary).complete(_apple_request())


async def test_apple_local_unavailable_model_is_reported_not_returned(
    tmp_path: Path,
) -> None:
    binary = _fake_apple_binary(tmp_path, 'print(\'{"version":1,"error":"model_unavailable"}\')\n')
    with pytest.raises(ModelUnavailable):
        await AppleLocalModelClient(binary).complete(_apple_request())


def test_apple_local_build_client_only_on_a_local_deployment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    binary = _fake_apple_binary(tmp_path, "import json\nprint(json.dumps({'full_name': 'x'}))\n")
    monkeypatch.setenv("HIREEX_APPLE_LOCAL_BIN", str(binary))
    settings = LlmStoredSettings(provider="apple_local", model=DEFAULT_APPLE_LOCAL_MODEL)

    client = build_client(settings, local_single_user=True)
    assert isinstance(client, AppleLocalModelClient)

    with pytest.raises(MissingScoreModel):
        build_client(settings, local_single_user=False)


def test_secret_store_accepts_apple_local_and_defaults_model(tmp_path: Path) -> None:
    store = LlmSettingsStore(tmp_path / "users")
    user_id = uuid4()
    store.write(user_id, LlmSettingsPatch(provider="own_key", api_key=SECRET_KEY))

    stored = store.write(user_id, LlmSettingsPatch(provider="apple_local"))

    assert stored.provider == "apple_local"
    assert stored.model == DEFAULT_APPLE_LOCAL_MODEL
    assert stored.api_key == SECRET_KEY
    assert stored.local_base_url is None
    assert LlmSettingsPatch(provider="apple_local").provider == "apple_local"


async def test_apple_local_runs_end_to_end_through_the_test_route(
    llm_api: tuple[Any, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    binary = _fake_apple_binary(
        tmp_path,
        "import json, sys\n"
        "sys.stdin.read()\n"
        "print(json.dumps({'version': 1, 'content': 'ok', 'finish_reason': 'stop'}))\n",
    )
    monkeypatch.setenv("HIREEX_APPLE_LOCAL_BIN", str(binary))
    _app, client = llm_api

    saved = await client.put("/api/llm/settings", json={"provider": "apple_local"})
    assert saved.status_code == 200
    assert saved.json()["model"] == DEFAULT_APPLE_LOCAL_MODEL

    catalog = await client.get("/api/llm/models")
    assert catalog.status_code == 200
    apple = next(item for item in catalog.json()["providers"] if item["id"] == "apple_local")
    assert apple["available"] is True
    assert apple["label"] == "On-device (Apple Foundation Models)"

    tested = await client.post("/api/llm/test")
    assert tested.status_code == 200
    assert tested.json()["ok"] is True
    assert tested.json()["provider"] == "apple_local"
