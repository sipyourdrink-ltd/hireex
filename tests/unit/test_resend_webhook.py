"""MT-631 — Resend delivery-event webhook (bounces, complaints, delivered).

Pins the contract:

* Signature mismatch → 401, no row written.
* Hard bounce → ``email_suppressions(reason='hard_bounce')`` row.
* Complaint → ``email_suppressions(reason='complaint')`` row.
* Soft bounce → no suppression; outbox row's ``next_retry`` is bumped.
* Delivered → outbox row's ``delivered_at`` set; no suppression.
* Replay (same ``svix-id``) → 200 with ``deduped: true`` and exactly
  one suppression row across both deliveries.
* Missing secret → 503 (refuse to ingest unsigned events).
"""

from __future__ import annotations

import base64
from collections.abc import AsyncIterator
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from api.dependencies import get_db
from api.routes.webhooks_resend import router as resend_router
from core.config import get_settings

# A deterministic 32-byte Svix secret for the test, base64-encoded.
_SECRET_RAW = b"\x01" * 32
_SECRET = "whsec_" + base64.b64encode(_SECRET_RAW).decode("ascii")


def _stub_settings() -> SimpleNamespace:
    """Return only the fields the route actually reads."""
    return SimpleNamespace(
        resend=SimpleNamespace(webhook_secret=_SECRET),
    )


def _stub_settings_no_secret() -> SimpleNamespace:
    return SimpleNamespace(
        resend=SimpleNamespace(webhook_secret=""),
    )


