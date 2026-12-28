"""Task 31 integration: real parsing wired to Task 30 model clients.

Synthetic documents are generated here; a recording ``httpx`` transport stands in
for OpenRouter/Ollama so no network call leaves the process. The tests prove the
selected per-user client receives only concatenated extracted text, that explicit
``app.state`` extractor overrides still win, and that two users cannot share a
client or key.
"""

from __future__ import annotations

import base64
import io
import json
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.config import Settings
from app.main import create_app
from app.tables.identity import User
from domain.extract import (
    ExtractionFailed,
    ExtractionUnavailable,
    ModelClientCompleter,
    ModelReply,
)
from domain.extract import (
    ModelRequest as DraftRequest,
)
from domain.llm import (
    DEFAULT_OWN_KEY_MODEL,
    OPENROUTER_ENDPOINT,
    LlmSettingsPatch,
    LlmSettingsStore,
    ModelConfigurationError,
    ModelResponseError,
    ModelResult,
    ModelUnavailable,
)
from test_identity_db import APP_ROLE, _create_user
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

SECRET_KEY_A = "sk-or-v1-synthetic-user-a-secret"
SECRET_KEY_B = "sk-or-v1-synthetic-user-b-secret"
PDF_MARKER = "Synthetic Candidate Senior Backend Engineer"
PDF_SECRET = "SYNTHETIC-CV-SECRET-4f19"
AUTH_SECRET = "cv-integration-secret-" + "c" * 32
OWN_KEY_MODEL_A = "deepseek/synthetic-model-a"
OWN_KEY_MODEL_B = "deepseek/synthetic-model-b"


# --------------------------------------------------------------------------- #
# Synthetic documents
# --------------------------------------------------------------------------- #


def _pdf(lines: Sequence[str]) -> bytes:
    content = ["BT", "/F1 12 Tf", "72 720 Td"]
    for index, line in enumerate(lines):
        if index:
            content.append("0 -18 Td")
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        content.append(f"({escaped}) Tj")
    content.append("ET")
    stream = "\n".join(content).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def _docx(paragraphs: Sequence[str]) -> bytes:
    from docx import Document

    document = Document()
    for line in paragraphs:
        document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _upload(name: str, content: bytes) -> dict[str, str]:
    return {"name": name, "content_base64": base64.b64encode(content).decode("ascii")}


# --------------------------------------------------------------------------- #
# Recording transport, fake Task 30 client
# --------------------------------------------------------------------------- #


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


def _profile(name: str = "Synthetic Candidate") -> str:
    return json.dumps(
        {
            "full_name": name,
            "headline": "Senior Backend Engineer",
            "role_titles": ["Senior Backend Engineer"],
            "locations": ["Tel Aviv"],
            "work_modes": ["remote"],
            "skills": ["Python"],
            "summary": "Synthetic profile.",
            "health": {"status": "never"},
            "personality_traits": ["never"],
        }
    )


def _openrouter_responder(name: str = "Synthetic Candidate"):
    def respond(request: httpx.Request, _body: dict[str, Any]) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": _body.get("model", DEFAULT_OWN_KEY_MODEL),
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": _profile(name)},
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
            request=request,
        )

    return respond


def _ollama_responder(name: str = "Synthetic Candidate"):
    def respond(request: httpx.Request, _body: dict[str, Any]) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": _body.get("model", "llama3.2"),
                "message": {"role": "assistant", "content": _profile(name)},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 9,
                "eval_count": 4,
            },
            request=request,
        )

    return respond


class FakeModelClient:
    """Task 30 ModelClient stand-in that records the mapped request."""

    def __init__(
        self,
        *,
        provider: str = "own_key",
        content: str = "hello",
        error: BaseException | None = None,
    ) -> None:
        self.provider = provider
        self.content = content
        self.error = error
        self.requests: list[Any] = []

    async def complete(self, request: Any) -> ModelResult:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return ModelResult(
            provider=self.provider,  # type: ignore[arg-type]
            model=request.model or "synthetic-model",
            content=self.content,
            latency_ms=1.0,
            endpoint="https://synthetic.invalid",
        )

    async def aclose(self) -> None:
        return None


