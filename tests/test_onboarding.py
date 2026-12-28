from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from starlette.requests import Request

from app.auth import identity
from app.config import Settings
from app.main import create_app
from app.profile_store import ProfileLimitError, ProfileSnapshot, ProfileStore
from app.routes.llm import router as llm_router
from app.routes.onboarding import (
    MAX_ENCODED_FILE_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_TOTAL_BYTES,
    ExtractionRequest,
    ExtractionTimeout,
    OnboardingDraftStore,
)
from app.routes.onboarding import router as onboarding_router
from app.routes.profile_import import router as profile_router
from app.routes.settings import router as settings_router
from app.settings_store import SettingsStore, UserSettings
from app.tables.identity import User
from domain.llm import (
    APPLE_LOCAL_TOKEN_ENV,
    APPLE_LOCAL_URL_ENV,
    DEFAULT_APPLE_LOCAL_MODEL,
    DEFAULT_OWN_KEY_MODEL,
    OPENROUTER_ENDPOINT,
    LlmSettingsPatch,
    LlmSettingsStore,
)
from domain.onboarding import OnboardingDraft
from domain.profile import CandidateProfile
from domain.sources.registry import (
    AdapterEntry,
    adapter_names,
    register_adapter,
    unregister_adapter,
)
from test_identity_db import APP_ROLE, _create_user
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

LOCAL_BASE_URL = "http://localhost"
AUTH_BASE_URL = "http://hireex.ai"
AUTH_SECRET = "onboarding-test-secret-" + "s" * 32
CACHE_HEADERS = "no-store"


@pytest.fixture
async def onboarding_database(identity_database: str) -> AsyncIterator[str]:
    engine = create_async_engine(identity_database, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON user_settings TO {APP_ROLE}")
            )
            await connection.execute(
                text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON user_profiles TO {APP_ROLE}")
            )
    finally:
        await engine.dispose()
    yield identity_database


class FakeExtractor:
    """Synthetic extraction boundary that records exactly what it receives."""

    def __init__(
        self,
        *,
        result: Mapping[str, object] | None = None,
        error: BaseException | None = None,
    ) -> None:
        self.result = result if result is not None else {"full_name": "Synthetic Candidate"}
        self.error = error
        self.calls: list[ExtractionRequest] = []

    async def extract(self, request: ExtractionRequest) -> Mapping[str, object]:
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        return self.result


class PausingExtractor:
    """Extractor that holds the request at the model boundary until released."""

    def __init__(self, result: Mapping[str, object]) -> None:
        self.result = result
        self.calls = 0
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def extract(self, request: ExtractionRequest) -> Mapping[str, object]:
        self.calls += 1
        self.started.set()
        await self.release.wait()
        return self.result


class HangingRefresh:
    """Embedding hook that reports cancellation instead of blocking forever."""

    def __init__(self) -> None:
        self.calls = 0
        self.cancelled = False
        self.started = asyncio.Event()

    async def __call__(self, user_id: UUID, profile: object) -> None:
        self.calls += 1
        self.started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class HangingExtractor:
    """Extractor that never finishes until the route cancels it."""

    def __init__(self) -> None:
        self.calls = 0
        self.cancelled = False

    async def extract(self, request: ExtractionRequest) -> Mapping[str, object]:
        self.calls += 1
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return {"full_name": "unreachable"}


def _lite_app(database_url: str, data_dir: Path) -> object:
    return create_app(
        Settings(database_url=database_url, data_dir=data_dir),
        require_web=False,
    )


def _authenticated_app(
    database_url: str,
    data_dir: Path,
    users: Mapping[str, UUID],
) -> object:
    async def verifier(request: Request, session: object) -> User | None:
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


def _file(name: str, content: bytes) -> dict[str, str]:
    return {"name": name, "content_base64": base64.b64encode(content).decode("ascii")}


def _synthetic_pdf(lines: list[str]) -> bytes:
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



async def _client(app: object, base_url: str = LOCAL_BASE_URL) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base_url)


def _error_codes(response: httpx.Response) -> list[str]:
    """Read codes from either a status envelope or a 422 detail envelope."""

    body = response.json()
    if "detail" in body and isinstance(body["detail"], Mapping):
        return [item["code"] for item in body["detail"]["errors"]]
    draft = body.get("draft") or {}
    return [item["code"] for item in draft.get("errors", [])]


async def _account_id(client: httpx.AsyncClient) -> UUID:
    return UUID((await client.get("/api/account")).json()["id"])


async def test_onboarding_limits_recovery_and_skip(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    extractor = FakeExtractor()
    app.state.onboarding_extractor = extractor

    async with await _client(app) as client:
        # More than six files is refused before any extraction is attempted.
        seven = await client.post(
            "/api/onboarding/extract",
            json={"files": [_file(f"cv{index}.txt", b"x") for index in range(MAX_FILES + 1)]},
        )
        assert seven.status_code == 422
        assert seven.headers["cache-control"] == CACHE_HEADERS
        assert "too_many_files" in _error_codes(seven)

        # A single document above 10 MiB is refused.
        oversized = await client.post(
            "/api/onboarding/extract",
            json={"files": [_file("cv.txt", b"a" * (MAX_FILE_BYTES + 1))]},
        )
        assert oversized.status_code == 422
        assert "too_large" in _error_codes(oversized)

        # A combined total above 10 MiB is refused even when each file is small.
        each = b"a" * (MAX_TOTAL_BYTES // 2 + 1)
        combined = await client.post(
            "/api/onboarding/extract",
            json={"files": [_file("one.txt", each), _file("two.txt", each)]},
        )
        assert combined.status_code == 422
        assert "total_too_large" in _error_codes(combined)

        # Unsupported formats and empty text are per-file recoverable errors.
        unsupported = await client.post(
            "/api/onboarding/extract", json={"files": [_file("cv.exe", b"binary")]}
        )
        assert unsupported.status_code == 200
        assert "unsupported_type" in _error_codes(unsupported)
        assert set(unsupported.json()["recovery"]) == {"paste", "manual"}
        assert unsupported.json()["draft"] is not None

        empty = await client.post(
            "/api/onboarding/extract", json={"files": [_file("cv.txt", b"")]}
        )
        assert empty.status_code == 200
        assert "empty" in _error_codes(empty)
        assert set(empty.json()["recovery"]) == {"paste", "manual"}

        # A model timeout is recoverable and keeps the submitted work in a draft.
        extractor.error = ExtractionTimeout()
        timed_out = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", b"Synthetic backend engineer.")],
                "provider": "ollama",
                "model": "llama3",
            },
        )
        assert timed_out.status_code == 200
        assert "timeout" in _error_codes(timed_out)
        restored = await client.get("/api/onboarding/draft")
        assert restored.status_code == 200
        assert restored.json()["draft"] is not None
        assert restored.json()["draft"]["paste_text"] == "Synthetic backend engineer."

        # An empty/mismatched extraction result is also recoverable, not a success.
        extractor.error = None
        extractor.result = {}
        mismatch = await client.post(
            "/api/onboarding/extract",
            json={"text": "Synthetic backend engineer.", "provider": "ollama"},
        )
        assert mismatch.status_code == 200
        assert "mismatch" in _error_codes(mismatch)
        assert mismatch.json()["draft"] is not None

        owner_id = await _account_id(client)

    # Draft files are per-user and disappear after the 24 hour lifetime.
    clock = [datetime(2026, 1, 1, 12, tzinfo=UTC)]
    app.state.onboarding_store = OnboardingDraftStore(
        data_dir, clock=lambda: clock[0]
    )
    async with await _client(app) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", b"Synthetic backend engineer.")],
                "provider": "ollama",
            },
        )
        assert extracted.status_code == 200
        assert extracted.json()["draft"] is not None
        assert extracted.json()["ready"] is False
        draft_path = data_dir / str(owner_id) / "onboarding.json"
        assert draft_path.is_file()

        clock[0] = clock[0] + timedelta(hours=24, seconds=1)
        expired = await client.get("/api/onboarding/draft")
        assert expired.status_code == 200
        assert expired.json()["draft"] is None
        assert not draft_path.exists()

        # All-skip completes onboarding with clearly marked sample data.
        skipped = await client.post(
            "/api/onboarding/skip", json={"steps": ["profile", "sources", "ai"]}
        )
        assert skipped.status_code == 200
        body = skipped.json()
        assert body["initialized"] is True
        assert body["ready"] is True
        assert body["needs_onboarding"] is False
        assert body["sample_data"] is True
        assert body["draft"] is None
        assert "sample" in body["sample_profile"]["full_name"].lower()
        assert "sample" in body["sample_profile"]["headline"].lower()

        settings = await client.get("/api/settings")
        assert settings.json()["onboarding"]["initialized"] is True
        assert settings.json()["onboarding"]["skipped_steps"] == ["profile", "sources", "ai"]

        reopened = await client.get("/api/onboarding/draft")
        assert reopened.json()["initialized"] is True
        assert reopened.json()["needs_onboarding"] is False
        assert reopened.json()["draft"] is None

    reopened_app = _lite_app(onboarding_database, data_dir)
    async with await _client(reopened_app) as client:
        again = await client.get("/api/onboarding/draft")
        assert again.status_code == 200
        assert again.json()["initialized"] is True
        assert again.json()["needs_onboarding"] is False
        assert again.json()["draft"] is None


