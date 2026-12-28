"""Exact model-configuration cache isolation, using synthetic HTTP and an in-memory SQL seam."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.dialects.postgresql import Insert
from sqlalchemy.sql import Select

from app.services.scoring import build_client, score_posting
from app.tables.jobs import JobPostingRow
from app.tables.scoring import JobScoreRow
from domain.llm import LlmSettingsPatch, LlmSettingsStore, model_configuration_fingerprint
from domain.profile import CandidateProfile

TOKEN_A = "synthetic-cache-token-a"
TOKEN_B = "synthetic-cache-token-b"


def score_reply():
    content = {
        "dimensions": dict.fromkeys(["skills", "seniority", "location", "compensation"], 8.0),
        "assessment": {
            "match_score": 80.0,
            "penalty": 0.0,
            "risk": 0.0,
            "friction": 0.0,
            "role_fit": 8.0,
            "stack_match": 8.0,
            "ai_depth": 8.0,
            "salary_potential": 8.0,
            "growth": 8.0,
        },
        "reasoning": "Synthetic compatible job requirements.",
        "tailoring": "Describe relevant Python experience.",
    }
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": json.dumps(content)}, "finish_reason": "stop"}],
        },
    )


class MemorySession:
    """Capture the real SQLAlchemy upsert values without starting a database."""

    def __init__(self):
        self.row = None
        self.writes = []
        self.posting = SimpleNamespace(
            id=uuid4(),
            title="Synthetic Python job",
            company="Synthetic",
            description="Python services",
            location="Remote",
            posted_at=datetime.now(UTC),
            collected_at=datetime.now(UTC),
        )

    async def get(self, entity, key):
        assert entity in {JobScoreRow, JobPostingRow}
        return self.row if entity is JobScoreRow else self.posting

    async def scalar(self, statement):
        # This fixture models a visible, current vacancy. Database tests cover both guards.
        assert isinstance(statement, Select)
        assert self.posting.id in statement.compile().params.values()
        sql = str(statement)
        if "posting_closures" in sql:
            assert "jobicy_status" in sql
            return False
        assert "job_postings.source" in sql and "job_postings.url" in sql
        return self.posting.id

    async def execute(self, statement, params=None):
        if isinstance(statement, Insert):
            values = statement.compile().params
            self.writes.append(values)
            created_at = self.row.created_at if self.row else datetime.now(UTC)
            self.row = SimpleNamespace(**values, created_at=created_at)
        elif isinstance(statement, Select):
            return SimpleNamespace(scalar_one=lambda: self.row)
        return None  # Advisory lock: database concurrency itself has dedicated integration tests.

    async def refresh(self, row):
        assert row is self.row


def client_for(settings, responder):
    return build_client(
        settings,
        local_single_user=False,
        transport=httpx.MockTransport(responder),
        resolver=lambda h, p: ["8.8.8.8"],
    )


async def run_score(session, user, settings, client):
    return await score_posting(
        session,
        user_id=user,
        posting_id=session.posting.id,
        profile=CandidateProfile(summary="Python engineer"),
        profile_version=1,
        settings=settings,
        client=client,
        formula_version=2,
    )


@pytest.mark.parametrize(
    "provider,model,initial,changed",
    [
        (
            "openai_compatible",
            "same-model",
            {"custom_base_url": "https://first.example/v1"},
            {"custom_base_url": "https://second.example/v1"},
        ),
        (
            "cloudflare_workers_ai",
            "@cf/meta/llama-3.1-8b-instruct",
            {"cloudflare_account_id": "a" * 32},
            {"cloudflare_account_id": "b" * 32},
        ),
    ],
)
async def test_inflight_old_route_cannot_populate_new_route_cache(
    tmp_path, provider, model, initial, changed
):
    store, user = LlmSettingsStore(tmp_path), uuid4()
    original = store.write(
        user,
        LlmSettingsPatch(
            provider=provider,
            model=model,
            api_key=TOKEN_A,
            **initial,
        ),
    )
    session = MemorySession()
    started, release = asyncio.Event(), asyncio.Event()
    sent = []

    async def old_endpoint(request):
        sent.append(request)
        started.set()
        await release.wait()
        return score_reply()

    pending = asyncio.create_task(
        run_score(session, user, original, client_for(original, old_endpoint))
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        selected = store.write(user, LlmSettingsPatch(api_key=TOKEN_B, **changed))
    finally:
        release.set()
    first = await pending
    assert session.row.updated_at >= selected.updated_at
    assert session.row.model_config_fingerprint == model_configuration_fingerprint(original)
    assert session.row.model_config_fingerprint != model_configuration_fingerprint(selected)

    def new_endpoint(request):
        sent.append(request)
        return score_reply()

    client = client_for(selected, new_endpoint)
    second = await run_score(session, user, selected, client)
    repeated = await run_score(session, user, selected, client)
    assert len(sent) == 2 and len(session.writes) == 2
    assert first.model == second.model == repeated.model == model
    assert second == repeated
    assert session.row.model_config_fingerprint == model_configuration_fingerprint(selected)
    assert len(session.row.model_config_fingerprint) == 64
    assert sent[0].headers["authorization"] == f"Bearer {TOKEN_A}"
    assert sent[1].headers["authorization"] == f"Bearer {TOKEN_B}"
    if provider == "openai_compatible":
        assert sent[0].headers["host"] == "first.example"
        assert sent[1].headers["host"] == "second.example"
    else:
        assert "/" + "a" * 32 + "/" in sent[0].url.path
        assert "/" + "b" * 32 + "/" in sent[1].url.path
    assert TOKEN_A not in repr(session.writes) and TOKEN_B not in repr(session.writes)
    assert "model_config_fingerprint" not in second.model_dump()


async def test_legacy_null_digest_misses_once_then_identical_configuration_hits(tmp_path):
    user, store = uuid4(), LlmSettingsStore(tmp_path)
    settings = store.write(
        user,
        LlmSettingsPatch(
            provider="huggingface",
            model="org/model:novita",
            api_key=TOKEN_A,
        ),
    )
    sent = []

    def respond(request):
        sent.append(request)
        return score_reply()

    session, client = MemorySession(), client_for(settings, respond)
    await run_score(session, user, settings, client)
    session.row.model_config_fingerprint = None  # An existing pre-migration row.
    await run_score(session, user, settings, client)
    await run_score(session, user, settings, client)
    assert len(sent) == 2 and len(session.writes) == 2


@pytest.mark.parametrize(
    "changed",
    [
        {"model": "org/other:novita"},
        {"reasoning": "low"},
        {"num_ctx": 8192},
        {"api_keys": {"huggingface": TOKEN_B}},
    ],
)
def test_fingerprint_covers_model_controls_and_matching_credential(tmp_path, changed):
    user, store = uuid4(), LlmSettingsStore(tmp_path)
    original = store.write(
        user,
        LlmSettingsPatch(
            provider="huggingface",
            model="org/model:novita",
            api_key=TOKEN_A,
        ),
    )
    assert model_configuration_fingerprint(original) != model_configuration_fingerprint(
        original.model_copy(update=changed)
    )
    assert model_configuration_fingerprint(original) == model_configuration_fingerprint(
        original.model_copy(update={"updated_at": datetime.now(UTC)})
    )


async def test_scoring_sends_saved_context_to_ollama_and_invalidates_context_cache(tmp_path):
    user, store = uuid4(), LlmSettingsStore(tmp_path)
    selected = store.write(
        user,
        LlmSettingsPatch(
            provider="local", model="qwen2.5:7b-instruct",
            local_base_url="http://localhost:11434", num_ctx=16384,
        ),
    )
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        content = score_reply().json()["choices"][0]["message"]["content"]
        return httpx.Response(
            200,
            json={"message": {"content": content}, "done": True, "done_reason": "stop"},
        )

    client = build_client(
        selected, local_single_user=True, transport=httpx.MockTransport(respond),
        resolver=lambda host, port: ["127.0.0.1"],
    )
    session = MemorySession()
    first = await run_score(session, user, selected, client)
    assert sent[0]["options"]["num_ctx"] == 16384
    assert await run_score(session, user, selected, client) == first
    assert len(sent) == 1
    changed = store.write(user, LlmSettingsPatch(num_ctx=8192))
    await run_score(session, user, changed, client)
    assert [body["options"]["num_ctx"] for body in sent] == [16384, 8192]
    assert len(session.writes) == 2
    assert session.row.model_config_fingerprint == model_configuration_fingerprint(changed)