# --------------------------------------------------------------------------- #
# Database and app fixtures
# --------------------------------------------------------------------------- #


@pytest.fixture
async def cv_database(identity_database: str) -> AsyncIterator[str]:
    engine = create_async_engine(identity_database, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            for table in ("user_settings", "user_profiles"):
                await connection.execute(
                    text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")
                )
    finally:
        await engine.dispose()
    yield identity_database


def _lite_app(database_url: str, data_dir: Path) -> Any:
    return create_app(
        Settings(database_url=database_url, data_dir=data_dir),
        require_web=False,
    )


def _authenticated_app(database_url: str, data_dir: Path, users: dict[str, UUID]) -> Any:
    async def verifier(request: Any, session: object) -> User | None:
        identifier = users.get(request.headers.get("x-test-user", ""))
        if identifier is None:
            return None
        return User(id=identifier, is_owner=False)

    return create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            allow_remote=True,
            allowed_hosts=("hireex.ai",),
            jwt_secret=AUTH_SECRET,
            data_dir=data_dir,
        ),
        require_web=False,
        verifier=verifier,
    )


async def _client(app: Any, base_url: str = "http://localhost") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base_url)


def _codes(response: httpx.Response) -> list[str]:
    body = response.json()
    if isinstance(body.get("detail"), dict):
        return [item["code"] for item in body["detail"].get("errors", [])]
    draft = body.get("draft") or {}
    return [item["code"] for item in draft.get("errors", [])]


# --------------------------------------------------------------------------- #
# Adapter mapping and content-free errors
# --------------------------------------------------------------------------- #


async def test_task30_adapter_maps_messages_model_and_bounds() -> None:
    client = FakeModelClient(provider="own_key", content='{"full_name": "X"}')
    completer = ModelClientCompleter(client, num_ctx=8192)

    reply = await completer.complete(
        DraftRequest(
            model=OWN_KEY_MODEL_A,
            system="SYSTEM-INSTRUCTION",
            prompt="USER-CV-TEXT",
            max_output_chars=20_000,
        )
    )

    assert reply == ModelReply(text='{"full_name": "X"}')
    sent = client.requests[0]
    assert [message.role for message in sent.messages] == ["system", "user"]
    assert sent.messages[0].content == "SYSTEM-INSTRUCTION"
    assert sent.messages[1].content == "USER-CV-TEXT"
    assert sent.model == OWN_KEY_MODEL_A
    assert sent.temperature == 0.0
    assert sent.reasoning == "high"
    assert 1 <= sent.max_output_tokens <= 8192
    assert sent.num_ctx == 8192


@pytest.mark.parametrize(
    "provider",
    ["local", "apple_local", "openai_compatible", "huggingface", "cloudflare_workers_ai"],
)
async def test_cv_adapters_request_supported_json_objects(provider: str) -> None:
    client = FakeModelClient(provider=provider, content='{"full_name":"X"}')
    await ModelClientCompleter(client).complete(
        DraftRequest(
            model=None, system="Extract profile JSON", prompt="Synthetic CV", max_output_chars=400
        )
    )
    assert client.requests[0].json_object_mode is True
    assert client.requests[0].reasoning == "off"


async def test_anthropic_cv_adapter_requests_supported_text_mode() -> None:
    client = FakeModelClient(provider="anthropic_compatible", content='{"full_name":"X"}')
    reply = await ModelClientCompleter(client).complete(
        DraftRequest(
            model="exact-model",
            system="Extract profile JSON",
            prompt="Synthetic CV",
            max_output_chars=400,
        )
    )
    assert reply.text == '{"full_name":"X"}'
    assert client.requests[0].json_object_mode is False
    assert client.requests[0].reasoning == "off"
    assert client.requests[0].model == "exact-model"


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ModelConfigurationError("no key"), ExtractionUnavailable),
        (ModelUnavailable("down"), ExtractionFailed),
        (ModelResponseError("bad response"), ExtractionFailed),
    ],
)
async def test_task30_adapter_maps_errors_to_content_free_codes(
    error: BaseException, expected: type[Exception]
) -> None:
    completer = ModelClientCompleter(FakeModelClient(error=error))
    with pytest.raises(expected) as caught:
        await completer.complete(
            DraftRequest(model=None, system="system", prompt="prompt", max_output_chars=400)
        )
    assert "sk-" not in str(caught.value)
    assert "SYSTEM" not in str(caught.value)