async def test_commit_persists_profile_settings_and_survives_embedding_failure(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    extractor = FakeExtractor(
        result={
            "full_name": "Synthetic Candidate",
            "headline": "Backend engineer",
            "role_titles": ["Backend Engineer"],
            "locations": ["Tel Aviv"],
            "work_modes": ["remote", "hybrid"],
            "salary": {
                "minimum": 10000,
                "maximum": 15000,
                "currency": "ILS",
                "period": "month",
            },
            "health": {"medications": ["private"]},
            "personality": {"traits": ["private"]},
        }
    )
    app.state.onboarding_extractor = extractor
    refresh_calls: list[UUID] = []

    async def failing_refresh(user_id: UUID, profile: object) -> None:
        refresh_calls.append(user_id)
        raise RuntimeError("synthetic embedding outage")

    app.state.onboarding_embedding_refresh = failing_refresh

    async with await _client(app) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", b"Synthetic backend engineer profile.")],
                "provider": "ollama",
                "model": "llama3",
            },
        )
        assert extracted.status_code == 200
        assert extracted.json()["draft"]["extraction_status"] == "ok"
        assert "health" not in extracted.text
        assert "personality" not in extracted.text

        owner_id = await _account_id(client)
        committed = await client.post(
            "/api/onboarding/commit",
            json={
                "profile": {
                    "full_name": "Synthetic Candidate",
                    "headline": "Senior backend engineer",
                    "role_titles": ["Staff Engineer"],
                    "locations": ["Tel Aviv", "Remote"],
                    "work_modes": ["remote"],
                    "salary": {
                        "minimum": 20000,
                        "maximum": 24000,
                        "currency": "ILS",
                        "period": "month",
                    },
                },
                "sources": {"greenhouse": True},
                "provider": "ollama",
                "model": "llama3",
                "completed_steps": ["profile", "sources", "ai"],
                "complete": True,
            },
        )
        assert committed.status_code == 200
        body = committed.json()
        assert body["initialized"] is True
        assert body["needs_onboarding"] is False
        assert body["draft"] is None
        assert body["profile"]["headline"] == "Senior backend engineer"
        assert body["profile"]["salary"]["minimum"] == 20000
        assert refresh_calls == [owner_id]
        assert not (data_dir / str(owner_id) / "onboarding.json").exists()

    profile = await ProfileStore(data_dir).get(owner_id)
    assert profile.version == 1
    assert profile.profile.role_titles == ["Staff Engineer"]
    assert profile.profile.salary is not None
    assert profile.profile.salary.minimum == 20000
    assert "health" not in profile.profile.model_dump()
    assert "personality" not in profile.profile.model_dump()
    assert (data_dir / str(owner_id) / "profile.toml").is_file()

    settings = await SettingsStore(data_dir).get(owner_id)
    assert settings.onboarding.initialized is True
    assert settings.sources.greenhouse is True
    assert settings.onboarding.llm_provider == "ollama"
    assert settings.onboarding.llm_model == "llama3"


async def test_overlapping_extract_and_partial_commit_do_not_lose_edits(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    extractor = PausingExtractor(
        {"full_name": "Synthetic Candidate", "headline": "Extraction headline"}
    )
    app.state.onboarding_extractor = extractor
    edited = {
        "full_name": "Synthetic Candidate",
        "headline": "User review edit",
        "role_titles": ["Backend Engineer"],
    }

    async with await _client(app) as client:
        owner_id = await _account_id(client)
        extract_task = asyncio.create_task(
            client.post(
                "/api/onboarding/extract",
                json={
                    "files": [_file("cv.txt", b"Synthetic backend engineer profile.")],
                    "provider": "ollama",
                },
            )
        )
        await asyncio.wait_for(extractor.started.wait(), timeout=5)

        commit_task = asyncio.create_task(
            client.post(
                "/api/onboarding/commit",
                json={"profile": edited, "complete": False},
            )
        )
        await asyncio.sleep(0.05)
        assert commit_task.done() is False

        extractor.release.set()
        extracted, saved = await asyncio.gather(extract_task, commit_task)
        assert extracted.status_code == 200
        assert saved.status_code == 200

        draft = await client.get("/api/onboarding/draft")
        assert draft.json()["draft"] is not None
        assert draft.json()["draft"]["extracted"]["headline"] == "User review edit"
        assert draft.json()["draft"]["extracted"]["role_titles"] == ["Backend Engineer"]

        finalized = await client.post("/api/onboarding/commit", json={"profile": edited})
        assert finalized.status_code == 200
        assert (await client.get("/api/onboarding/draft")).json()["draft"] is None

    saved_profile = await ProfileStore(data_dir).get(owner_id)
    assert saved_profile.profile.headline == "User review edit"


async def test_double_submit_does_not_duplicate_profile_versions(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    payload = {
        "profile": {
            "full_name": "Synthetic Candidate",
            "headline": "Submitted twice",
            "role_titles": ["Backend Engineer"],
        }
    }

    async with await _client(app) as client:
        owner_id = await _account_id(client)
        first, second = await asyncio.gather(
            client.post("/api/onboarding/commit", json=payload),
            client.post("/api/onboarding/commit", json=payload),
        )
        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json()["profile_version"] == 1
        assert second.json()["profile_version"] == 1
        assert (await client.get("/api/onboarding/draft")).json()["draft"] is None

    saved = await ProfileStore(data_dir).get(owner_id)
    assert saved.version == 1
    assert saved.profile.headline == "Submitted twice"
    assert (await SettingsStore(data_dir).get(owner_id)).onboarding.initialized is True


async def test_oversized_escaped_paste_returns_422_and_preserves_previous_draft(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    app.state.onboarding_extractor = FakeExtractor()

    async with await _client(app) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", b"Synthetic existing profile.")],
                "provider": "ollama",
            },
        )
        assert extracted.status_code == 200
        before = (await client.get("/api/onboarding/draft")).json()["draft"]

        expanded = "\x01" * (4 * 1024 * 1024)
        oversized = await client.post(
            "/api/onboarding/extract", json={"text": expanded, "provider": "none"}
        )
        assert oversized.status_code == 422
        assert oversized.json()["detail"]["error"] == "draft_too_large"

        after = (await client.get("/api/onboarding/draft")).json()["draft"]
        assert after == before


async def test_onboarding_validation_errors_are_no_store(
    onboarding_database: str, tmp_path: Path
) -> None:
    app = _lite_app(onboarding_database, tmp_path / "users")
    async with await _client(app) as client:
        response = await client.post(
            "/api/onboarding/extract", json={"files": "not-a-list"}
        )
    assert response.status_code == 422
    assert response.headers["cache-control"] == CACHE_HEADERS


async def test_mixed_pdf_and_text_are_parsed_locally_before_model(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    extractor = FakeExtractor(
        result={"full_name": "Synthetic Candidate", "headline": "From text"}
    )
    app.state.onboarding_extractor = extractor

    async with await _client(app) as client:
        response = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [
                    _file("cv.pdf", _synthetic_pdf(["Synthetic Binary Marker"])),
                    _file("cv.txt", b"Synthetic text profile."),
                ],
                "provider": "ollama",
            },
        )

    assert response.status_code == 200
    body = response.json()
    assert body["draft"]["extraction_status"] == "ok"
    assert body["draft"]["extracted"]["headline"] == "From text"
    assert not [
        item for item in body["draft"]["errors"] if item["code"] == "extraction_unavailable"
    ]
    # Binary parsing is local: only concatenated extracted text reaches the model.
    assert len(extractor.calls) == 1
    text = extractor.calls[0].text
    assert "Synthetic Binary Marker" in text
    assert "Synthetic text profile." in text
    assert "cv.pdf" not in text
    assert "%PDF" not in text


async def test_implicit_default_provider_does_not_complete_ai_step(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    extractor = FakeExtractor()
    app.state.onboarding_extractor = extractor

    async with await _client(app) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            json={"files": [_file("cv.txt", b"Synthetic text profile.")]},
        )
        assert extracted.status_code == 200
        assert extractor.calls == []
        draft = extracted.json()["draft"]
        assert draft["llm_provider"] is None
        assert draft["provider_selected"] is False

        committed = await client.post(
            "/api/onboarding/commit",
            json={
                "profile": {
                    "full_name": "Synthetic Candidate",
                    "headline": "Manual without AI choice",
                }
            },
        )
        assert committed.status_code == 200
        owner_id = await _account_id(client)

    settings = await SettingsStore(data_dir).get(owner_id)
    assert settings.onboarding.completed_steps == ["profile"]
    assert settings.onboarding.llm_provider is None
    assert settings.onboarding.llm_model is None
    assert settings.onboarding.initialized is True


