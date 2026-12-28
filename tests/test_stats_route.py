from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.routes.stats import router as stats_router
from app.tables.discovery import DiscoveryRunRow
from app.tables.identity import User
from app.tables.jobs import upsert_posting
from app.tables.scoring import JobScoreRow
from domain.jobs import JobPosting, normalize_posting
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_job_persistence import jobs_database as jobs_database

NOW = datetime.now(UTC)


def _payload(
    source_job_id: str, *, source: str = "greenhouse", collected_at: datetime = NOW
) -> dict[str, Any]:
    host = "remoteok.com/remote-jobs" if source == "remoteok" else "boards.example.test/synthetic"
    return {
        "source": source,
        "source_job_id": source_job_id,
        "url": f"https://{host}/{source_job_id}",
        "title": f"Backend Engineer {source_job_id}",
        "company": "Acme Synthetic Systems",
        "location": "Remote",
        "work_type": "remote",
        "description": "Synthetic posting used only for the stats route test.",
        "attribution": "Synthetic feed",
        "posted_at": collected_at - timedelta(days=2),
        "collected_at": collected_at,
        "first_seen_at": collected_at,
        "last_seen_at": collected_at,
    }


async def _create_user() -> UUID:
    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        return user.id


async def _verifier(request: Any, session: Any) -> User | None:
    raw = request.headers.get("x-test-user")
    if not raw:
        return None
    try:
        identifier = UUID(raw)
    except ValueError:
        return None
    return await session.get(User, identifier)


def _app(database_url: str, data_dir: Path) -> Any:
    app = create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            jwt_secret="synthetic-secret-only-for-stats-route-tests",
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=_verifier,
    )
    app.include_router(stats_router)
    return app


async def _seed_posting(user_id: UUID, posting: JobPosting) -> UUID:
    async with session_scope(user_id=user_id) as session:
        return (await upsert_posting(session, posting)).id


async def _set_state(user_id: UUID, posting_id: UUID, action: str, archived: bool = False) -> None:
    async with session_scope(user_id=user_id) as session:
        from sqlalchemy import text

        await session.execute(
            text(
                "INSERT INTO user_job_states (user_id, posting_id, action, archived) "
                "VALUES (:user_id, :posting_id, :action, :archived)"
            ),
            {
                "user_id": user_id,
                "posting_id": posting_id,
                "action": action,
                "archived": archived,
            },
        )


async def _score(
    user_id: UUID,
    posting_id: UUID,
    *,
    score: str,
    model: str = "synthetic-model",
    tokens: int | None = 120,
    cost: str | None = "0.004200",
    updated_at: datetime = NOW,
) -> None:
    async with session_scope(user_id=user_id) as session:
        session.add(
            JobScoreRow(
                user_id=user_id,
                posting_id=posting_id,
                score=Decimal(score),
                raw_score=Decimal(score),
                model_fit=Decimal(score),
                freshness=Decimal("95.0000"),
                criteria=[],
                evidence=[],
                missing_requirements=[],
                reasoning="Synthetic reasoning.",
                tailoring="Synthetic tailoring.",
                model=model,
                requested_model=model,
                provider="local",
                total_tokens=tokens,
                cost_usd=None if cost is None else Decimal(cost),
                latency_ms=Decimal("812.000"),
                profile_version=1,
                created_at=updated_at,
                updated_at=updated_at,
            )
        )


async def _client(app: Any, user_id: UUID) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
        headers={"x-test-user": str(user_id)},
    )


