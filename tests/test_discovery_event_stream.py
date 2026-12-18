"""Replay discovery events through the SSE route without network services."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI

from app.auth import identity
from app.routes import events
from app.services.discovery import MAX_EVENT_PAGE
from app.tables.identity import User
from domain.run_state import RunEvent

RUN_ID = UUID(int=1)
USER_ID = UUID(int=2)
NOW = datetime(2026, 12, 18, tzinfo=UTC)


def _event(sequence: int, *, completed: bool = False) -> RunEvent:
    return RunEvent(
        run_id=RUN_ID,
        user_id=USER_ID,
        sequence=sequence,
        kind="transitioned" if completed else "heartbeat",
        severity="info",
        to_status="completed" if completed else None,
        created_at=NOW,
    )


async def _read_stream(
    monkeypatch: pytest.MonkeyPatch,
    history: list[RunEvent],
    *,
    complete_during_read: bool = False,
    after: int | None = None,
    last_event_id: int | str | None = None,
) -> str:
    async def get_run(user_id: UUID, run_id: UUID) -> SimpleNamespace:
        assert (user_id, run_id) == (USER_ID, RUN_ID)
        return SimpleNamespace(status=history[-1].to_status or "active")

    async def event_page(user_id: UUID, run_id: UUID, *, after: int) -> list[RunEvent]:
        assert (user_id, run_id) == (USER_ID, RUN_ID)
        page = [event for event in history if event.sequence > after][:MAX_EVENT_PAGE]
        if complete_during_read and history[-1].to_status is None:
            # The worker commits the lifecycle row and its event together,
            # after this read took its snapshot.
            history.append(_event(history[-1].sequence + 1, completed=True))
        return page

    app = FastAPI()
    app.include_router(events.router)
    app.dependency_overrides[identity] = lambda: User(id=USER_ID)
    app.state.discovery_stream_poll_seconds = 0.0
    monkeypatch.setattr(
        events, "service_for", lambda _request: SimpleNamespace(get_run=get_run, events=event_page)
    )
    headers = {} if last_event_id is None else {"Last-Event-ID": str(last_event_id)}
    params = {} if after is None else {"after": after}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        response = await client.get(
            f"/api/discovery/runs/{RUN_ID}/events/stream", headers=headers, params=params
        )
    assert response.status_code == 200, response.text
    return response.text


def _ids(body: str) -> list[int]:
    return [int(line.removeprefix("id: ")) for line in body.splitlines() if line.startswith("id: ")]


async def test_stream_sends_terminal_transition_committed_after_history_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = await _read_stream(monkeypatch, [_event(1)], complete_during_read=True)

    assert _ids(body) == [1, 2]
    assert body.index("id: 2\nevent: transitioned") < body.index("event: end")


@pytest.mark.parametrize("trailing_events", [0, 2])
async def test_terminal_stream_drains_backlog_after_reconnect(
    monkeypatch: pytest.MonkeyPatch,
    trailing_events: int,
) -> None:
    terminal = MAX_EVENT_PAGE + 1 + trailing_events
    history = [_event(seq) for seq in range(1, terminal)]
    history.append(_event(terminal, completed=True))
    body = await _read_stream(monkeypatch, history, last_event_id=1)

    assert _ids(body) == list(range(2, terminal + 1))
    assert body.index(f"id: {terminal}\nevent: transitioned") < body.index("event: end")


async def test_stream_deadline_leaves_undelivered_terminal_history_resumable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    after = 1
    terminal = after + MAX_EVENT_PAGE + 1
    history = [_event(seq) for seq in range(1, terminal)]
    history.append(_event(terminal, completed=True))

    elapsed = iter((0.0, events.DEFAULT_STREAM_SECONDS))
    with monkeypatch.context() as clock:
        clock.setattr(events, "time", SimpleNamespace(monotonic=elapsed.__next__))
        first = await _read_stream(clock, history, after=after)
    assert _ids(first) == list(range(after + 1, terminal))
    assert "event: end" not in first

    resumed = await _read_stream(monkeypatch, history, after=after, last_event_id=_ids(first)[-1])
    assert _ids(resumed) == [terminal]
    assert resumed.index(f"id: {terminal}\nevent: transitioned") < resumed.index("event: end")


@pytest.mark.parametrize("last_event_id", [1, "invalid"])
async def test_stream_preserves_query_cursor_with_older_or_invalid_event_id(
    monkeypatch: pytest.MonkeyPatch, last_event_id: int | str
) -> None:
    history = [_event(1), _event(2), _event(3, completed=True)]
    body = await _read_stream(monkeypatch, history, after=2, last_event_id=last_event_id)

    assert _ids(body) == [3]