async def test_naive_or_corrupt_expiry_clears_draft_instead_of_failing(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)

    async with await _client(app) as client:
        owner_id = await _account_id(client)
        draft_path = data_dir / str(owner_id) / "onboarding.json"
        draft_path.parent.mkdir(parents=True, exist_ok=True)
        draft_path.write_text(
            json.dumps({"expires_at": "2020-01-01T00:00:00"}), encoding="utf-8"
        )

        naive = await client.get("/api/onboarding/draft")
        assert naive.status_code == 200
        assert naive.json()["draft"] is None
        assert not draft_path.exists()

        draft_path.write_text(
            json.dumps({"expires_at": "not-a-date"}), encoding="utf-8"
        )
        corrupt = await client.get("/api/onboarding/draft")
        assert corrupt.status_code == 200
        assert corrupt.json()["draft"] is None
        assert not draft_path.exists()


async def test_profile_limit_error_preserves_review_edit_in_draft(
    onboarding_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    app.state.onboarding_extractor = FakeExtractor(
        result={"full_name": "Synthetic Candidate", "headline": "Extracted headline"}
    )

    async with await _client(app) as client:
        owner_id = await _account_id(client)
        extracted = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", b"Synthetic profile.")],
                "provider": "ollama",
            },
        )
        assert extracted.status_code == 200

        async def fail_replace(
            user_id: UUID, profile: object, expected_version: int | None = None
        ) -> object:
            raise ProfileLimitError("synthetic profile too large")

        monkeypatch.setattr(app.state.profile_store, "replace", fail_replace)
        rejected = await client.post(
            "/api/onboarding/commit",
            json={
                "profile": {
                    "full_name": "Synthetic Candidate",
                    "headline": "Review edit kept after limit error",
                    "role_titles": ["Backend Engineer"],
                }
            },
        )
        assert rejected.status_code == 422
        assert rejected.json()["detail"]["errors"][0]["code"] == "profile_too_large"

        preserved = await client.get("/api/onboarding/draft")
        assert preserved.json()["draft"]["extracted"]["headline"] == (
            "Review edit kept after limit error"
        )
        assert preserved.json()["draft"]["extracted"]["role_titles"] == [
            "Backend Engineer"
        ]

    assert (await ProfileStore(data_dir).get(owner_id)).version == 0


async def test_settings_failure_without_profile_writing_does_not_claim_profile_saved(
    onboarding_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)

    async with await _client(app) as client:
        owner_id = await _account_id(client)
        store = app.state.settings_store

        async def failing_update(user_id: UUID, patch: object) -> object:
            raise RuntimeError("synthetic settings outage")

        monkeypatch.setattr(store, "update", failing_update)
        failed = await client.post(
            "/api/onboarding/commit", json={"sources": {"greenhouse": True}}
        )
        assert failed.status_code == 503
        detail = failed.json()["detail"]
        assert detail["error"] == "onboarding_settings_pending"
        assert "No profile data was written" in detail["detail"]
        assert "Profile data is saved" not in detail["detail"]

    assert (await ProfileStore(data_dir).get(owner_id)).version == 0


async def test_embedding_refresh_is_bounded_and_commit_remains_durable(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    refresh = HangingRefresh()
    app.state.onboarding_embedding_refresh = refresh
    app.state.onboarding_embedding_timeout = 0.05

    async with await _client(app) as client:
        started = time.monotonic()
        response = await asyncio.wait_for(
            client.post(
                "/api/onboarding/commit",
                json={
                    "profile": {
                        "full_name": "Synthetic Candidate",
                        "headline": "Committed despite a hanging embedding hook",
                    }
                },
            ),
            timeout=5,
        )
        elapsed = time.monotonic() - started
        owner_id = await _account_id(client)

    assert elapsed < 5
    assert response.status_code == 200
    assert response.json()["initialized"] is True
    assert response.json()["profile_version"] == 1
    assert refresh.started.is_set()
    assert refresh.calls == 1
    assert refresh.cancelled is True

    profile = await ProfileStore(data_dir).get(owner_id)
    assert profile.version == 1
    assert profile.profile.headline == "Committed despite a hanging embedding hook"
    assert (await SettingsStore(data_dir).get(owner_id)).onboarding.initialized is True
    assert not (data_dir / str(owner_id) / "onboarding.json").exists()


async def test_commit_defaults_to_finalize_and_supports_manual_path(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)

    async with await _client(app) as client:
        committed = await client.post(
            "/api/onboarding/commit",
            json={
                "profile": {
                    "full_name": "Manual Candidate",
                    "headline": "Manual entry without extraction",
                    "role_titles": ["Product Manager"],
                    "locations": ["Haifa"],
                    "work_modes": ["hybrid"],
                },
                "completed_steps": ["profile", "sources", "ai"],
            },
        )
        assert committed.status_code == 200
        body = committed.json()
        assert body["initialized"] is True
        assert body["needs_onboarding"] is False
        assert body["draft"] is None
        assert body["profile"]["headline"] == "Manual entry without extraction"
        owner_id = await _account_id(client)

    profile = await ProfileStore(data_dir).get(owner_id)
    assert profile.version == 1
    assert profile.profile.role_titles == ["Product Manager"]
    assert not (data_dir / str(owner_id) / "onboarding.json").exists()


async def test_partial_commit_persists_review_edits_across_reload(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    app.state.onboarding_extractor = FakeExtractor(
        result={"full_name": "Synthetic Candidate", "headline": "Backend engineer"}
    )

    async with await _client(app) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", b"Synthetic backend engineer profile.")],
                "provider": "ollama",
            },
        )
        assert extracted.status_code == 200
        assert extracted.json()["ready"] is False

        saved = await client.post(
            "/api/onboarding/commit",
            json={
                "profile": {
                    "full_name": "Synthetic Candidate",
                    "headline": "Edited review headline",
                    "role_titles": ["Backend Engineer"],
                    "locations": ["Tel Aviv"],
                    "work_modes": ["remote"],
                },
                "complete": False,
            },
        )
        assert saved.status_code == 200
        assert saved.json()["draft"]["extracted"]["headline"] == "Edited review headline"
        assert saved.json()["initialized"] is False

    reopened_app = _lite_app(onboarding_database, data_dir)
    async with await _client(reopened_app) as client:
        reloaded = await client.get("/api/onboarding/draft")
        assert reloaded.status_code == 200
        assert reloaded.json()["draft"]["extracted"]["headline"] == "Edited review headline"
        assert reloaded.json()["draft"]["extracted"]["role_titles"] == ["Backend Engineer"]


@pytest.mark.parametrize("with_optional_source", [False, True])
async def test_commit_accepts_full_source_map_and_resumes_without_a_model(
    onboarding_database: str, tmp_path: Path, with_optional_source: bool
) -> None:
    optional_source = "zz_onboarding_optional"
    if with_optional_source:
        register_adapter(
            AdapterEntry(
                name=optional_source,
                label="Synthetic optional source",
                description="A disabled source registered after the route was imported.",
                enabled_by_default=False,
                unavailable_reason="Synthetic fixture has no network adapter.",
            )
        )
    try:
        data_dir = tmp_path / "users"
        app = _lite_app(onboarding_database, data_dir)
        async with await _client(app) as client:
            initial = await client.get("/api/onboarding/draft")
            assert initial.status_code == 200
            sources = initial.json()["settings"]["sources"]
            assert set(sources) == set(adapter_names())
            assert sources["airtable"] is False
            assert not any(sources.values())
            if with_optional_source:
                assert sources[optional_source] is False
            sources["remoteok"] = True

            saved = await client.post(
                "/api/onboarding/commit",
                json={
                    "profile": {
                        "full_name": "Synthetic Candidate",
                        "headline": "Manually entered profile",
                    },
                    "sources": sources,
                    "provider": "none",
                    "complete": False,
                },
            )
            assert saved.status_code == 200, saved.text
            assert saved.json()["draft"]["sources"] == sources
            assert saved.json()["initialized"] is False
            owner_id = await _account_id(client)

        reopened_app = _lite_app(onboarding_database, data_dir)
        async with await _client(reopened_app) as client:
            resumed = await client.get("/api/onboarding/draft")
            assert resumed.status_code == 200
            assert resumed.json()["draft"]["sources"] == sources
            assert resumed.json()["draft"]["llm_provider"] == "none"
            assert resumed.json()["draft"]["extracted"]["headline"] == "Manually entered profile"

            committed = await client.post("/api/onboarding/commit", json={"complete": True})
            assert committed.status_code == 200, committed.text
            body = committed.json()
            assert body["initialized"] is True
            assert body["needs_onboarding"] is False
            assert body["draft"] is None
            assert body["settings"]["sources"] == sources
            assert body["settings"]["onboarding"]["llm_provider"] == "none"
            assert body["settings"]["onboarding"]["llm_model"] is None

            persisted = await client.get("/api/onboarding/draft")
            assert persisted.json()["draft"] is None
            assert persisted.json()["settings"]["sources"] == sources

        profile = await ProfileStore(data_dir).get(owner_id)
        assert profile.version == 1
        assert profile.profile.headline == "Manually entered profile"
        assert (await SettingsStore(data_dir).get(owner_id)).sources.model_dump() == sources
    finally:
        if with_optional_source:
            unregister_adapter(optional_source)


