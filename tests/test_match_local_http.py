"""Real local-provider HTTP -> scoring route -> disposable Postgres acceptance."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import select

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.tables.identity import get_or_create_owner
from app.tables.jobs import upsert_posting
from app.tables.scoring import JobScoreRow
from domain.jobs import normalize_posting
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_scoring import POSTING_LINE, _posting, _valid_v2_content, _write_profile


class OllamaFixture:
    """Small real loopback HTTP server; no provider SDK or external account."""

    def __init__(self) -> None:
        self.server: asyncio.Server | None = None
        self.port = 0
        self.fail_bad = True
        self.requests: list[dict[str, object]] = []

    async def __aenter__(self) -> OllamaFixture:
        self.server = await asyncio.start_server(self._answer, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_args: object) -> None:
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()

    async def _answer(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            headers = await reader.readuntil(b"\r\n\r\n")
            length = 0
            for line in headers.decode("ascii").split("\r\n"):
                if line.lower().startswith("content-length:"):
                    length = int(line.split(":", 1)[1])
            raw = await reader.readexactly(length)
            payload = json.loads(raw)
            self.requests.append(payload)
            prompt = str(payload.get("messages", []))
            content = (
                "not-a-score-json"
                if self.fail_bad and "MATCH_BAD" in prompt
                else _valid_v2_content()
            )
            body = json.dumps({
                "model": "synthetic-local",
                "message": {"role": "assistant", "content": content},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 100,
                "eval_count": 40,
            }).encode()
            writer.write(
                b"HTTP/1.1 200 OK\r\n"
                + (
                    "Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode()
                + body
            )
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()


async def _seed() -> tuple[UUID, dict[str, UUID]]:
    async with session_scope() as session:
        owner = await get_or_create_owner(session)
        identifiers: dict[str, UUID] = {}
        for name in ("good", "bad", "remaining"):
            title = f"Synthetic role {name}"
            description = f"{POSTING_LINE}\nTitle marker: {'MATCH_BAD' if name == 'bad' else name}"
            row = await upsert_posting(
                session,
                normalize_posting(
                    _posting(
                        source_job_id=f"local-http-{name}",
                        title=title,
                        description=description,
                    )
                ),
            )
            identifiers[name] = row.id
        return owner.id, identifiers


async def test_local_http_match_partial_retry_and_remaining(
    identity_database: str, tmp_path: Path
) -> None:
    owner_id, jobs = await _seed()
    await _write_profile(tmp_path, owner_id)
    app = create_app(
        Settings(
            database_url=identity_database,
            local_single_user=True,
            data_dir=tmp_path,
        ),
        require_web=False,
        data_dir=tmp_path,
    )

    async with OllamaFixture() as fixture:
        LlmSettingsStore(tmp_path).write(
            owner_id,
            LlmSettingsPatch(
                provider="local",
                local_base_url=f"http://127.0.0.1:{fixture.port}",
                model="synthetic-local",
            ),
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            response = await client.post(
                "/api/jobs/score",
                json={"kind": "ids", "ids": [str(jobs["good"]), str(jobs["bad"])]},
            )
            assert response.status_code == 200, response.text
            partial = response.json()
            assert [item["posting_id"] for item in partial["results"]] == [str(jobs["good"])]
            assert len(partial["errors"]) == 1
            assert partial["errors"][0]["posting_id"] == str(jobs["bad"])
            assert partial["errors"][0]["status"] == 502
            assert "not-a-score-json" not in response.text

            fixture.fail_bad = False
            retry = await client.post(
                "/api/jobs/score",
                json={"kind": "ids", "ids": [str(jobs["bad"])]},
            )
            assert retry.status_code == 200, retry.text
            assert [item["posting_id"] for item in retry.json()["results"]] == [str(jobs["bad"])]
            assert retry.json()["errors"] == []

            remaining = await client.post(
                "/api/jobs/score",
                json={"kind": "ids", "ids": [str(jobs["remaining"])]},
            )
            assert remaining.status_code == 200, remaining.text
            assert remaining.json()["results"][0]["posting_id"] == str(jobs["remaining"])
            assert remaining.json()["results"][0]["provider"] == "local"
            assert remaining.json()["results"][0]["model"] == "synthetic-local"

    async with session_scope(user_id=owner_id) as session:
        scores = (await session.execute(select(JobScoreRow))).scalars().all()
        assert {score.posting_id for score in scores} == set(jobs.values())
        assert all(score.provider == "local" for score in scores)
        assert all(score.cost_usd is None for score in scores)

    assert len(fixture.requests) == 4
    assert all(request.get("stream") is False for request in fixture.requests)
