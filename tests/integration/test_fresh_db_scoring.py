"""A score is written on a freshly migrated database (review B1).

Runs the real write path (``score_and_persist`` -> ``upsert_job_score``,
which always writes ``score_origin``) for one user and one listing on the
database ``alembic upgrade head`` produced. The model call runs through the
user's local mode against a mocked Ollama server, so nothing leaves the
machine. Skips when no migrated database is reachable.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from tests.integration.rls_helpers import seed_job_listing

pytestmark = pytest.mark.integration

_REPO = Path(__file__).resolve().parents[2]
_SCORE = {
    "match_score": 77,
    "penalty_score": 10,
    "risk_score": 12,
    "friction_score": 8,
    "role_fit": 8.0,
    "stack_match": 7.0,
    "ai_depth": 5.0,
    "salary_potential": 6.0,
    "growth": 7.0,
    "reasoning": "Matches the profile.",
}


def _url() -> str:
    return os.environ.get(
        "HIREEX_DATABASE__URL",
        "postgresql+asyncpg://user:pass@localhost:5432/hireex",
    )


@pytest.fixture
async def engine() -> AsyncIterator[Any]:
    eng = create_async_engine(_url(), poolclass=NullPool)
    try:
        async with eng.connect() as conn:
            migrated = await conn.execute(
                text("SELECT to_regclass('alembic_version') IS NOT NULL")
            )
            if not migrated.scalar():
                pytest.skip("run alembic upgrade head")
    except (OSError, ConnectionError) as exc:
        await eng.dispose()
        pytest.skip(f"database unreachable: {type(exc).__name__}")
    yield eng
    await eng.dispose()


@pytest.mark.asyncio
async def test_local_mode_score_is_persisted_on_a_fresh_database(
    engine: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from core.cache import redis_helper
    from core.config import get_settings
    from core.db.engine import get_session
    from core.db.rls import set_session_user
    from core.llm.backends import openrouter as ormod
    from core.profile.schema import CandidateProfile
    from core.scoring.engine import JobScorer
    from core.scoring.per_user import score_and_persist
    from flows.score import _make_llm_thunk

    user_id = uuid4()
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO users (id, email, plan) VALUES (:id, :email, 'free')"),
            {"id": str(user_id), "email": f"fresh-{user_id.hex[:8]}@lite.invalid"},
        )
        job_id = await seed_job_listing(conn, tag="fresh-db")

    monkeypatch.setattr(
        ormod,
        "load_user_settings",
        lambda *_a, **_k: {
            "backend": "ollama",
            "llm_local_base_url": "http://localhost:11434",
            "llm_local_model": "llama3.2",
        },
    )

    async def _miss(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(redis_helper.cache, "get_llm_response", _miss, raising=False)
    monkeypatch.setattr(redis_helper.cache, "set_llm_response", _miss, raising=False)
    seen: list[str] = []

    def _ollama(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        message = {"role": "assistant", "content": json.dumps(_SCORE)}
        # Ollama's native chat answer (local calls use /api/chat with num_ctx).
        assert json.loads(request.content)["options"]["num_ctx"] == 8192
        return httpx.Response(200, json={"message": message})

    backend = ormod.OpenRouterBackend(
        get_settings(),
        user_id=user_id,
        client=httpx.AsyncClient(transport=httpx.MockTransport(_ollama)),
    )
    scorer = JobScorer(
        get_settings(), backend, prompt_path=_REPO / "prompts" / "score_job.example.md"
    )
    job = {"id": job_id, "role_title": "Engineer", "company_title": "Acme"}
    try:
        async with get_session() as session:
            await set_session_user(session, str(user_id), is_admin=False)
            payload, origin = await score_and_persist(
                session,
                user_id=user_id,
                job_id=job_id,
                plan="free",
                threshold=0.95,
                shadow=True,
                llm_call=_make_llm_thunk(scorer, job, CandidateProfile()),
            )
            await session.commit()
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT score_origin, match_score FROM job_scores "
                        "WHERE user_id = :uid AND job_id = :jid"
                    ),
                    {"uid": str(user_id), "jid": job_id},
                )
            ).one()
    finally:
        await backend.aclose()
        async with engine.begin() as conn:
            params = {"uid": str(user_id)}
            await conn.execute(
                text("DELETE FROM job_scores WHERE user_id = :uid"), params
            )
            await conn.execute(
                text("DELETE FROM job_listings WHERE id = :id"), {"id": job_id}
            )
            await conn.execute(text("DELETE FROM users WHERE id = :uid"), params)

    assert origin == "llm"
    assert payload.match_score is not None
    assert row[0] in {"llm", "native"}
    assert row[1] is not None
    assert seen == ["http://localhost:11434/api/chat"]