@pytest.mark.parametrize("enabled", [False, True])
async def test_commit_rejects_unregistered_source_without_changing_draft(
    onboarding_database: str, tmp_path: Path, enabled: bool
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    async with await _client(app) as client:
        original = await client.post(
            "/api/onboarding/commit",
            json={"profile": {"full_name": "Original draft"}, "complete": False},
        )
        assert original.status_code == 200
        owner_id = await _account_id(client)
        original_sources = original.json()["settings"]["sources"]
        rejected = await client.post(
            "/api/onboarding/commit",
            json={
                "profile": {"full_name": "Rejected draft"},
                "sources": {**original_sources, "zz_unregistered": enabled},
                "provider": "none",
            },
        )
        assert rejected.status_code == 422
        assert rejected.headers["cache-control"] == CACHE_HEADERS
        assert _error_codes(rejected) == ["unknown_source"]
        resumed = await client.get("/api/onboarding/draft")
        assert resumed.json()["draft"]["extracted"]["full_name"] == "Original draft"
        assert resumed.json()["settings"]["sources"] == original_sources
        assert resumed.json()["initialized"] is False
    assert (await ProfileStore(data_dir).get(owner_id)).version == 0


async def test_reset_clears_only_draft_and_keeps_profile_and_initialized_state(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    first = await _create_user()
    second = await _create_user()
    app = _authenticated_app(
        onboarding_database, data_dir, {"first": first, "second": second}
    )
    app.state.onboarding_extractor = FakeExtractor()
    profiles = ProfileStore(data_dir)
    await profiles.replace(first, CandidateProfile(full_name="Kept First"))
    await profiles.replace(second, CandidateProfile(full_name="Kept Second"))

    async with await _client(app, AUTH_BASE_URL) as client:
        for token, name in (("first", "first.txt"), ("second", "second.txt")):
            extracted = await client.post(
                "/api/onboarding/extract",
                headers={"x-test-user": token},
                json={
                    "files": [_file(name, f"Synthetic {token} profile.".encode())],
                    "provider": "ollama",
                },
            )
            assert extracted.status_code == 200
            assert extracted.json()["draft"] is not None

        reset_first = await client.post(
            "/api/onboarding/reset", headers={"x-test-user": "first"}
        )
        assert reset_first.status_code == 200
        assert reset_first.json()["draft"] is None
        assert reset_first.json()["initialized"] is False
        assert reset_first.json()["needs_onboarding"] is True

        still_second = await client.get(
            "/api/onboarding/draft", headers={"x-test-user": "second"}
        )
        assert still_second.json()["draft"] is not None
        assert (await profiles.get(first)).version == 1
        assert (await profiles.get(first)).profile.full_name == "Kept First"

        skipped = await client.post(
            "/api/onboarding/skip",
            headers={"x-test-user": "second"},
            json={"steps": ["profile", "sources", "ai"]},
        )
        assert skipped.json()["initialized"] is True

        new_draft = await client.post(
            "/api/onboarding/extract",
            headers={"x-test-user": "second"},
            json={
                "files": [_file("second.txt", b"Synthetic second profile.")],
                "provider": "ollama",
            },
        )
        assert new_draft.json()["draft"] is not None

        reset_second = await client.post(
            "/api/onboarding/reset", headers={"x-test-user": "second"}
        )
        assert reset_second.status_code == 200
        assert reset_second.json()["draft"] is None
        assert reset_second.json()["initialized"] is True
        assert reset_second.json()["needs_onboarding"] is False
        assert (await profiles.get(second)).version == 1
        assert (await profiles.get(second)).profile.full_name == "Kept Second"


async def test_route_enforces_wall_clock_extraction_timeout(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    extractor = HangingExtractor()
    app.state.onboarding_extractor = extractor
    app.state.onboarding_extraction_timeout = 0.05

    async with await _client(app) as client:
        started = time.monotonic()
        response = await asyncio.wait_for(
            client.post(
                "/api/onboarding/extract",
                json={
                    "files": [_file("cv.txt", b"Synthetic hanging profile.")],
                    "provider": "ollama",
                },
            ),
            timeout=5,
        )
        elapsed = time.monotonic() - started

    assert elapsed < 5
    assert response.status_code == 200
    assert "timeout" in _error_codes(response)
    assert set(response.json()["recovery"]) == {"paste", "manual"}
    assert response.json()["draft"]["paste_text"] == "Synthetic hanging profile."
    assert extractor.calls == 1
    assert extractor.cancelled is True


async def test_commit_conflicts_with_concurrent_profile_edit_and_preserves_draft(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    app.state.onboarding_extractor = FakeExtractor(
        result={"full_name": "Synthetic Candidate", "headline": "Original headline"}
    )

    async with await _client(app) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", b"Synthetic backend engineer profile.")],
                "provider": "ollama",
            },
        )
        assert extracted.status_code == 200
        owner_id = await _account_id(client)

        profiles = ProfileStore(data_dir)
        external = await profiles.replace(
            owner_id,
            CandidateProfile(full_name="External Edit", headline="External headline"),
        )
        assert external.version == 1

        stale = await client.post(
            "/api/onboarding/commit",
            json={
                "profile": {
                    "full_name": "Synthetic Candidate",
                    "headline": "Onboarding edit that must not win",
                    "role_titles": ["Backend Engineer"],
                }
            },
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["error"] == "profile_version_conflict"

        current = await profiles.get(owner_id)
        assert current.version == 1
        assert current.profile.full_name == "External Edit"
        assert current.profile.headline == "External headline"

        preserved = await client.get("/api/onboarding/draft")
        assert preserved.json()["draft"] is not None
        assert (
            preserved.json()["draft"]["extracted"]["headline"]
            == "Onboarding edit that must not win"
        )


async def test_manual_commit_honors_expected_profile_version(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    profiles = ProfileStore(data_dir)

    async with await _client(app) as client:
        owner_id = await _account_id(client)
        first = await profiles.replace(
            owner_id, CandidateProfile(full_name="First", headline="First headline")
        )
        assert first.version == 1
        external = await profiles.replace(
            owner_id, CandidateProfile(full_name="External", headline="External headline")
        )
        assert external.version == 2

        stale = await client.post(
            "/api/onboarding/commit",
            json={
                "profile": {
                    "full_name": "Manual",
                    "headline": "Manual stale edit",
                    "role_titles": ["Product Manager"],
                },
                "expected_profile_version": 1,
            },
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["error"] == "profile_version_conflict"

        current = await profiles.get(owner_id)
        assert current.version == 2
        assert current.profile.full_name == "External"
        preserved = await client.get("/api/onboarding/draft")
        assert preserved.json()["draft"]["extracted"]["headline"] == "Manual stale edit"


async def test_settings_failure_keeps_pending_profile_and_retry_is_idempotent(
    onboarding_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    app.state.onboarding_extractor = FakeExtractor(
        result={"full_name": "Synthetic Candidate", "headline": "Original headline"}
    )

    async with await _client(app) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", b"Synthetic backend engineer profile.")],
                "provider": "ollama",
            },
        )
        assert extracted.status_code == 200
        owner_id = await _account_id(client)

        store = app.state.settings_store
        original_update = store.update

        async def failing_update(user_id: UUID, patch: object) -> object:
            raise RuntimeError("synthetic settings outage")

        monkeypatch.setattr(store, "update", failing_update)
        payload = {
            "profile": {
                "full_name": "Synthetic Candidate",
                "headline": "Review edit that survives settings failure",
                "role_titles": ["Backend Engineer"],
            }
        }
        failed = await client.post("/api/onboarding/commit", json=payload)
        assert failed.status_code == 503
        assert failed.json()["detail"]["error"] == "onboarding_settings_pending"
        assert "Profile data is saved" in failed.json()["detail"]["detail"]

        profiles = ProfileStore(data_dir)
        after_failure = await profiles.get(owner_id)
        assert after_failure.version == 1
        assert after_failure.profile.headline == "Review edit that survives settings failure"
        assert (await SettingsStore(data_dir).get(owner_id)).onboarding.initialized is False
        pending = await client.get("/api/onboarding/draft")
        assert pending.json()["draft"]["profile_pending_settings"] is True

        monkeypatch.setattr(store, "update", original_update)
        retried = await client.post("/api/onboarding/commit", json=payload)
        assert retried.status_code == 200
        assert retried.json()["initialized"] is True
        assert retried.json()["profile_version"] == 1

        after_retry = await profiles.get(owner_id)
        assert after_retry.version == 1
        assert after_retry.profile.headline == "Review edit that survives settings failure"
        assert (await SettingsStore(data_dir).get(owner_id)).onboarding.initialized is True
        assert (await client.get("/api/onboarding/draft")).json()["draft"] is None


async def test_pending_settings_rebase_after_external_edit_and_restart(
    onboarding_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    app.state.onboarding_extractor = FakeExtractor(
        result={"full_name": "Synthetic Candidate", "headline": "Extracted headline"}
    )
    payload = {
        "profile": {
            "full_name": "Synthetic Candidate",
            "headline": "Reviewed candidate",
            "role_titles": ["Backend Engineer"],
        }
    }

    async with await _client(app) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", b"Synthetic backend engineer profile.")],
                "provider": "ollama",
            },
        )
        assert extracted.status_code == 200
        owner_id = await _account_id(client)

        store = app.state.settings_store
        original_update = store.update

        async def failing_update(user_id: UUID, patch: object) -> object:
            raise RuntimeError("synthetic settings outage")

        monkeypatch.setattr(store, "update", failing_update)
        failed = await client.post("/api/onboarding/commit", json=payload)
        assert failed.status_code == 503
        assert failed.json()["detail"]["error"] == "onboarding_settings_pending"
        monkeypatch.setattr(store, "update", original_update)

        profiles = ProfileStore(data_dir)
        assert (await profiles.get(owner_id)).version == 1
        external = await profiles.replace(
            owner_id,
            CandidateProfile(full_name="External Edit", headline="External headline"),
        )
        assert external.version == 2

        blocked = await client.post("/api/onboarding/commit", json=payload)
        assert blocked.status_code == 409
        assert blocked.json()["detail"]["error"] == "profile_version_conflict"
        still_pending = (await client.get("/api/onboarding/draft")).json()["draft"]
        assert still_pending["profile_pending_settings"] is True
        assert still_pending["profile_version"] == 1
        assert still_pending["extracted"]["headline"] == "Reviewed candidate"

    reopened_app = _lite_app(onboarding_database, data_dir)
    async with await _client(reopened_app) as client:
        durable = (await client.get("/api/onboarding/draft")).json()["draft"]
        assert durable["profile_pending_settings"] is True

        rebased = await client.post(
            "/api/onboarding/commit",
            json={**payload, "expected_profile_version": 2},
        )
        assert rebased.status_code == 200
        assert rebased.json()["initialized"] is True
        assert rebased.json()["profile_version"] == 3
        assert rebased.json()["profile"]["headline"] == "Reviewed candidate"
        assert (await client.get("/api/onboarding/draft")).json()["draft"] is None

    saved = await ProfileStore(data_dir).get(owner_id)
    assert saved.version == 3
    assert saved.profile.headline == "Reviewed candidate"
    assert saved.profile.role_titles == ["Backend Engineer"]
    assert (await SettingsStore(data_dir).get(owner_id)).onboarding.initialized is True


async def test_successful_reextraction_keeps_pending_marker_but_writes_new_candidate(
    onboarding_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    extractor = FakeExtractor(
        result={"full_name": "Synthetic Candidate", "headline": "First extraction"}
    )
    app.state.onboarding_extractor = extractor

    async with await _client(app) as client:
        assert (
            await client.post(
                "/api/onboarding/extract",
                json={
                    "files": [_file("cv.txt", b"Synthetic first profile.")],
                    "provider": "ollama",
                },
            )
        ).status_code == 200
        owner_id = await _account_id(client)
        store = app.state.settings_store
        original_update = store.update

        async def failing_update(user_id: UUID, patch: object) -> object:
            raise RuntimeError("synthetic settings outage")

        monkeypatch.setattr(store, "update", failing_update)
        first_payload = {
            "profile": {"full_name": "Synthetic Candidate", "headline": "First extraction"}
        }
        assert (
            await client.post("/api/onboarding/commit", json=first_payload)
        ).status_code == 503
        pending = (await client.get("/api/onboarding/draft")).json()["draft"]
        assert pending["profile_pending_settings"] is True
        monkeypatch.setattr(store, "update", original_update)

        extractor.result = {
            "full_name": "Synthetic Candidate",
            "headline": "Second extraction",
        }
        second = await client.post(
            "/api/onboarding/extract",
            json={"text": "Second synthetic profile.", "provider": "ollama"},
        )
        assert second.status_code == 200
        assert second.json()["draft"]["profile_pending_settings"] is True
        assert second.json()["draft"]["extracted"]["headline"] == "Second extraction"
        assert (
            second.json()["draft"]["profile_pending_candidate"]["headline"]
            == "First extraction"
        )

        committed = await client.post(
            "/api/onboarding/commit",
            json={
                "profile": {
                    "full_name": "Synthetic Candidate",
                    "headline": "Second extraction",
                }
            },
        )
        assert committed.status_code == 200
        assert committed.json()["profile_version"] == 2

    saved = await ProfileStore(data_dir).get(owner_id)
    assert saved.version == 2
    assert saved.profile.headline == "Second extraction"


async def test_failed_reextraction_preserves_previous_review_edits(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    extractor = FakeExtractor(
        result={"full_name": "Synthetic Candidate", "headline": "Original headline"}
    )
    app.state.onboarding_extractor = extractor

    async with await _client(app) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", b"Synthetic backend engineer profile.")],
                "provider": "ollama",
            },
        )
        assert extracted.status_code == 200
        saved = await client.post(
            "/api/onboarding/commit",
            json={
                "profile": {
                    "full_name": "Synthetic Candidate",
                    "headline": "Edited review headline",
                    "role_titles": ["Backend Engineer"],
                },
                "complete": False,
            },
        )
        assert saved.json()["draft"]["extracted"]["headline"] == "Edited review headline"

        extractor.error = ExtractionTimeout()
        failed = await client.post(
            "/api/onboarding/extract",
            json={"text": "New unresolved replacement text", "provider": "ollama"},
        )
        assert failed.status_code == 200
        assert "timeout" in _error_codes(failed)
        body = failed.json()
        assert body["draft"]["extracted"]["headline"] == "Edited review headline"
        assert body["draft"]["extracted"]["role_titles"] == ["Backend Engineer"]
        assert body["draft"]["paste_text"] == "New unresolved replacement text"
        assert set(body["recovery"]) == {"paste", "manual"}


async def test_upload_limits_are_preflighted_and_leave_existing_draft_untouched(
    onboarding_database: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    extractor = FakeExtractor()
    app.state.onboarding_extractor = extractor

    async with await _client(app) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", b"Synthetic existing profile.")],
                "provider": "ollama",
            },
        )
        assert extracted.status_code == 200
        before = (await client.get("/api/onboarding/draft")).json()["draft"]
        calls_before = len(extractor.calls)

        def forbidden_decode(*args: object, **kwargs: object) -> bytes:
            raise AssertionError("oversized or excessive upload must not be decoded")

        monkeypatch.setattr("app.routes.onboarding.base64.b64decode", forbidden_decode)
        too_many = await client.post(
            "/api/onboarding/extract",
            json={"files": [_file(f"{index}.txt", b"x") for index in range(MAX_FILES + 1)]},
        )
        assert too_many.status_code == 422
        assert "too_many_files" in _error_codes(too_many)

        oversized = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [
                    {
                        "name": "cv.txt",
                        "content_base64": "A" * (MAX_ENCODED_FILE_BYTES + 4),
                    }
                ]
            },
        )
        assert oversized.status_code == 422
        assert "too_large" in _error_codes(oversized)
        assert len(extractor.calls) == calls_before

        after = (await client.get("/api/onboarding/draft")).json()["draft"]
        assert after == before
        monkeypatch.undo()