# --------------------------------------------------------------------------- #
# Onboarding end to end through the selected per-user client
# --------------------------------------------------------------------------- #


def _confirmed_cv(data_dir: Path, user_id: UUID) -> dict[str, Any]:
    view = LlmSettingsStore(data_dir).view(user_id)
    return {
        "confirm_remote_cv": True,
        "remote_cv_consent_for": view.model_dump(
            mode="json", include={"provider", "model", "updated_at"}
        ),
    }


async def test_onboarding_pdf_is_parsed_locally_and_reaches_selected_own_key_client(
    cv_database: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    data_dir = tmp_path / "users"
    app = _lite_app(cv_database, data_dir)
    transport = RecordingTransport(_openrouter_responder())
    app.state.llm_transport = transport
    pdf = _pdf([f"Synthetic Candidate {PDF_SECRET}", "Senior Backend Engineer"])

    async with await _client(app) as client:
        owner_id = UUID((await client.get("/api/account")).json()["id"])
        LlmSettingsStore(data_dir).write(
            owner_id,
            LlmSettingsPatch(provider="own_key", model=OWN_KEY_MODEL_A, api_key=SECRET_KEY_A),
        )
        response = await client.post(
            "/api/onboarding/extract",
            json={"files": [_upload("private-cv.pdf", pdf)], **_confirmed_cv(data_dir, owner_id)},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["draft"]["extraction_status"] == "ok"
        assert body["draft"]["extracted"]["full_name"] == "Synthetic Candidate"
        assert "health" not in body["draft"]["extracted"]
        assert pdf[:8] not in response.text.encode()
        assert SECRET_KEY_A not in response.text

        # Commit still works through the preserved version/backup path.
        commit = await client.post(
            "/api/onboarding/commit",
            json={"profile": body["draft"]["extracted"]},
        )
        assert commit.status_code == 200
        assert commit.json()["profile_version"] == 1

    assert transport.calls == 1
    sent = transport.requests[0]
    payload = transport.bodies[0]
    assert sent.url == httpx.URL(OPENROUTER_ENDPOINT)
    assert sent.headers["authorization"] == f"Bearer {SECRET_KEY_A}"
    assert payload["model"] == OWN_KEY_MODEL_A
    assert payload["temperature"] == 0.0
    assert payload["reasoning"] == {"effort": "high"}
    assert 1 <= payload["max_tokens"] <= 8192
    prompt = payload["messages"][1]["content"]
    assert PDF_MARKER in prompt or PDF_SECRET in prompt
    assert "private-cv" not in prompt
    assert "%PDF" not in prompt
    assert base64.b64encode(pdf).decode() not in prompt
    assert "JSON" in payload["messages"][0]["content"]

    leaked = "\n".join(record.getMessage() for record in caplog.records)
    assert SECRET_KEY_A not in leaked
    assert base64.b64encode(pdf).decode() not in leaked
    assert "%PDF" not in leaked
    for path in data_dir.rglob("*"):
        if path.is_file():
            raw = path.read_bytes()
            assert b"%PDF" not in raw, path
            assert base64.b64encode(pdf) not in raw, path


async def test_onboarding_without_provider_makes_no_call_and_offers_recovery(
    cv_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(cv_database, data_dir)
    transport = RecordingTransport(_openrouter_responder())
    app.state.llm_transport = transport

    async with await _client(app) as client:
        unconfigured = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_upload("cv.txt", b"Synthetic Candidate profile.")],
                "provider": "ollama",
            },
        )
        assert unconfigured.status_code == 200
        assert unconfigured.json()["draft"]["extraction_status"] == "recovery"
        assert "model_not_configured" in _codes(unconfigured)
        assert set(unconfigured.json()["recovery"]) == {"paste", "manual"}

        # Omitting the provider with nothing stored is the same fail-closed path.
        omitted = await client.post(
            "/api/onboarding/extract",
            json={"files": [_upload("cv.txt", b"Synthetic Candidate profile.")]},
        )
        assert omitted.status_code == 200
        assert omitted.json()["draft"]["extraction_status"] == "recovery"
        assert "model_not_configured" in _codes(omitted)
        assert "model_disabled" not in _codes(omitted)
        assert set(omitted.json()["recovery"]) == {"paste", "manual"}

        explicit_none = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_upload("cv.txt", b"Synthetic Candidate profile.")],
                "provider": "none",
            },
        )
        assert explicit_none.status_code == 200
        assert "model_disabled" in _codes(explicit_none)

    assert transport.calls == 0


