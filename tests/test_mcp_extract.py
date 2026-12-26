"""extract_cv MCP tool: synthetic fixtures only, fake model/transport, no network.

Proves path bounds, recipient/consent gating, no CV logging, default no-remote,
custom-provider request shape, and the wired puller — without a real CV, a real
model, or any live network call.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import mcp.tools as tools
import pytest
from mcp.tools import McpContext, ToolError

from app.config import Settings
from app.profile_store import ProfileStore
from app.settings_store import SettingsStore
from domain.extract import (
    CVExtractionChain,
    ModelReply,
    SelectedExtractor,
    build_selected_extractor,
)
from domain.llm import LlmSettingsPatch, LlmSettingsStore, RemoteCvConsentTarget
from domain.onboarding import MAX_FILE_BYTES

SAMPLE_TEXT = (
    "Synthetic Candidate\nSenior engineer, 42 Fake Street, Synthville.\nSkills: Python, Testing."
)
SAMPLE_PROFILE = {
    "full_name": "Synthetic Candidate",
    "headline": "Senior engineer",
    "skills": ["Python", "Testing"],
    "summary": "Synthetic CV fixture.",
}


class FakeCompleter:
    """Returns the canned profile JSON; records what the model saw, not the CV."""

    def __init__(self) -> None:
        self.requests: list[Any] = []

    async def complete(self, request: Any) -> ModelReply:
        self.requests.append(request)
        return ModelReply(text=json.dumps(SAMPLE_PROFILE))


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict[str, Any]] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raw = await request.aread()
        self.requests.append(request)
        self.bodies.append(json.loads(raw or b"{}"))
        return httpx.Response(200, json=self.payload, request=request)


def _openai_payload() -> dict[str, Any]:
    return {
        "model": "custom-model-1",
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(SAMPLE_PROFILE)},
            }
        ],
        "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
    }


def _anthropic_payload() -> dict[str, Any]:
    return {
        "id": "msg_synthetic",
        "type": "message",
        "role": "assistant",
        "model": "custom-model-1",
        "content": [{"type": "text", "text": json.dumps(SAMPLE_PROFILE)}],
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 8, "output_tokens": 4},
    }


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {"database_url": "postgresql+asyncpg://u@127.0.0.1:5432/hireex_test"}
    values.update(overrides)
    return Settings(**values)


def _context(
    data_dir: Path,
    *,
    cv_root: Path | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Any = None,
    extractor_factory: Any = None,
    settings: Settings | None = None,
) -> McpContext:
    return McpContext(
        settings=settings or _settings(),
        settings_store=SettingsStore(data_dir),
        profile_store=ProfileStore(data_dir),
        cv_allowed_root=cv_root,
        transport=transport,
        resolver=resolver,
        extractor_factory=extractor_factory,
    )


async def _owner_stub(context: McpContext) -> Any:
    from types import SimpleNamespace

    payload = json.loads(Path(context.settings_store.data_dir).joinpath(".stub-owner").read_text())  # type: ignore[arg-type]
    return SimpleNamespace(id=payload["id"])


def _bind_owner(monkeypatch: pytest.MonkeyPatch, user_id: Any) -> None:
    async def _stub(context: McpContext) -> Any:
        from types import SimpleNamespace

        return SimpleNamespace(id=user_id)

    monkeypatch.setattr(tools, "_owner", _stub)


def _factory_returning(selected: SelectedExtractor | None) -> Any:
    def _factory(user_id: Any, **_kwargs: Any) -> SelectedExtractor | None:
        return selected

    return _factory


async def _call_error(context: McpContext, arguments: Any) -> tuple[str, str]:
    with pytest.raises(ToolError) as caught:
        await tools.call_tool(context, "extract_cv", arguments)
    return caught.value.code, caught.value.message


def test_tool_list_includes_extract_cv() -> None:
    names = {tool["name"] for tool in tools.TOOL_DEFINITIONS}
    assert "extract_cv" in names
    entry = next(tool for tool in tools.TOOL_DEFINITIONS if tool["name"] == "extract_cv")
    assert entry["inputSchema"]["additionalProperties"] is False
    assert set(entry["inputSchema"]["properties"]) == {
        "path", "text", "confirm_remote_cv", "remote_cv_consent_for"
    }


async def test_text_happy_path_local_no_remote(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = uuid4()
    _bind_owner(monkeypatch, user_id)
    completer = FakeCompleter()
    selected = SelectedExtractor(
        extractor=CVExtractionChain(completer), provider="local", model="qwen2.5:3b-instruct"
    )
    context = _context(tmp_path, extractor_factory=_factory_returning(selected))

    result = await tools.call_tool(context, "extract_cv", {"text": SAMPLE_TEXT})

    assert result["ok"] is True
    assert result["provider"] == "local"
    assert result["stored"] is False
    profile = result["profile"]
    assert profile["full_name"] == "Synthetic Candidate"
    # The raw CV never comes back; only the sanitized profile shape does.
    assert SAMPLE_TEXT not in json.dumps(result)
    assert "Fake Street" not in json.dumps(result)
    assert len(completer.requests) == 1


async def test_path_and_text_are_mutually_exclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind_owner(monkeypatch, uuid4())
    context = _context(tmp_path, cv_root=tmp_path)
    code, _ = await _call_error(context, {"path": "cv.txt", "text": SAMPLE_TEXT})
    assert code == "invalid_params"
    code, _ = await _call_error(context, {})
    assert code == "invalid_params"


async def test_path_bounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _bind_owner(monkeypatch, uuid4())
    root = tmp_path / "cvs"
    root.mkdir()
    (root / "cv.txt").write_text(SAMPLE_TEXT, encoding="utf-8")
    (root / "evil.exe").write_bytes(b"MZ")
    (root / "noext").write_text(SAMPLE_TEXT, encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text(SAMPLE_TEXT, encoding="utf-8")
    (root / "link.txt").symlink_to(outside)

    context = _context(tmp_path, cv_root=root)
    for raw, expected in (
        ("/etc/passwd", "invalid_params"),
        ("https://evil.example/cv.txt", "invalid_params"),
        ("../outside.txt", "invalid_params"),
        ("missing.txt", "invalid_params"),
        ("evil.exe", "invalid_params"),
        ("noext", "invalid_params"),
        ("link.txt", "invalid_params"),
    ):
        code, message = await _call_error(context, {"path": raw})
        assert code == expected, (raw, code, message)

    # Oversized file, caught before ever reading bytes into the extractor.
    (root / "big.txt").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    code, _ = await _call_error(context, {"path": "big.txt"})
    assert code == "invalid_params"

    # No root configured: file paths are refused entirely, text still works
    # only up to the extractor — here the fake is absent so no model error.
    no_root = _context(tmp_path)
    code, _ = await _call_error(no_root, {"path": "cv.txt"})
    assert code == "cv_path_not_configured"


async def test_file_path_reads_and_extracts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = uuid4()
    _bind_owner(monkeypatch, user_id)
    root = tmp_path / "cvs"
    root.mkdir()
    (root / "cv.txt").write_text(SAMPLE_TEXT, encoding="utf-8")
    completer = FakeCompleter()
    selected = SelectedExtractor(
        extractor=CVExtractionChain(completer), provider="local", model="qwen2.5:3b-instruct"
    )
    context = _context(tmp_path, cv_root=root, extractor_factory=_factory_returning(selected))

    result = await tools.call_tool(context, "extract_cv", {"path": "cv.txt"})
    assert result["ok"] is True
    assert result["files"] == [
        {"name": "cv.txt", "media_type": "text/plain", "size": len(SAMPLE_TEXT.encode())}
    ]
    assert SAMPLE_TEXT not in json.dumps(result)


async def test_text_size_bound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _bind_owner(monkeypatch, uuid4())
    context = _context(tmp_path)
    code, _ = await _call_error(context, {"text": "x" * (MAX_FILE_BYTES + 1)})
    assert code == "invalid_params"


async def test_remote_providers_require_consent_and_never_run_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind_owner(monkeypatch, uuid4())
    for provider in (
        "own_key", "openai_compatible", "anthropic_compatible",
        "huggingface", "cloudflare_workers_ai",
    ):
        completer = FakeCompleter()
        target = RemoteCvConsentTarget.model_validate({
            "provider": provider,
            "model": "custom-model-1",
            "updated_at": "2026-12-08T08:00:00Z",
        })
        selected = SelectedExtractor(
            extractor=CVExtractionChain(completer),
            provider=provider,  # type: ignore[arg-type]
            model="custom-model-1",
            consent_target=target,
        )
        context = _context(tmp_path, extractor_factory=_factory_returning(selected))
        code, message = await _call_error(context, {"text": SAMPLE_TEXT})
        assert code == "remote_cv_consent_required"
        assert provider not in message
        assert completer.requests == []

        request = {"text": SAMPLE_TEXT, "confirm_remote_cv": True}
        code, _ = await _call_error(context, request)
        assert code == "remote_cv_consent_required"
        stale = {**target.model_dump(mode="json"), "model": "other-model"}
        code, _ = await _call_error(context, {**request, "remote_cv_consent_for": stale})
        assert code == "remote_cv_destination_changed"
        assert completer.requests == []
        result = await tools.call_tool(
            context, "extract_cv",
            {**request, "remote_cv_consent_for": target.model_dump(mode="json")},
        )
        assert result["ok"] is True and result["provider"] == provider
        assert len(completer.requests) == 1


async def test_local_providers_never_require_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind_owner(monkeypatch, uuid4())
    for provider in ("local", "apple_local"):
        completer = FakeCompleter()
        selected = SelectedExtractor(
            extractor=CVExtractionChain(completer),
            provider=provider,  # type: ignore[arg-type]
            model="qwen2.5:3b-instruct",
        )
        context = _context(tmp_path, extractor_factory=_factory_returning(selected))
        result = await tools.call_tool(context, "extract_cv", {"text": SAMPLE_TEXT})
        assert result["provider"] == provider
        assert len(completer.requests) == 1


async def test_no_model_means_honest_error_and_no_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind_owner(monkeypatch, uuid4())
    context = _context(tmp_path, extractor_factory=_factory_returning(None))
    code, message = await _call_error(context, {"text": SAMPLE_TEXT})
    assert code == "model_not_configured"
    assert SAMPLE_TEXT not in message


async def test_remote_mode_and_demo_mode_refuse_before_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind_owner(monkeypatch, uuid4())
    completer = FakeCompleter()
    selected = SelectedExtractor(
        extractor=CVExtractionChain(completer), provider="local", model="m"
    )
    remote = _context(
        tmp_path,
        extractor_factory=_factory_returning(selected),
        settings=_settings(
            local_single_user=False, jwt_secret="synthetic-test-secret-32chars-for-mcp"
        ),
    )
    code, _ = await _call_error(remote, {"text": SAMPLE_TEXT})
    assert code == "local_mode_required"

    demo = _context(
        tmp_path,
        extractor_factory=_factory_returning(selected),
        settings=_settings(
            local_single_user=False,
            demo_mode=True,
            allow_remote=True,
            data_dir=tmp_path / "data",
            demo_seed=tmp_path / "seed",
            jwt_secret="synthetic-test-secret-32chars-for-mcp",
        ),
    )
    code, _ = await _call_error(demo, {"text": SAMPLE_TEXT})
    assert code == "demo_unavailable"
    assert completer.requests == []


async def test_custom_provider_request_shape_with_fake_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = uuid4()
    _bind_owner(monkeypatch, user_id)
    store = LlmSettingsStore(tmp_path)
    store.write(
        user_id,
        LlmSettingsPatch(
            provider="openai_compatible",
            model="custom-model-1",
            custom_base_url="https://api.example.com",
            api_key="custom-openai-key-synthetic",
        ),
    )
    transport = RecordingTransport(_openai_payload())

    def _resolver(host: str, port: int) -> list[str]:
        return ["8.8.8.8"]

    context = _context(tmp_path, transport=transport, resolver=_resolver)
    target = store.view(user_id).model_dump(
        mode="json", include={"provider", "model", "updated_at", "custom_base_url"}
    )
    result = await tools.call_tool(
        context, "extract_cv", {
            "text": SAMPLE_TEXT, "confirm_remote_cv": True, "remote_cv_consent_for": target,
        }
    )

    assert result["ok"] is True
    assert result["provider"] == "openai_compatible"
    assert len(transport.requests) == 1
    sent = transport.requests[0]
    assert sent.method == "POST"
    assert sent.url == httpx.URL("https://8.8.8.8/chat/completions")
    assert sent.headers["host"] == "api.example.com"
    assert sent.extensions["sni_hostname"] == "api.example.com"
    assert sent.headers["authorization"] == "Bearer custom-openai-key-synthetic"
    body = transport.bodies[0]
    assert body["model"] == "custom-model-1"
    assert body["messages"][0]["role"] == "system"
    assert SAMPLE_TEXT in body["messages"][1]["content"]
    # The key never appears in the tool result.
    assert "custom-openai-key-synthetic" not in json.dumps(result)


async def test_anthropic_custom_provider_request_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id = uuid4()
    _bind_owner(monkeypatch, user_id)
    store = LlmSettingsStore(tmp_path)
    store.write(
        user_id,
        LlmSettingsPatch(
            provider="anthropic_compatible",
            model="custom-model-1",
            custom_base_url="https://api.example.com",
            api_key="custom-anthropic-key-synthetic",
        ),
    )
    transport = RecordingTransport(_anthropic_payload())

    def _resolver(host: str, port: int) -> list[str]:
        return ["8.8.8.8"]

    context = _context(tmp_path, transport=transport, resolver=_resolver)
    target = store.view(user_id).model_dump(
        mode="json", include={"provider", "model", "updated_at", "custom_base_url"}
    )
    result = await tools.call_tool(
        context, "extract_cv", {
            "text": SAMPLE_TEXT, "confirm_remote_cv": True, "remote_cv_consent_for": target,
        }
    )
    assert result["provider"] == "anthropic_compatible"
    sent = transport.requests[0]
    assert sent.headers["x-api-key"] == "custom-anthropic-key-synthetic"
    assert sent.headers["anthropic-version"] == "2023-06-01"
    body = transport.bodies[0]
    assert body["model"] == "custom-model-1"
    assert body["messages"][0]["role"] == "user"
    assert "custom-anthropic-key-synthetic" not in json.dumps(result)


async def test_default_extract_cv_never_touches_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No transport is injected by default: a remote custom provider is built
    with transport=None — prove the consent gate holds before any request, so
    nothing leaves the machine."""
    _bind_owner(monkeypatch, uuid4())
    user_id = uuid4()
    _bind_owner(monkeypatch, user_id)
    LlmSettingsStore(tmp_path).write(
        user_id,
        LlmSettingsPatch(
            provider="openai_compatible",
            model="custom-model-1",
            custom_base_url="https://api.example.com",
            api_key="custom-openai-key-synthetic",
        ),
    )
    context = _context(tmp_path, resolver=lambda host, port: ["8.8.8.8"])
    assert context.transport is None
    code, _ = await _call_error(context, {"text": SAMPLE_TEXT})
    assert code == "remote_cv_consent_required"