async def test_two_users_cannot_restore_each_others_drafts(
    onboarding_database: str, tmp_path: Path
) -> None:
    data_dir = tmp_path / "users"
    first = await _create_user()
    second = await _create_user()
    app = _authenticated_app(
        onboarding_database, data_dir, {"first": first, "second": second}
    )
    app.state.onboarding_extractor = FakeExtractor()

    async with await _client(app, AUTH_BASE_URL) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            headers={"x-test-user": "first"},
            json={
                "files": [_file("cv.txt", b"Synthetic first-user profile.")],
                "provider": "ollama",
            },
        )
        assert extracted.status_code == 200
        assert extracted.json()["draft"] is not None

        own = await client.get("/api/onboarding/draft", headers={"x-test-user": "first"})
        assert own.json()["draft"] is not None
        assert own.json()["draft"]["files"][0]["name"] == "cv.txt"

        other = await client.get("/api/onboarding/draft", headers={"x-test-user": "second"})
        assert other.status_code == 200
        assert other.json()["draft"] is None

        other_skip = await client.post(
            "/api/onboarding/skip",
            headers={"x-test-user": "second"},
            json={"steps": ["profile", "sources", "ai"]},
        )
        assert other_skip.status_code == 200
        assert other_skip.json()["initialized"] is True

        still_own = await client.get(
            "/api/onboarding/draft", headers={"x-test-user": "first"}
        )
        assert still_own.json()["draft"] is not None
        assert (data_dir / str(first) / "onboarding.json").is_file()
        assert not (data_dir / str(second) / "onboarding.json").exists()


async def test_binary_pdf_payload_is_not_persisted_while_extraction_is_unresolved(
    onboarding_database: str, tmp_path: Path
) -> None:
    marker = b"SYNTHETIC-PDF-BYTE-MARKER-4d8e"
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    app.state.onboarding_extractor = FakeExtractor(result={"full_name": "Unused"})

    async with await _client(app) as client:
        response = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [
                    _file(
                        "cv.pdf",
                        b"%PDF-1.4\n" + marker + b"\n%%EOF\n",
                    )
                ],
                "provider": "ollama",
            },
        )
        assert response.status_code == 200
        assert response.json()["draft"] is not None
        assert {"unreadable", "empty", "mismatch"} & set(_error_codes(response))

    encoded_marker = base64.b64encode(marker)
    for path in data_dir.rglob("*"):
        if not path.is_file():
            continue
        payload = path.read_bytes()
        assert marker not in payload, path
        assert encoded_marker not in payload, path