async def test_two_users_cannot_share_selected_model_clients(
    cv_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    user_a = await _create_user()
    user_b = await _create_user()
    app = _authenticated_app(cv_database, data_dir, {"a": user_a, "b": user_b})
    transport = RecordingTransport(
        lambda request, body: _openrouter_responder(
            "Synthetic A" if body.get("model") == OWN_KEY_MODEL_A else "Synthetic B"
        )(request, body)
    )
    app.state.llm_transport = transport
    store = LlmSettingsStore(data_dir)
    store.write(
        user_a,
        LlmSettingsPatch(provider="own_key", model=OWN_KEY_MODEL_A, api_key=SECRET_KEY_A),
    )
    store.write(
        user_b,
        LlmSettingsPatch(provider="own_key", model=OWN_KEY_MODEL_B, api_key=SECRET_KEY_B),
    )

    async with await _client(app, "http://hireex.ai") as client:
        first = await client.post(
            "/api/onboarding/extract",
            json={"text": "Synthetic profile for user A.", **_confirmed_cv(data_dir, user_a)},
            headers={"x-test-user": "a"},
        )
        second = await client.post(
            "/api/onboarding/extract",
            json={"text": "Synthetic profile for user B.", **_confirmed_cv(data_dir, user_b)},
            headers={"x-test-user": "b"},
        )

    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["draft"]["extracted"]["full_name"] == "Synthetic A"
    assert second.json()["draft"]["extracted"]["full_name"] == "Synthetic B"

    assert transport.calls == 2
    assert transport.bodies[0]["model"] == OWN_KEY_MODEL_A
    assert transport.requests[0].headers["authorization"] == f"Bearer {SECRET_KEY_A}"
    assert transport.bodies[1]["model"] == OWN_KEY_MODEL_B
    assert transport.requests[1].headers["authorization"] == f"Bearer {SECRET_KEY_B}"
    assert "Synthetic profile for user B." not in transport.bodies[0]["messages"][1]["content"]
    assert "Synthetic profile for user A." not in transport.bodies[1]["messages"][1]["content"]


async def test_provider_and_malformed_replies_map_to_content_free_recovery(
    cv_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(cv_database, data_dir)
    state = {"mode": "error"}
    pdf = _pdf([PDF_MARKER])

    def responder(request: httpx.Request, _body: dict[str, Any]) -> httpx.Response:
        if state["mode"] == "error":
            return httpx.Response(503, json={"error": "provider down"}, request=request)
        return httpx.Response(
            200,
            json={
                "model": OWN_KEY_MODEL_A,
                "choices": [
                    {"index": 0, "finish_reason": "stop", "message": {"content": "not-json"}}
                ],
            },
            request=request,
        )

    transport = RecordingTransport(responder)
    app.state.llm_transport = transport

    async with await _client(app) as client:
        owner_id = UUID((await client.get("/api/account")).json()["id"])
        LlmSettingsStore(data_dir).write(
            owner_id,
            LlmSettingsPatch(provider="own_key", model=OWN_KEY_MODEL_A, api_key=SECRET_KEY_A),
        )

        provider_error = await client.post(
            "/api/onboarding/extract",
            json={"files": [_upload("cv.pdf", pdf)], **_confirmed_cv(data_dir, owner_id)},
        )
        assert provider_error.status_code == 200
        assert provider_error.json()["draft"]["extraction_status"] == "recovery"
        assert "extraction_failed" in _codes(provider_error)
        assert SECRET_KEY_A not in provider_error.text

        state["mode"] = "malformed"
        malformed = await client.post(
            "/api/onboarding/extract",
            json={"files": [_upload("cv.pdf", pdf)], **_confirmed_cv(data_dir, owner_id)},
        )
        assert malformed.status_code == 200
        assert malformed.json()["draft"]["extraction_status"] == "recovery"
        assert "malformed" in _codes(malformed)
        assert SECRET_KEY_A not in malformed.text


async def test_profile_import_route_uses_the_selected_client(
    cv_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(cv_database, data_dir)
    transport = RecordingTransport(_openrouter_responder())
    app.state.llm_transport = transport
    pdf = _pdf([PDF_MARKER])

    async with await _client(app) as client:
        owner_id = UUID((await client.get("/api/account")).json()["id"])
        LlmSettingsStore(data_dir).write(
            owner_id,
            LlmSettingsPatch(provider="own_key", model=OWN_KEY_MODEL_A, api_key=SECRET_KEY_A),
        )
        response = await client.post(
            "/api/profile/import/extract",
            json={"files": [_upload("cv.pdf", pdf)], **_confirmed_cv(data_dir, owner_id)},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["profile"]["full_name"] == "Synthetic Candidate"
    assert transport.calls == 1
    prompt = transport.bodies[0]["messages"][1]["content"]
    assert PDF_MARKER in prompt
    assert "cv.pdf" not in prompt
    assert "%PDF" not in prompt
    assert base64.b64encode(pdf).decode() not in prompt


async def test_local_provider_is_used_only_for_local_single_user(
    cv_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    local_app = _lite_app(cv_database, data_dir)
    transport = RecordingTransport(_ollama_responder())
    local_app.state.llm_transport = transport
    local_app.state.llm_resolver = lambda host, port: ["127.0.0.1"]

    async with await _client(local_app) as client:
        owner_id = UUID((await client.get("/api/account")).json()["id"])
        stored = LlmSettingsStore(data_dir).write(
            owner_id,
            LlmSettingsPatch(
                provider="local",
                model="llama3.2",
                local_base_url="http://127.0.0.1:11434",
                num_ctx=8192,
            ),
        )
        assert stored.provider == "local"
        response = await client.post(
            "/api/onboarding/extract",
            json={"text": "Synthetic local profile."},
        )

    assert response.status_code == 200
    assert response.json()["draft"]["extracted"]["full_name"] == "Synthetic Candidate"
    assert transport.calls == 1
    sent = transport.requests[0]
    assert sent.url.path == "/api/chat"
    assert "authorization" not in sent.headers
    assert transport.bodies[0]["model"] == "llama3.2"
    assert transport.bodies[0]["options"]["num_ctx"] == 8192

    # The same stored local setting is inert for a remote deployment.
    remote_dir = tmp_path / "remote"
    remote_user = await _create_user()
    remote_app = _authenticated_app(cv_database, remote_dir, {"a": remote_user})
    remote_transport = RecordingTransport(_ollama_responder())
    remote_app.state.llm_transport = remote_transport
    remote_app.state.llm_resolver = lambda host, port: ["127.0.0.1"]
    LlmSettingsStore(remote_dir).write(
        remote_user,
        LlmSettingsPatch(
            provider="local",
            model="llama3.2",
            local_base_url="http://127.0.0.1:11434",
        ),
    )
    async with await _client(remote_app, "http://hireex.ai") as client:
        blocked = await client.post(
            "/api/onboarding/extract",
            json={"text": "Synthetic remote profile."},
            headers={"x-test-user": "a"},
        )

    assert blocked.status_code == 200
    assert blocked.json()["draft"]["extraction_status"] == "recovery"
    assert "extraction_unavailable" in _codes(blocked)
    assert remote_transport.calls == 0