def _sign(*, msg_id: str, ts: int, body: bytes) -> str:
    """Produce the matching ``svix-signature`` header value."""
    payload = f"{msg_id}.{ts}.".encode() + body
    sig = base64.b64encode(
        hmac.new(_SECRET_RAW, payload, hashlib.sha256).digest(),
    ).decode("ascii")
    return f"v1,{sig}"


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """In-memory sqlite mimicking the prod tables we touch."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE webhook_inbox ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " provider TEXT NOT NULL,"
                " event_id TEXT NOT NULL,"
                " kind TEXT,"
                " payload TEXT NOT NULL,"
                " received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,"
                " UNIQUE(provider, event_id)"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE email_suppressions ("
                " email TEXT PRIMARY KEY,"
                " reason TEXT NOT NULL,"
                " source_token TEXT,"
                " created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE email_outbox ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " to_email TEXT NOT NULL,"
                " attempts INTEGER NOT NULL DEFAULT 0,"
                " next_retry TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                " sent_at TIMESTAMP,"
                " delivered_at TIMESTAMP,"
                " dead_lettered_at TIMESTAMP,"
                " created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


def _make_app(
    session: AsyncSession,
    *,
    secret_present: bool = True,
) -> FastAPI:
    app = FastAPI()
    app.include_router(resend_router)

    async def _get_db_override() -> AsyncIterator[AsyncSession]:
        yield session

    def _get_settings_override() -> SimpleNamespace:
        return _stub_settings() if secret_present else _stub_settings_no_secret()

    app.dependency_overrides[get_db] = _get_db_override
    app.dependency_overrides[get_settings] = _get_settings_override
    return app


def _post_kwargs(*, body_obj: dict[str, Any]) -> dict[str, Any]:
    """Build the headers + body for a signed Resend POST."""
    body = json.dumps(body_obj).encode()
    msg_id = f"msg_{uuid4()}"
    ts = int(time.time())
    headers = {
        "svix-id": msg_id,
        "svix-timestamp": str(ts),
        "svix-signature": _sign(msg_id=msg_id, ts=ts, body=body),
        "content-type": "application/json",
    }
    return {"content": body, "headers": headers, "_msg_id": msg_id}


async def _count(session: AsyncSession, table: str) -> int:
    sql = f"SELECT COUNT(*) FROM {table}"  # noqa: S608 — test fixture, static.
    res = await session.execute(text(sql))
    return int(res.scalar() or 0)


@pytest.mark.asyncio
async def test_bad_signature_returns_401(session: AsyncSession) -> None:
    """Forged signature must 401 and write nothing."""
    app = _make_app(session)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        body = json.dumps({"type": "email.bounced", "data": {"to": ["x@x.x"]}}).encode()
        resp = await client.post(
            "/api/webhooks/resend",
            content=body,
            headers={
                "svix-id": "msg_forged",
                "svix-timestamp": str(int(time.time())),
                "svix-signature": "v1,deadbeef",
            },
        )
    assert resp.status_code == 401
    assert await _count(session, "email_suppressions") == 0
    assert await _count(session, "webhook_inbox") == 0


@pytest.mark.asyncio
async def test_missing_secret_returns_503(session: AsyncSession) -> None:
    """An un-configured secret must NOT silently accept events."""
    app = _make_app(session, secret_present=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        resp = await client.post("/api/webhooks/resend", content=b"{}")
    assert resp.status_code == 503
    assert await _count(session, "email_suppressions") == 0


@pytest.mark.asyncio
async def test_hard_bounce_inserts_suppression(session: AsyncSession) -> None:
    """``Permanent`` bounce → row in ``email_suppressions``."""
    app = _make_app(session)
    transport = httpx.ASGITransport(app=app)
    body_obj = {
        "type": "email.bounced",
        "data": {
            "to": ["bad@example.invalid"],
            "bounce": {"type": "Permanent"},
        },
    }
    kw = _post_kwargs(body_obj=body_obj)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/webhooks/resend",
            content=kw["content"],
            headers=kw["headers"],
        )
    assert resp.status_code == 200
    row = (
        await session.execute(
            text(
                "SELECT email, reason FROM email_suppressions WHERE email = :e",
            ),
            {"e": "bad@example.invalid"},
        )
    ).first()
    assert row is not None
    assert row[0] == "bad@example.invalid"
    assert row[1] == "hard_bounce"


@pytest.mark.asyncio
async def test_complaint_inserts_suppression(session: AsyncSession) -> None:
    """``email.complained`` → row with ``reason='complaint'``."""
    app = _make_app(session)
    transport = httpx.ASGITransport(app=app)
    kw = _post_kwargs(
        body_obj={
            "type": "email.complained",
            "data": {"to": ["spam@example.com"]},
        }
    )
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/webhooks/resend",
            content=kw["content"],
            headers=kw["headers"],
        )
    assert resp.status_code == 200
    row = (
        await session.execute(
            text("SELECT reason FROM email_suppressions WHERE email = :e"),
            {"e": "spam@example.com"},
        )
    ).scalar()
    assert row == "complaint"


@pytest.mark.asyncio
async def test_soft_bounce_does_not_suppress(session: AsyncSession) -> None:
    """``Transient`` bounce must NOT add a suppression row."""
    app = _make_app(session)
    # Pre-seed an outbox row so the soft-bounce bump has something to update.
    await session.execute(
        text(
            "INSERT INTO email_outbox (to_email, attempts) VALUES (:e, 0)",
        ),
        {"e": "soft@example.com"},
    )
    await session.commit()

    transport = httpx.ASGITransport(app=app)
    kw = _post_kwargs(
        body_obj={
            "type": "email.bounced",
            "data": {
                "to": ["soft@example.com"],
                "bounce": {"type": "Transient"},
            },
        }
    )
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/webhooks/resend",
            content=kw["content"],
            headers=kw["headers"],
        )
    assert resp.status_code == 200
    assert await _count(session, "email_suppressions") == 0
    bumped = (
        await session.execute(
            text("SELECT attempts FROM email_outbox WHERE to_email = :e"),
            {"e": "soft@example.com"},
        )
    ).scalar()
    assert bumped == 1


@pytest.mark.asyncio
async def test_delivered_marks_outbox(session: AsyncSession) -> None:
    """``email.delivered`` stamps ``delivered_at`` on the matching outbox row."""
    app = _make_app(session)
    await session.execute(
        text(
            "INSERT INTO email_outbox (to_email, sent_at) "
            "VALUES (:e, CURRENT_TIMESTAMP)",
        ),
        {"e": "ok@example.com"},
    )
    await session.commit()

    transport = httpx.ASGITransport(app=app)
    kw = _post_kwargs(
        body_obj={
            "type": "email.delivered",
            "data": {"to": ["ok@example.com"]},
        }
    )
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        resp = await client.post(
            "/api/webhooks/resend",
            content=kw["content"],
            headers=kw["headers"],
        )
    assert resp.status_code == 200
    delivered_at = (
        await session.execute(
            text(
                "SELECT delivered_at FROM email_outbox WHERE to_email = :e",
            ),
            {"e": "ok@example.com"},
        )
    ).scalar()
    assert delivered_at is not None


@pytest.mark.asyncio
async def test_replay_is_idempotent(session: AsyncSession) -> None:
    """Same ``svix-id`` delivered twice → exactly one suppression row."""
    app = _make_app(session)
    transport = httpx.ASGITransport(app=app)
    body_obj = {
        "type": "email.complained",
        "data": {"to": ["double@example.com"]},
    }
    kw = _post_kwargs(body_obj=body_obj)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        first = await client.post(
            "/api/webhooks/resend",
            content=kw["content"],
            headers=kw["headers"],
        )
        second = await client.post(
            "/api/webhooks/resend",
            content=kw["content"],
            headers=kw["headers"],
        )
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json().get("deduped") is True
    assert await _count(session, "email_suppressions") == 1
