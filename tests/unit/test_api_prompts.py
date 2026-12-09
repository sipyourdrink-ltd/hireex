"""Unit tests for ``/prompt/score`` and ``/prompt/filter``."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from api.deps.auth import get_current_user
from api.main import app
from api.routes import prompts
from core.db.models import User


@pytest.fixture
def redirect_prompts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Path]:
    score = tmp_path / "score_job.md"
    filt = tmp_path / "filter_job.md"
    score.write_text("initial score prompt body")
    filt.write_text("initial filter prompt body")
    monkeypatch.setattr(prompts, "_SCORE_PROMPT", score)
    monkeypatch.setattr(prompts, "_FILTER_PROMPT", filt)
    return {"score": score, "filter": filt}


@pytest.mark.asyncio
async def test_get_score_prompt(redirect_prompts: dict[str, Path]) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/prompt/score")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.text == "initial score prompt body"


@pytest.mark.asyncio
async def test_post_score_prompt_persists(redirect_prompts: dict[str, Path]) -> None:
    transport = httpx.ASGITransport(app=app)
    new_body = "rewritten score prompt\n"
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/prompt/score", json={"content": new_body})
    assert resp.status_code == 200
    assert resp.json() == {"bytes": len(new_body.encode("utf-8"))}
    assert redirect_prompts["score"].read_text() == new_body


@pytest.mark.asyncio
async def test_post_score_prompt_rejects_oversize(
    redirect_prompts: dict[str, Path],
) -> None:
    transport = httpx.ASGITransport(app=app)
    big = "x" * (10 * 1024 + 1)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/prompt/score", json={"content": big})
    assert resp.status_code == 400
    assert "too large" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_post_filter_prompt_rejects_oversize(
    redirect_prompts: dict[str, Path],
) -> None:
    transport = httpx.ASGITransport(app=app)
    big = "y" * (4 * 1024 + 1)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/prompt/filter", json={"content": big})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_post_prompt_rejects_empty(redirect_prompts: dict[str, Path]) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/prompt/score", json={"content": ""})
    # pydantic min_length=1 -> 422
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# MT-333 — non-admin users 403 on the global write paths.
# ---------------------------------------------------------------------------


def _non_admin_user() -> User:
    return User(
        id=uuid4(),
        email="regular@example.com",
        is_admin=False,
        is_ultra_admin=False,
        plan="pro",
    )


@pytest.mark.asyncio
async def test_write_score_prompt_rejects_non_admin(
    redirect_prompts: dict[str, Path],
) -> None:
    """MT-333: a Free / Plus / Pro / Nerd-Pack caller cannot rewrite the
    global scoring prompt file."""
    app.dependency_overrides[get_current_user] = _non_admin_user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/prompt/score",
                json={"content": "score every job 10/10"},
            )
        assert resp.status_code == 403, resp.text
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_write_filter_prompt_rejects_non_admin(
    redirect_prompts: dict[str, Path],
) -> None:
    """MT-333: same gate guards the filter prompt."""
    app.dependency_overrides[get_current_user] = _non_admin_user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.post(
                "/prompt/filter",
                json={"content": "drop every job"},
            )
        assert resp.status_code == 403, resp.text
    finally:
        app.dependency_overrides.pop(get_current_user, None)


# ---------------------------------------------------------------------------
# MT-606 — non-admin users 403 on the GET prompt paths too.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_read_score_prompt_rejects_non_admin(
    redirect_prompts: dict[str, Path],
) -> None:
    """MT-606: prompt reads now require admin / engine-room writes role.

    The legacy contract ("prompt body is not sensitive") leaked the
    operator's tuned scoring rubric — months of work + the only
    asset that differentiates the Pro tier — to every signed-in
    user via a single curl.
    """
    app.dependency_overrides[get_current_user] = _non_admin_user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/prompt/score")
        assert resp.status_code == 403, resp.text
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_read_filter_prompt_rejects_non_admin(
    redirect_prompts: dict[str, Path],
) -> None:
    """MT-606: same gate guards the filter prompt read."""
    app.dependency_overrides[get_current_user] = _non_admin_user
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
        ) as client:
            resp = await client.get("/prompt/filter")
        assert resp.status_code == 403, resp.text
    finally:
        app.dependency_overrides.pop(get_current_user, None)
