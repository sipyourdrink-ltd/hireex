"""The requested formula controls persistence and cache, using synthetic replies."""

from __future__ import annotations

import json
from uuid import uuid4

import httpx
import pytest

from app.services.scoring import score_posting
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from domain.profile import CandidateProfile
from domain.scoring import MalformedScoreOutput
from test_llm_model_cache import MemorySession, client_for, score_reply


def configured(tmp_path):
    user = uuid4()
    settings = LlmSettingsStore(tmp_path).write(
        user,
        LlmSettingsPatch(
            provider="huggingface", model="org/model:novita", api_key="synthetic-version-key"
        ),
    )
    return user, settings


async def score(session, user, settings, client, version):
    return await score_posting(
        session,
        user_id=user,
        posting_id=session.posting.id,
        profile=CandidateProfile(summary="Python engineer"),
        profile_version=1,
        settings=settings,
        client=client,
        formula_version=version,
    )


@pytest.mark.parametrize("assessment", ["omitted", None])
@pytest.mark.parametrize("existing_v1", [False, True])
async def test_v2_refuses_absent_assessment_without_writing_or_replaying(
    tmp_path, assessment, existing_v1
):
    user, settings = configured(tmp_path)
    session = MemorySession()
    if existing_v1:
        await score(session, user, settings, client_for(settings, lambda _: score_reply()), 1)
    before = session.row
    writes_before = len(session.writes)
    calls = []

    def respond(request):
        calls.append(request)
        body = score_reply().json()
        payload = json.loads(body["choices"][0]["message"]["content"])
        if assessment == "omitted":
            payload.pop("assessment")
        else:
            payload["assessment"] = None
        body["choices"][0]["message"]["content"] = json.dumps(payload)
        return httpx.Response(200, json=body)

    with pytest.raises(MalformedScoreOutput, match="assessment"):
        await score(session, user, settings, client_for(settings, respond), 2)
    assert len(calls) == 1
    assert session.row is before
    assert len(session.writes) == writes_before


async def test_v1_retains_legacy_arithmetic_and_cache_with_v2_shaped_reply(tmp_path):
    user, settings = configured(tmp_path)
    session = MemorySession()
    calls = []

    def respond(request):
        calls.append(request)
        body = score_reply().json()
        payload = json.loads(body["choices"][0]["message"]["content"])
        payload["assessment"].update(
            match_score=100.0, role_fit=10.0, stack_match=10.0,
            ai_depth=10.0, salary_potential=10.0, growth=10.0,
        )
        body["choices"][0]["message"]["content"] = json.dumps(payload)
        return httpx.Response(200, json=body)

    client = client_for(settings, respond)
    first = await score(session, user, settings, client, 1)
    repeated = await score(session, user, settings, client, 1)
    assert first == repeated
    assert len(calls) == len(session.writes) == 1
    assert first.formula_version == 1
    assert first.raw_score == first.model_fit == 80.0
    assert first.assessment == {}
    assert first.tier is None
    assert session.row.formula_version == 1