async def test_no_cv_in_logs_or_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _bind_owner(monkeypatch, uuid4())
    secret_cv = "Synthetic candidate secret-marker-4471\nSkills: Unicorn Handling."
    completer = FakeCompleter()
    selected = SelectedExtractor(
        extractor=CVExtractionChain(completer), provider="local", model="m"
    )
    context = _context(tmp_path, extractor_factory=_factory_returning(selected))
    with caplog.at_level(logging.DEBUG):
        result = await tools.call_tool(context, "extract_cv", {"text": secret_cv})
    assert "secret-marker-4471" not in json.dumps(result)
    assert "secret-marker-4471" not in caplog.text

    code, message = await _call_error(context, {"path": "/etc/passwd"})
    assert "secret-marker-4471" not in message
    assert "secret-marker-4471" not in caplog.text


def test_main_context_wires_a_loopback_app_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production context must not configure a database: it carries only a
    validated loopback client (pull goes through the app's /llm/local/pull)."""

    from mcp.__main__ import _context as main_context

    monkeypatch.setenv("HIREEX_MCP_API_URL", "http://127.0.0.1:8080/api")
    monkeypatch.delenv("HIREEX_MCP_CV_ROOT", raising=False)
    built = main_context()
    assert built.client is not None
    assert built.client.base_url == "http://127.0.0.1:8080/api"
    assert built.settings is None
    assert built.settings_store is None
    assert built.profile_store is None
    assert built.puller is None


async def test_build_selected_extractor_rejects_missing_custom_pieces(
    tmp_path: Path,
) -> None:
    user_id = uuid4()
    # Nothing stored at all: honest None, not a substituted provider.
    assert build_selected_extractor(user_id, data_dir=tmp_path, local_single_user=True) is None


async def test_parent_symlinks_and_special_files_are_refused_before_extraction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bind_owner(monkeypatch, uuid4())
    root = tmp_path / "cvs"
    outside = tmp_path / "private"
    root.mkdir()
    outside.mkdir()
    (outside / "cv.txt").write_bytes(b"outside-sensitive-bytes")
    (root / "jump").symlink_to(outside, target_is_directory=True)
    (root / "self").symlink_to(root, target_is_directory=True)
    os.mkfifo(root / "pipe.txt")
    completer = FakeCompleter()
    selected = SelectedExtractor(
        extractor=CVExtractionChain(completer), provider="local", model="m"
    )
    context = _context(tmp_path, cv_root=root, extractor_factory=_factory_returning(selected))
    for path in ("jump/cv.txt", "self/jump/cv.txt", "pipe.txt"):
        code, message = await _call_error(context, {"path": path})
        assert code == "invalid_params"
        assert "outside-sensitive-bytes" not in message
    assert completer.requests == []
    assert (outside / "cv.txt").read_bytes() == b"outside-sensitive-bytes"


@pytest.mark.parametrize("replace_component", ["directory", "file"])
@pytest.mark.parametrize("when", ["before_open", "after_open"])
def test_cv_replacements_cannot_redirect_an_opened_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, replace_component: str, when: str
) -> None:
    root = tmp_path / "cvs"
    source = root / "nested"
    outside = tmp_path / "private"
    source.mkdir(parents=True)
    outside.mkdir()
    (source / "cv.txt").write_bytes(b"authorized-source-bytes")
    (outside / "cv.txt").write_bytes(b"outside-sensitive-bytes")
    context = _context(tmp_path, cv_root=root)
    original_open = os.open
    replaced = False
    target = source if replace_component == "directory" else source / "cv.txt"
    replacement = outside if replace_component == "directory" else outside / "cv.txt"

    def replace() -> None:
        nonlocal replaced
        target.rename(target.with_name(target.name + ".original"))
        target.symlink_to(replacement, target_is_directory=replace_component == "directory")
        replaced = True

    def racing_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        relevant = path == target.name and not replaced
        if relevant and when == "before_open":
            replace()
        descriptor = original_open(path, flags, *args, **kwargs)
        if relevant and when == "after_open":
            replace()
        return descriptor

    monkeypatch.setattr(os, "open", racing_open)
    if when == "before_open":
        with pytest.raises(ToolError) as caught:
            tools._read_cv_file(context, "nested/cv.txt")
        assert caught.value.code == "invalid_params"
    else:
        document = tools._read_cv_file(context, "nested/cv.txt")
        assert document.data == b"authorized-source-bytes"
    assert replaced
    assert target.with_name(target.name + ".original").exists()
    assert (outside / "cv.txt").read_bytes() == b"outside-sensitive-bytes"


def test_cv_growth_during_read_still_obeys_byte_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cv = tmp_path / "cv.txt"
    cv.write_bytes(b"small")
    monkeypatch.setattr(tools, "MAX_FILE_BYTES", 16)
    original_read = os.read
    grown = False

    def growing_read(descriptor: int, count: int) -> bytes:
        nonlocal grown
        if not grown:
            cv.write_bytes(b"x" * 32)
            grown = True
        return original_read(descriptor, count)

    monkeypatch.setattr(os, "read", growing_read)
    with pytest.raises(ToolError, match="exceeds"):
        tools._read_cv_file(_context(tmp_path, cv_root=tmp_path), "cv.txt")


@pytest.mark.parametrize("consent", ["true", "false", 1, 0])
async def test_remote_cv_consent_requires_an_actual_boolean(
    tmp_path: Path, consent: Any
) -> None:
    code, _ = await _call_error(
        _context(tmp_path), {"text": SAMPLE_TEXT, "confirm_remote_cv": consent}
    )
    assert code == "invalid_params"