async def test_extraction_sends_only_text_and_keeps_payload_out_of_logs_and_disk(
    onboarding_database: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "SYNTHETIC-ONBOARDING-SECRET-7f3a"
    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    extractor = FakeExtractor(result={"full_name": "Synthetic Candidate"})
    app.state.onboarding_extractor = extractor

    caplog.set_level(logging.DEBUG)
    marker = "synthetic-onboarding-log-marker-91c2"
    logging.getLogger("hireex.onboarding.test").info(marker)
    assert marker in caplog.text

    async with await _client(app) as client:
        extracted = await client.post(
            "/api/onboarding/extract",
            json={
                "files": [_file("cv.txt", f"Synthetic profile {secret}".encode())],
                "provider": "ollama",
                "model": "llama3",
            },
        )
        assert extracted.status_code == 200
        assert extracted.json()["draft"]["extraction_status"] == "ok"
        assert secret not in extracted.text

        # The production model boundary is handed text, provider, and model only.
        assert len(extractor.calls) == 1
        call = extractor.calls[0]
        assert set(vars(call)) == {"text", "provider", "model"}
        assert call.text == f"Synthetic profile {secret}"
        assert call.provider == "ollama"
        assert call.model == "llama3"

        # A successful extraction does not persist the raw document text.
        for path in data_dir.rglob("*"):
            if path.is_file():
                assert secret.encode() not in path.read_bytes(), path

        # The default none mode makes zero model calls and offers recovery.
        app.state.onboarding_extractor = FakeExtractor()
        no_model = await client.post(
            "/api/onboarding/extract",
            json={"text": f"Synthetic profile {secret}", "provider": "none"},
        )
        assert no_model.status_code == 200
        assert no_model.json()["draft"]["extraction_status"] == "recovery"
        assert "model_disabled" in _error_codes(no_model)
        assert app.state.onboarding_extractor.calls == []

    assert secret not in caplog.text
    assert "Traceback" not in caplog.text


# --------------------------------------------------------------------------- #
# Remote-CV consent: explicit flag required before any remote provider call
# --------------------------------------------------------------------------- #


class RecordingTransport(httpx.AsyncBaseTransport):
    """Fake HTTP transport: records requests, never touches the network."""

    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        self.requests.append(request)
        return httpx.Response(200, json=self.payload, request=request)


def _test_resolver(host: str, port: int) -> list[str]:
    return ["127.0.0.1"]


def _confirmed_cv(view: dict[str, object]) -> dict[str, object]:
    return {
        "confirm_remote_cv": True,
        "remote_cv_consent_for": {
            name: view[name]
            for name in (
                "provider", "model", "updated_at", "custom_base_url", "cloudflare_account_id"
            )
            if view.get(name) is not None
        },
    }


async def _current_cv_consent(client: httpx.AsyncClient) -> dict[str, object]:
    return _confirmed_cv((await client.get("/api/llm/settings")).json())


async def test_onboarding_extract_refuses_remote_provider_without_consent(
    onboarding_database: str, tmp_path: Path
) -> None:
    """422 remote_cv_consent_required before any remote call; no sticky flag."""

    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    transport = RecordingTransport(
        {
            "model": "synthetic-model-1",
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({"full_name": "Synthetic Candidate"}),
                    },
                }
            ],
            "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
        }
    )
    app.state.llm_transport = transport
    app.state.llm_resolver = _test_resolver

    async with await _client(app) as client:
        owner_id = await _account_id(client)
        from domain.llm import LlmSettingsPatch, LlmSettingsStore

        LlmSettingsStore(data_dir).write(
            owner_id,
            LlmSettingsPatch(
                provider="own_key",
                api_key="synthetic-test-key-0000",
                model="synthetic-model-1",
            ),
        )

        refused = await client.post(
            "/api/onboarding/extract",
            json={"text": "Synthetic Candidate CV text"},
        )
        assert refused.status_code == 422
        assert refused.headers["cache-control"] == "no-store"
        assert refused.json()["detail"]["error"] == "remote_cv_consent_required"
        assert transport.requests == []

        refused_false = await client.post(
            "/api/onboarding/extract",
            json={"text": "Synthetic Candidate CV text", "confirm_remote_cv": False},
        )
        assert refused_false.status_code == 422
        assert refused_false.json()["detail"]["error"] == "remote_cv_consent_required"
        assert transport.requests == []

        accepted = await client.post(
            "/api/onboarding/extract",
            json={"text": "Synthetic Candidate CV text", **await _current_cv_consent(client)},
        )
        assert accepted.status_code == 200
        assert accepted.json()["draft"]["extraction_status"] == "ok"
        assert len(transport.requests) == 1

        refused_again = await client.post(
            "/api/onboarding/extract",
            json={"text": "Synthetic Candidate CV text"},
        )
        assert refused_again.status_code == 422
        assert refused_again.json()["detail"]["error"] == "remote_cv_consent_required"
        assert len(transport.requests) == 1


async def test_onboarding_extract_custom_providers_require_consent(
    onboarding_database: str, tmp_path: Path
) -> None:
    """Both compatible protocols require confirmation of the saved endpoint."""

    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    transport = RecordingTransport(
        {
            "model": "custom-model-1",
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({"full_name": "Synthetic Candidate"}),
                    },
                }
            ],
            "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
        }
    )
    app.state.llm_transport = transport
    app.state.llm_resolver = _test_resolver

    async with await _client(app) as client:
        owner_id = await _account_id(client)
        from domain.llm import LlmSettingsPatch, LlmSettingsStore

        for provider in ("openai_compatible", "anthropic_compatible"):
            LlmSettingsStore(data_dir).write(
                owner_id,
                LlmSettingsPatch(
                    provider=provider,  # type: ignore[arg-type]
                    api_key="synthetic-test-key-0000",
                    custom_base_url="https://api.example.test/v1",
                    model="custom-model-1",
                ),
            )
            refused = await client.post(
                "/api/onboarding/extract",
                json={"text": "Synthetic Candidate CV text"},
            )
            assert refused.status_code == 422, provider
            assert refused.json()["detail"]["error"] == "remote_cv_consent_required"
            assert transport.requests == [], provider

            accepted = await client.post(
                "/api/onboarding/extract",
                json={"text": "Synthetic Candidate CV text", **await _current_cv_consent(client)},
            )
            assert accepted.status_code == 200, provider
            assert len(transport.requests) == 1, provider
            transport.requests.clear()


async def test_onboarding_extract_local_provider_needs_no_consent(
    onboarding_database: str, tmp_path: Path
) -> None:
    """Fake extractor (ollama) flow is unchanged: no flag, one call, ok."""

    data_dir = tmp_path / "users"
    app = _lite_app(onboarding_database, data_dir)
    extractor = FakeExtractor()
    app.state.onboarding_extractor = extractor

    async with await _client(app) as client:
        response = await client.post(
            "/api/onboarding/extract",
            json={"text": "Synthetic Candidate CV text", "provider": "ollama"},
        )
        assert response.status_code == 200
        assert response.json()["draft"]["extraction_status"] == "ok"
        assert len(extractor.calls) == 1


# These route tests use the real stored-model client and draft persistence.
# Identity and the unrelated database reads are supplied in memory, so the
# consent boundary can also be verified without PostgreSQL or live providers.
STORED_CV_TEXT = "Synthetic Candidate, Backend Engineer, Python, 5 years"
STORED_KEY = "synthetic-stored-model-key-0000"
STORED_MODEL = "synthetic/stored-model-1"


def _stored_model_app(data_dir: Path) -> tuple[FastAPI, UUID]:
    owner = User(id=uuid4(), is_owner=True)

    async def current_user() -> User:
        return owner

    async def settings_for(user_id: UUID) -> UserSettings:
        assert user_id == owner.id
        return UserSettings()

    async def profile_for(user_id: UUID) -> ProfileSnapshot:
        assert user_id == owner.id
        return ProfileSnapshot(profile=CandidateProfile(), version=0)

    app = FastAPI()
    app.state.settings = Settings(data_dir=data_dir)
    app.state.settings_store = SimpleNamespace(data_dir=data_dir, get=settings_for)
    app.state.profile_store = SimpleNamespace(get=profile_for)
    app.state.onboarding_store = OnboardingDraftStore(data_dir)
    app.state.llm_resolver = _test_resolver
    app.dependency_overrides[identity] = current_user
    app.include_router(onboarding_router)
    app.include_router(profile_router)
    app.include_router(settings_router)
    app.include_router(llm_router)
    return app, owner.id


def _stored_model_transport() -> RecordingTransport:
    return RecordingTransport(
        {
            "model": STORED_MODEL,
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": json.dumps({"full_name": "Synthetic Candidate"}),
                    },
                }
            ],
            "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
        }
    )