async def test_stats_empty_user_reports_zeros_and_nulls(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    app = _app(jobs_database, tmp_path)
    async with await _client(app, user_id) as client:
        response = await client.get("/api/stats")
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["window"] == "30d"
    assert payload["jobs"] == {"total": 0, "archived": 0, "by_source": [], "by_action": []}
    assert payload["scores"]["scored"] == 0
    assert payload["scores"]["unscored_collected"] == 0
    assert payload["scores"]["average"] is None
    assert payload["scores"]["total_cost_usd"] is None
    assert payload["scores"]["total_tokens"] == 0
    assert payload["scores"]["receipts"] == []
    assert payload["ingest"]["newest_collected_at"] is None
    assert payload["ingest"]["by_day"] == []
    assert payload["discovery_runs"] == []


async def test_stats_reports_real_per_user_pipeline_state(
    jobs_database: str, tmp_path: Path
) -> None:
    owner = await _create_user()
    other = await _create_user()

    greenhouse = await _seed_posting(
        owner,
        normalize_posting(
            _payload("gh-1", source="greenhouse", collected_at=NOW - timedelta(days=20))
        ),
    )
    remoteok = await _seed_posting(
        owner,
        normalize_posting(
            _payload("rok-1", source="remoteok", collected_at=NOW - timedelta(days=1))
        ),
    )
    await _set_state(owner, greenhouse, "applied")
    await _set_state(owner, remoteok, "rejected", archived=True)
    await _score(owner, greenhouse, score="88.5000", tokens=300, cost="0.010000")
    await _score(owner, remoteok, score="42.2500", model="other-model", tokens=100, cost=None)

    # Another caller's score and state must never leak into this response.
    foreign = await _seed_posting(
        other, normalize_posting(_payload("other-1", source="lever", collected_at=NOW))
    )
    await _set_state(other, foreign, "applied")
    await _score(other, foreign, score="99.0000", tokens=9999, cost="1.000000")

    async with session_scope(user_id=owner) as session:
        session.add(
            DiscoveryRunRow(
                user_id=owner,
                status="completed",
                created_at=NOW - timedelta(hours=2),
                started_at=NOW - timedelta(hours=2),
                completed_at=NOW - timedelta(hours=1),
                network_calls=7,
                tokens_used=55,
            )
        )

    app = _app(jobs_database, tmp_path)
    async with await _client(app, owner) as client:
        response = await client.get("/api/stats?window=30d")
    assert response.status_code == 200, response.text
    payload = response.json()

    jobs = payload["jobs"]
    # The posting corpus is shared; another caller's states and scores stay private.
    assert jobs["total"] == 3
    assert jobs["archived"] == 1
    assert {item["source"]: item["count"] for item in jobs["by_source"]} == {
        "greenhouse": 1,
        "remoteok": 1,
        "lever": 1,
    }
    assert {item["action"]: item["count"] for item in jobs["by_action"]} == {
        "applied": 1,
        "rejected": 1,
        "open": 1,
    }

    scores = payload["scores"]
    assert scores["scored"] == 2
    assert scores["unscored_collected"] == 1
    assert scores["average"] == pytest.approx(65.375)
    assert scores["minimum"] == pytest.approx(42.25)
    assert scores["maximum"] == pytest.approx(88.5)
    assert scores["total_tokens"] == 400
    assert scores["total_cost_usd"] == pytest.approx(0.01)
    assert {item["model"]: item["count"] for item in scores["by_model"]} == {
        "synthetic-model": 1,
        "other-model": 1,
    }
    receipt = scores["receipts"][0]
    assert receipt["job_id"] in {str(greenhouse), str(remoteok)}
    assert receipt["title"]
    assert "score" in receipt

    assert len(payload["ingest"]["by_day"]) >= 1
    assert payload["ingest"]["newest_collected_at"] is not None

    runs = payload["discovery_runs"]
    assert len(runs) == 1
    assert runs[0]["status"] == "completed"
    assert runs[0]["network_calls"] == 7
    assert runs[0]["tokens_used"] == 55
    assert runs[0]["finished_at"] is not None


async def test_stats_window_scopes_collection_but_not_receipts(
    jobs_database: str, tmp_path: Path
) -> None:
    user_id = await _create_user()
    recent = await _seed_posting(
        user_id, normalize_posting(_payload("recent", collected_at=NOW - timedelta(days=1)))
    )
    old = await _seed_posting(
        user_id, normalize_posting(_payload("old", collected_at=NOW - timedelta(days=60)))
    )
    await _score(user_id, recent, score="70.0000", updated_at=NOW)
    # A fresh rescore of an old posting still belongs in the score window.
    await _score(user_id, old, score="80.0000", updated_at=NOW)

    app = _app(jobs_database, tmp_path)
    async with await _client(app, user_id) as client:
        week = (await client.get("/api/stats?window=7d")).json()
        everything = (await client.get("/api/stats?window=all")).json()

    assert week["window"] == "7d"
    assert week["window_start"] is not None
    assert week["jobs"]["total"] == 1
    assert week["jobs"]["by_source"][0]["source"] == "greenhouse"

    assert everything["window"] == "all"
    assert everything["window_start"] is None
    assert everything["jobs"]["total"] == 2

    assert week["scores"]["scored"] == 2
    assert everything["scores"]["scored"] == 2