def _store_remote_model(data_dir: Path, owner_id: UUID) -> LlmSettingsStore:
    store = LlmSettingsStore(data_dir)
    store.write(
        owner_id,
        LlmSettingsPatch(provider="own_key", model=STORED_MODEL, api_key=STORED_KEY),
    )
    return store


async def test_stored_model_remote_consent_is_required_per_request(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    app, owner_id = _stored_model_app(tmp_path)
    transport = _stored_model_transport()
    app.state.llm_transport = transport
    store = _store_remote_model(tmp_path, owner_id)
    before = store.path(owner_id).read_bytes()

    async with await _client(app) as client:
        public_settings = await client.get("/api/llm/settings")
        assert public_settings.json()["provider"] == "own_key"
        assert public_settings.json()["api_key_configured"] is True
        assert STORED_KEY not in public_settings.text
        for consent in ({}, {"confirm_remote_cv": False}, {"confirm_remote_cv": True}):
            refused = await client.post(
                "/api/onboarding/extract", json={"text": STORED_CV_TEXT, **consent}
            )
            assert refused.status_code == 422
            assert refused.headers["cache-control"] == CACHE_HEADERS
            assert refused.json()["detail"]["error"] == "remote_cv_consent_required"
            assert transport.requests == []
            assert app.state.onboarding_store.load(owner_id) is None

        accepted = await client.post(
            "/api/onboarding/extract",
            json={"text": STORED_CV_TEXT, **await _current_cv_consent(client)},
        )
        assert accepted.status_code == 200
        assert accepted.json()["draft"]["extraction_status"] == "ok"
        assert accepted.json()["draft"]["extracted"]["full_name"] == "Synthetic Candidate"
        assert len(transport.requests) == 1
        sent = transport.requests[0]
        assert sent.url == httpx.URL(OPENROUTER_ENDPOINT)
        assert json.loads(sent.content)["model"] == STORED_MODEL
        assert sent.headers["authorization"] == f"Bearer {STORED_KEY}"
        draft_before = app.state.onboarding_store.path(owner_id).read_bytes()

        refused_again = await client.post(
            "/api/onboarding/extract", json={"text": STORED_CV_TEXT}
        )
        assert refused_again.status_code == 422
        assert refused_again.json()["detail"]["error"] == "remote_cv_consent_required"
        assert len(transport.requests) == 1
        assert app.state.onboarding_store.path(owner_id).read_bytes() == draft_before

    assert store.path(owner_id).read_bytes() == before
    assert STORED_KEY not in accepted.text
    assert STORED_KEY not in refused_again.text
    assert STORED_KEY not in caplog.text
    assert STORED_KEY.encode() not in draft_before
    assert b"confirm_remote_cv" not in draft_before
    assert b"remote_cv_consent_for" not in draft_before


@pytest.mark.parametrize("path", ["/api/onboarding/extract", "/api/profile/import/extract"])
@pytest.mark.parametrize("has_revision", [True, False])
async def test_stored_model_legacy_openrouter_default_requires_revision(
    tmp_path: Path, path: str, has_revision: bool
) -> None:
    app, owner_id = _stored_model_app(tmp_path)
    transport = _stored_model_transport()
    app.state.llm_transport = transport
    store = _store_remote_model(tmp_path, owner_id)
    saved = store.read(owner_id)
    legacy = saved.model_copy(
        update={"model": None, "updated_at": saved.updated_at if has_revision else None}
    )
    store.path(owner_id).write_text(legacy.model_dump_json(), encoding="utf-8")
    async with await _client(app) as client:
        public = await client.get("/api/llm/settings")
        assert public.status_code == 200
        assert STORED_KEY not in public.text
        view = public.json()
        assert view["model"] == DEFAULT_OWN_KEY_MODEL
        assert view["updated_at"] == legacy.model_dump(mode="json")["updated_at"]
        assert store.read(owner_id) == legacy
        plain = await client.get("/api/settings")
        assert "remote_cv_consent_for" not in plain.json()
        mcp_view = await client.get("/api/settings?include_cv_target=true")
        assert mcp_view.status_code == 200
        assert "pack_subscription" not in mcp_view.json()
        assert STORED_KEY not in mcp_view.text
        if has_revision:
            target = mcp_view.json()["remote_cv_consent_for"]
            assert target["model"] == view["model"]
            assert target["updated_at"] == view["updated_at"]
        else:
            assert "remote_cv_consent_for" not in mcp_view.json()
        if not has_revision:
            # A caller cannot make an unversioned configuration usable by supplying a date.
            view["updated_at"] = saved.model_dump(mode="json")["updated_at"]
        response = await client.post(path, json={"text": STORED_CV_TEXT, **_confirmed_cv(view)})
    if not has_revision:
        assert response.status_code == 409
        assert response.json()["detail"]["error"] == "remote_cv_destination_changed"
        assert transport.requests == []
        return
    assert response.status_code == 200
    assert len(transport.requests) == 1
    assert json.loads(transport.requests[0].content)["model"] == DEFAULT_OWN_KEY_MODEL


@pytest.mark.parametrize("consent", ["true", "false", 1, 0])
async def test_onboarding_extract_requires_a_strict_consent_boolean(
    tmp_path: Path, consent: object
) -> None:
    app, owner_id = _stored_model_app(tmp_path)
    transport = _stored_model_transport()
    app.state.llm_transport = transport
    store = _store_remote_model(tmp_path, owner_id)
    settings_before = store.path(owner_id).read_bytes()

    async with await _client(app) as client:
        response = await client.post(
            "/api/onboarding/extract",
            json={"text": STORED_CV_TEXT, "confirm_remote_cv": consent},
        )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert isinstance(detail, list)
    assert any(
        item["loc"] == ["body", "confirm_remote_cv"] and item["type"] == "bool_type"
        for item in detail
    )
    assert transport.requests == []
    assert app.state.onboarding_store.load(owner_id) is None
    assert store.path(owner_id).read_bytes() == settings_before


@pytest.mark.parametrize("consent", [None, False, True])
async def test_stored_model_explicit_none_preserves_settings(
    tmp_path: Path, consent: bool | None
) -> None:
    app, owner_id = _stored_model_app(tmp_path)
    transport = _stored_model_transport()
    app.state.llm_transport = transport
    store = _store_remote_model(tmp_path, owner_id)
    before = store.path(owner_id).read_bytes()
    payload: dict[str, object] = {"text": STORED_CV_TEXT, "provider": "none"}
    if consent is not None:
        payload["confirm_remote_cv"] = consent

    async with await _client(app) as client:
        response = await client.post("/api/onboarding/extract", json=payload)
        public_settings = await client.get("/api/llm/settings")

    assert response.status_code == 200
    assert response.json()["draft"]["extraction_status"] == "recovery"
    assert response.json()["draft"]["paste_text"] == STORED_CV_TEXT
    assert "model_disabled" in _error_codes(response)
    assert "model_not_configured" not in _error_codes(response)
    assert transport.requests == []
    assert store.path(owner_id).read_bytes() == before
    assert public_settings.json()["provider"] == "own_key"
    assert public_settings.json()["model"] == STORED_MODEL
    assert public_settings.json()["api_key_configured"] is True
    assert STORED_KEY not in response.text
    assert STORED_KEY not in public_settings.text


@pytest.mark.parametrize("legacy_provider", [None, "ollama", "openai"])
async def test_stored_model_overrides_stale_draft_or_request(
    tmp_path: Path, legacy_provider: str | None
) -> None:
    app, owner_id = _stored_model_app(tmp_path)
    transport = _stored_model_transport()
    app.state.llm_transport = transport
    store = _store_remote_model(tmp_path, owner_id)
    before = store.path(owner_id).read_bytes()
    app.state.onboarding_store.save(
        owner_id, OnboardingDraft(provider_selected=True, llm_provider="none")
    )
    payload: dict[str, object] = {"text": STORED_CV_TEXT}
    if legacy_provider is not None:
        payload.update(provider=legacy_provider, model="synthetic-stale-model")

    async with await _client(app) as client:
        refused = await client.post("/api/onboarding/extract", json=payload)
        assert refused.status_code == 422
        assert refused.json()["detail"]["error"] == "remote_cv_consent_required"
        assert transport.requests == []
        accepted = await client.post(
            "/api/onboarding/extract", json={**payload, **await _current_cv_consent(client)}
        )

    assert accepted.status_code == 200
    assert accepted.json()["draft"]["extraction_status"] == "ok"
    assert len(transport.requests) == 1
    assert transport.requests[0].url == httpx.URL(OPENROUTER_ENDPOINT)
    assert json.loads(transport.requests[0].content)["model"] == STORED_MODEL
    assert store.path(owner_id).read_bytes() == before


@pytest.mark.parametrize("path", ["/api/onboarding/extract", "/api/profile/import/extract"])
@pytest.mark.parametrize(
    "change",
    [
        LlmSettingsPatch(provider="own_key", model=STORED_MODEL, api_key=STORED_KEY),
        LlmSettingsPatch(model="synthetic/other-model"),
        LlmSettingsPatch(custom_base_url="https://b.example.test/v1", api_key=STORED_KEY),
        LlmSettingsPatch(num_ctx=8192),
    ],
    ids=["provider", "model", "endpoint", "revision-only"],
)
async def test_stored_model_rejects_stale_cv_consent_on_both_routes(
    tmp_path: Path, path: str, change: LlmSettingsPatch
) -> None:
    app, owner_id = _stored_model_app(tmp_path)
    transport = _stored_model_transport()
    app.state.llm_transport = transport
    store = LlmSettingsStore(tmp_path)
    store.write(
        owner_id,
        LlmSettingsPatch(
            provider="openai_compatible",
            model=STORED_MODEL,
            api_key=STORED_KEY,
            custom_base_url="https://a.example.test/v1",
        ),
    )
    async with await _client(app) as client:
        displayed = (await client.get("/api/llm/settings")).json()
        store.write(owner_id, change)
        current = (await client.get("/api/llm/settings")).json()
        assert displayed["updated_at"] != current["updated_at"]
        stale_views = [displayed]
        if change.num_ctx is None:
            # Even the new revision alone cannot authorize the old destination.
            stale_views.append({**displayed, "updated_at": current["updated_at"]})
        for stale in stale_views:
            refused = await client.post(path, json={"text": STORED_CV_TEXT, **_confirmed_cv(stale)})
            assert refused.status_code == 409
            assert refused.headers["cache-control"] == CACHE_HEADERS
            assert refused.json()["detail"]["error"] == "remote_cv_destination_changed"
            assert STORED_KEY not in refused.text and STORED_CV_TEXT not in refused.text
            assert transport.requests == []
            assert app.state.onboarding_store.load(owner_id) is None
        accepted = await client.post(path, json={"text": STORED_CV_TEXT, **_confirmed_cv(current)})
        assert accepted.status_code == 200
        assert len(transport.requests) == 1
        sent = transport.requests[0]
        assert json.loads(sent.content)["model"] == current["model"]
        if current["custom_base_url"]:
            assert sent.headers["host"] == httpx.URL(current["custom_base_url"]).host
        else:
            assert sent.url == httpx.URL(OPENROUTER_ENDPOINT)


@pytest.mark.parametrize("initial_provider", ["none", "local", "own_key"])
async def test_stored_model_is_resolved_after_settings_change(
    tmp_path: Path, initial_provider: str
) -> None:
    app, owner_id = _stored_model_app(tmp_path)
    transport = _stored_model_transport()
    app.state.llm_transport = transport
    store = LlmSettingsStore(tmp_path)
    if initial_provider == "local":
        store.write(
            owner_id,
            LlmSettingsPatch(
                provider="local", model="llama3.2", local_base_url="http://127.0.0.1:11434"
            ),
        )
    elif initial_provider == "own_key":
        _store_remote_model(tmp_path, owner_id)

    async with await _client(app) as client:
        loaded = await client.get("/api/llm/settings")
        assert loaded.json()["provider"] == initial_provider
        store.write(
            owner_id,
            LlmSettingsPatch(
                provider="own_key", model="synthetic/changed-model", api_key="synthetic-new-key"
            ),
        )
        changed = store.path(owner_id).read_bytes()
        refused = await client.post(
            "/api/onboarding/extract", json={"text": STORED_CV_TEXT, "provider": "ollama"}
        )
        assert refused.status_code == 422
        assert refused.json()["detail"]["error"] == "remote_cv_consent_required"
        assert transport.requests == []
        accepted = await client.post(
            "/api/onboarding/extract",
            json={"text": STORED_CV_TEXT, **await _current_cv_consent(client)},
        )

    assert accepted.status_code == 200
    assert accepted.json()["draft"]["extraction_status"] == "ok"
    assert len(transport.requests) == 1
    assert json.loads(transport.requests[0].content)["model"] == "synthetic/changed-model"
    assert transport.requests[0].headers["authorization"] == "Bearer synthetic-new-key"
    assert store.path(owner_id).read_bytes() == changed
    assert "synthetic-new-key" not in accepted.text


@pytest.mark.parametrize("provider", ["local", "apple_local"])
async def test_stored_model_local_and_apple_need_no_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    app, owner_id = _stored_model_app(tmp_path)
    content = json.dumps({"full_name": "Synthetic Candidate"})
    if provider == "local":
        patch = LlmSettingsPatch(
            provider="local", model="llama3.2", local_base_url="http://127.0.0.1:11434"
        )
        transport = RecordingTransport(
            {
                "model": "llama3.2", "done": True, "done_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        )
    else:
        monkeypatch.setenv(APPLE_LOCAL_URL_ENV, "http://127.0.0.1:11435")
        monkeypatch.setenv(APPLE_LOCAL_TOKEN_ENV, "synthetic-companion-key")
        patch = LlmSettingsPatch(provider="apple_local")
        transport = RecordingTransport({"version": 1, "content": content, "finish_reason": "stop"})
    app.state.llm_transport = transport
    store = LlmSettingsStore(tmp_path)
    store.write(owner_id, patch)
    before = store.path(owner_id).read_bytes()

    async with await _client(app) as client:
        response = await client.post("/api/onboarding/extract", json={"text": STORED_CV_TEXT})

    assert response.status_code == 200
    assert response.json()["draft"]["extraction_status"] == "ok"
    assert response.json()["draft"]["extracted"]["full_name"] == "Synthetic Candidate"
    assert len(transport.requests) == 1
    assert transport.requests[0].url.host == "127.0.0.1"
    assert transport.requests[0].url.path == ("/api/chat" if provider == "local" else "/complete")
    if provider == "local":
        assert json.loads(transport.requests[0].content)["model"] == "llama3.2"
        assert "authorization" not in transport.requests[0].headers
    else:
        assert store.view(owner_id).model == DEFAULT_APPLE_LOCAL_MODEL
        assert "synthetic-companion-key" not in response.text
    assert store.path(owner_id).read_bytes() == before


@pytest.mark.parametrize(
    "configuration", ["missing", "none", "missing_key", "unknown_provider", "missing_model"]
)
async def test_stored_model_unconfigured_returns_truthful_recovery(
    tmp_path: Path, configuration: str
) -> None:
    app, owner_id = _stored_model_app(tmp_path)
    transport = _stored_model_transport()
    app.state.llm_transport = transport
    store = LlmSettingsStore(tmp_path)
    if configuration == "none":
        store.write(owner_id, LlmSettingsPatch(provider="none"))
    elif configuration != "missing":
        _store_remote_model(tmp_path, owner_id)
        document = json.loads(store.path(owner_id).read_text())
        if configuration == "missing_key":
            document.update(api_key=None, api_keys={})
        elif configuration == "unknown_provider":
            document["provider"] = "future-provider"
        else:
            document.update(provider="local", model=None, local_base_url="http://127.0.0.1:11434")
        store.path(owner_id).write_text(json.dumps(document))
    path = store.path(owner_id)
    before = path.read_bytes() if path.exists() else None

    async with await _client(app) as client:
        for choice in ({}, {"provider": "openai", "model": "synthetic-fallback-model"}):
            response = await client.post(
                "/api/onboarding/extract", json={"text": STORED_CV_TEXT, **choice}
            )
            assert response.status_code == 200
            draft = response.json()["draft"]
            assert draft["extraction_status"] == "recovery"
            assert set(draft["recovery"]) == {"paste", "manual"}
            assert draft["paste_text"] == STORED_CV_TEXT
            assert "model_not_configured" in _error_codes(response)
            assert "model_disabled" not in _error_codes(response)
            messages = [
                item["message"]
                for item in draft["errors"]
                if item["code"] == "model_not_configured"
            ]
            assert messages and "Settings" in messages[0]
            assert STORED_KEY not in response.text
    assert transport.requests == []
    assert (path.read_bytes() if path.exists() else None) == before


async def test_stored_model_injected_extractor_keeps_resolved_consent(tmp_path: Path) -> None:
    app, owner_id = _stored_model_app(tmp_path)
    _store_remote_model(tmp_path, owner_id)
    extractor = FakeExtractor()
    app.state.onboarding_extractor = extractor

    async with await _client(app) as client:
        refused = await client.post(
            "/api/onboarding/extract", json={"text": STORED_CV_TEXT, "provider": "ollama"}
        )
        assert refused.status_code == 422
        assert refused.json()["detail"]["error"] == "remote_cv_consent_required"
        assert extractor.calls == []
        accepted = await client.post(
            "/api/onboarding/extract",
            json={"text": STORED_CV_TEXT, **await _current_cv_consent(client)},
        )
    assert accepted.status_code == 200
    assert accepted.json()["draft"]["extraction_status"] == "ok"
    assert len(extractor.calls) == 1
    assert extractor.calls[0].provider == "own_key"
    assert extractor.calls[0].model == STORED_MODEL


async def test_stored_model_injected_extractor_without_selection_stays_disabled(
    tmp_path: Path,
) -> None:
    app, _ = _stored_model_app(tmp_path)
    extractor = FakeExtractor()
    app.state.onboarding_extractor = extractor

    async with await _client(app) as client:
        response = await client.post("/api/onboarding/extract", json={"text": STORED_CV_TEXT})
    assert response.status_code == 200
    assert "model_disabled" in _error_codes(response)
    assert "model_not_configured" not in _error_codes(response)
    assert extractor.calls == []
