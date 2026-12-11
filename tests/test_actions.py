from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

import app.services.actions as actions_module
from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.services.actions import (
    get_history,
    get_state,
    record_action,
    set_company_block,
)
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.identity import User
from app.tables.jobs import JobPostingRow, upsert_posting
from domain.jobs import normalize_posting
from test_identity_db import _app_role_session
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_job_persistence import jobs_database as jobs_database


def _posting(*, source_job_id: str, title: str, company: str) -> dict[str, Any]:
    stamp = datetime(2026, 12, 8, 9, tzinfo=UTC)
    return {
        "source": "greenhouse",
        "source_job_id": source_job_id,
        "url": f"https://boards.example.test/synthetic/{source_job_id}",
        "title": title,
        "company": company,
        "location": "Remote",
        "work_type": "remote",
        "description": "Synthetic posting used only to exercise per-user job actions.",
        "attribution": "Synthetic feed",
        "collected_at": stamp,
        "first_seen_at": stamp,
        "last_seen_at": stamp,
    }


async def _seed_postings() -> dict[str, UUID]:
    async with session_scope() as session:
        first = await upsert_posting(
            session,
            normalize_posting(
                _posting(
                    source_job_id="act-1",
                    title="Backend Engineer",
                    company="Acme Synthetic Systems",
                )
            ),
        )
        second = await upsert_posting(
            session,
            normalize_posting(
                _posting(
                    source_job_id="act-2",
                    title="Data Engineer",
                    company="Globex Synthetic",
                )
            ),
        )
        return {"first": first.id, "second": second.id}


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


@pytest.fixture
async def actions_api(
    jobs_database: str, tmp_path: Path
) -> AsyncIterator[
    tuple[httpx.AsyncClient, UUID, UUID, dict[str, UUID], SettingsStore, str]
]:
    first_user = await _create_user()
    second_user = await _create_user()
    ids = await _seed_postings()
    app = create_app(
        Settings(
            database_url=jobs_database,
            local_single_user=False,
            jwt_secret="synthetic-secret-only-for-actions-tests",
        ),
        require_web=False,
        data_dir=tmp_path / "users",
        verifier=_verifier,
    )
    store = app.state.settings_store
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://localhost",
        headers={"x-test-user": str(first_user)},
    ) as client:
        yield client, first_user, second_user, ids, store, jobs_database


def _as(client: httpx.AsyncClient, user_id: UUID) -> dict[str, str]:
    return {"x-test-user": str(user_id)}


async def _state(
    client: httpx.AsyncClient, user_id: UUID, job_id: UUID
) -> dict[str, Any]:
    response = await client.get(
        f"/api/jobs/{job_id}/state", headers=_as(client, user_id)
    )
    assert response.status_code == 200
    payload = response.json()
    assert isinstance(payload, dict)
    return payload


async def test_actions_are_per_user_idempotent_and_audited(
    actions_api: tuple[
        httpx.AsyncClient, UUID, UUID, dict[str, UUID], SettingsStore, str
    ]
) -> None:
    client, first_user, second_user, ids, store, _url = actions_api
    job_id = ids["first"]
    headers = _as(client, first_user)

    initial = await _state(client, first_user, job_id)
    assert initial["action"] == "open"
    assert initial["archived"] is False
    assert initial["note"] is None
    assert initial["reason"] is None

    detail = await client.get(f"/api/jobs/{job_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["item"]["score"] is None

    applied = await client.post(
        f"/api/jobs/{job_id}/action",
        json={"action": "applied", "reason": "Submitted through the synthetic board"},
        headers=headers,
    )
    assert applied.status_code == 200
    body = applied.json()
    assert set(body) == {"previous", "current", "undo_token"}
    assert body["previous"]["action"] == "open"
    assert body["current"]["action"] == "applied"
    assert body["current"]["reason"] == "Submitted through the synthetic board"
    assert body["undo_token"] is None

    applied_state = body["current"]
    repeated = await client.post(
        f"/api/jobs/{job_id}/action",
        json={"action": "applied", "reason": "Submitted through the synthetic board"},
        headers=headers,
    )
    assert repeated.status_code == 200
    assert repeated.json()["previous"] == applied_state
    assert repeated.json()["current"] == applied_state

    unknown = await client.post(
        f"/api/jobs/{uuid4()}/action",
        json={"action": "applied"},
        headers=headers,
    )
    assert unknown.status_code == 404

    too_long = await client.post(
        f"/api/jobs/{job_id}/action",
        json={"action": "interview", "reason": "x" * 501},
        headers=headers,
    )
    assert too_long.status_code in {400, 422}
    assert (await _state(client, first_user, job_id))["action"] == "applied"

    note = await client.put(
        f"/api/jobs/{job_id}/note",
        json={"note": "Recruiter said the team is split across two time zones."},
        headers=headers,
    )
    assert note.status_code == 200
    assert note.json()["note"] == "Recruiter said the team is split across two time zones."
    assert (await _state(client, first_user, job_id))["note"] is not None
    second_state = await _state(client, second_user, job_id)
    assert second_state["note"] is None
    assert second_state["action"] == "open"

    archived = await client.post(
        f"/api/jobs/{job_id}/archive", json={"archived": True}, headers=headers
    )
    assert archived.status_code == 200
    assert archived.json()["current"]["archived"] is True
    archived_again = await client.post(
        f"/api/jobs/{job_id}/archive", json={"archived": True}, headers=headers
    )
    assert archived_again.status_code == 200
    assert archived_again.json()["current"] == archived_again.json()["previous"]
    assert archived_again.json()["current"]["archived"] is True

    blocked = await client.post(
        "/api/companies/block",
        json={"company": "Acme Synthetic Systems", "blocked": True},
        headers=headers,
    )
    assert blocked.status_code == 200
    assert blocked.json()["blocked"] is True
    assert "acme synthetic systems" in blocked.json()["blocked_companies"]
    assert "acme synthetic systems" in (await store.get(first_user)).blocked_companies
    assert (await store.get(second_user)).blocked_companies == []

    first_listing = await client.get("/api/jobs", params={"page_size": 100}, headers=headers)
    second_listing = await client.get(
        "/api/jobs", params={"page_size": 100}, headers=_as(client, second_user)
    )
    assert str(job_id) not in {item["id"] for item in first_listing.json()["items"]}
    assert str(job_id) in {item["id"] for item in second_listing.json()["items"]}

    unblocked = await client.post(
        "/api/companies/block",
        json={"company": "acme synthetic systems", "blocked": False},
        headers=headers,
    )
    assert unblocked.status_code == 200
    assert unblocked.json()["blocked"] is False
    assert (await store.get(first_user)).blocked_companies == []
    restored = await client.get("/api/jobs", params={"page_size": 100}, headers=headers)
    assert str(job_id) in {item["id"] for item in restored.json()["items"]}

    history = await client.get(f"/api/jobs/{job_id}/history", headers=headers)
    assert history.status_code == 200
    events = history.json()["events"]
    assert [event["action"] for event in events] == [
        "applied",
        "applied",
        "applied",
    ]
    assert events[-1]["archived"] is True
    assert events[-1]["note"] is not None

    other_history = await client.get(
        f"/api/jobs/{job_id}/history", headers=_as(client, second_user)
    )
    assert other_history.json()["events"] == []

    async with session_scope(user_id=first_user) as session:
        row = (
            await session.execute(
                text(
                    "SELECT action, archived, note, updated_at FROM user_job_states "
                    "WHERE user_id = :user_id AND posting_id = :posting_id"
                ),
                {"user_id": first_user, "posting_id": job_id},
            )
        ).mappings().one()
        assert row["action"] == "applied"
        assert row["archived"] is True
        assert row["note"] == "Recruiter said the team is split across two time zones."
        assert row["updated_at"] is not None


async def test_bulk_actions_are_bounded_and_atomic(
    actions_api: tuple[
        httpx.AsyncClient, UUID, UUID, dict[str, UUID], SettingsStore, str
    ]
) -> None:
    client, first_user, second_user, ids, _, _url = actions_api
    headers = _as(client, first_user)

    oversized = await client.post(
        "/api/jobs/actions/bulk",
        json={"job_ids": [str(uuid4()) for _ in range(501)], "action": "skipped"},
        headers=headers,
    )
    assert oversized.status_code in {400, 422}

    user_states_before = await client.get(
        f"/api/jobs/{ids['first']}/state", headers=headers
    )
    assert user_states_before.json()["action"] == "open"

    partial = await client.post(
        "/api/jobs/actions/bulk",
        json={"job_ids": [str(ids["first"]), str(uuid4())], "action": "applied"},
        headers=headers,
    )
    assert partial.status_code == 404
    assert (await _state(client, first_user, ids["first"]))["action"] == "open"

    accepted = await client.post(
        "/api/jobs/actions/bulk",
        json={"job_ids": [str(ids["first"]), str(ids["second"])], "action": "skipped"},
        headers=headers,
    )
    assert accepted.status_code == 200
    payload = accepted.json()
    assert payload["updated"] == 2
    assert {item["posting_id"] for item in payload["results"]} == {
        str(ids["first"]),
        str(ids["second"]),
    }
    assert (await _state(client, first_user, ids["first"]))["action"] == "skipped"
    assert (await _state(client, first_user, ids["second"]))["action"] == "skipped"
    assert (await _state(client, second_user, ids["first"]))["action"] == "open"

    repeated = await client.post(
        "/api/jobs/actions/bulk",
        json={"job_ids": [str(ids["second"]), str(ids["first"])], "action": "skipped"},
        headers=headers,
    )
    assert repeated.status_code == 200
    assert repeated.json()["updated"] == 0
    assert all(
        item["previous"] == item["current"] for item in repeated.json()["results"]
    )

    archived = await client.post(
        "/api/jobs/archive/bulk",
        json={"job_ids": [str(ids["first"]), str(ids["second"])], "archived": True},
        headers=headers,
    )
    assert archived.status_code == 200
    assert archived.json()["updated"] == 2
    assert (await _state(client, first_user, ids["first"]))["archived"] is True

    archived_again = await client.post(
        "/api/jobs/archive/bulk",
        json={"job_ids": [str(ids["first"]), str(ids["second"])], "archived": True},
        headers=headers,
    )
    assert archived_again.status_code == 200
    assert archived_again.json()["updated"] == 0

    async with session_scope() as session:
        posting_count = await session.scalar(select(func.count()).select_from(JobPostingRow))
        assert posting_count == 2


async def test_new_action_clears_reason_but_archive_and_note_preserve_it(
    actions_api: tuple[
        httpx.AsyncClient, UUID, UUID, dict[str, UUID], SettingsStore, str
    ]
) -> None:
    client, first_user, _second_user, ids, _store, _url = actions_api
    job_id = ids["first"]
    headers = _as(client, first_user)

    applied = await client.post(
        f"/api/jobs/{job_id}/action",
        json={"action": "applied", "reason": "Applied through the synthetic board"},
        headers=headers,
    )
    assert applied.status_code == 200

    archived = await client.post(
        f"/api/jobs/{job_id}/archive", json={"archived": True}, headers=headers
    )
    assert archived.json()["current"]["reason"] == "Applied through the synthetic board"

    noted = await client.put(
        f"/api/jobs/{job_id}/note",
        json={"note": "Synthetic private note"},
        headers=headers,
    )
    assert noted.json()["reason"] == "Applied through the synthetic board"

    interview = await client.post(
        f"/api/jobs/{job_id}/action", json={"action": "interview"}, headers=headers
    )
    assert interview.json()["previous"]["reason"] == "Applied through the synthetic board"
    assert interview.json()["current"]["reason"] is None

    with_reason = await client.post(
        f"/api/jobs/{job_id}/action",
        json={"action": "interview", "reason": "Interview scheduled"},
        headers=headers,
    )
    assert with_reason.json()["current"]["reason"] == "Interview scheduled"

    same_action = await client.post(
        f"/api/jobs/{job_id}/action", json={"action": "interview"}, headers=headers
    )
    assert same_action.json()["previous"]["action"] == "interview"
    assert same_action.json()["current"]["reason"] == "Interview scheduled"


async def test_create_app_registers_action_routes(
    jobs_database: str, tmp_path: Path
) -> None:
    app = create_app(
        Settings(database_url=jobs_database),
        require_web=False,
        data_dir=tmp_path / "users",
    )

    def flatten(routes: Any) -> list[tuple[str, tuple[str, ...]]]:
        found: list[tuple[str, tuple[str, ...]]] = []
        for route in routes:
            path = getattr(route, "path", None)
            if path is not None:
                found.append((path, tuple(sorted(getattr(route, "methods", None) or ()))))
            nested = getattr(route, "original_router", None)
            if nested is not None:
                found.extend(flatten(nested.routes))
            else:
                children = getattr(route, "routes", None)
                if children:
                    found.extend(flatten(children))
        return found

    routes = flatten(app.routes)
    assert ("/api/jobs/{job_id}/action", ("POST",)) in routes
    assert ("/api/jobs/actions/bulk", ("POST",)) in routes
    assert ("/api/jobs/{job_id}/archive", ("POST",)) in routes
    assert ("/api/jobs/archive/bulk", ("POST",)) in routes
    assert ("/api/jobs/{job_id}/note", ("PUT",)) in routes
    assert ("/api/jobs/{job_id}/state", ("GET",)) in routes
    assert ("/api/jobs/{job_id}/history", ("GET",)) in routes
    assert ("/api/companies/block", ("POST",)) in routes


async def test_overlapping_reversed_bulk_batches_complete_without_deadlock(
    actions_api: tuple[
        httpx.AsyncClient, UUID, UUID, dict[str, UUID], SettingsStore, str
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, first_user, _second_user, ids, _store, _url = actions_api
    first_id, second_id = ids["first"], ids["second"]
    original_apply = actions_module._apply
    first_completed: set[Any] = set()
    both_first = asyncio.Event()

    async def coordinated_apply(*args: Any, **kwargs: Any) -> Any:
        result = await original_apply(*args, **kwargs)
        task = asyncio.current_task()
        if task not in first_completed:
            first_completed.add(task)
            if len(first_completed) == 2:
                both_first.set()
            else:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(both_first.wait(), timeout=0.5)
        return result

    monkeypatch.setattr(actions_module, "_apply", coordinated_apply)

    async def batch(order: list[UUID], action: Any) -> Any:
        async with session_scope(user_id=first_user) as session:
            return await actions_module.bulk_record_action(
                session,
                user_id=first_user,
                job_ids=order,
                action=action,
            )

    applied, skipped = await asyncio.gather(
        batch([first_id, second_id], "applied"),
        batch([second_id, first_id], "skipped"),
    )
    assert applied.updated == 2
    assert skipped.updated == 2

    async with session_scope(user_id=first_user) as session:
        first_state = await get_state(
            session, user_id=first_user, posting_id=first_id
        )
        second_state = await get_state(
            session, user_id=first_user, posting_id=second_id
        )
        first_history = await get_history(
            session, user_id=first_user, posting_id=first_id
        )
        second_history = await get_history(
            session, user_id=first_user, posting_id=second_id
        )

    assert first_state.action == second_state.action
    assert first_state.action in {"applied", "skipped"}
    for history, state in (
        (first_history, first_state),
        (second_history, second_state),
    ):
        events = history.events
        assert len(events) == 2
        assert events[0].previous_action == "open"
        assert events[1].previous_action == events[0].action
        assert {events[0].action, events[1].action} == {"applied", "skipped"}
        assert state.action == events[-1].action


async def test_open_saved_and_next_actions_share_one_contract(
    actions_api: tuple[
        httpx.AsyncClient, UUID, UUID, dict[str, UUID], SettingsStore, str
    ]
) -> None:
    client, first_user, _second_user, ids, _store, _url = actions_api
    job_id = ids["second"]
    headers = _as(client, first_user)

    saved = await client.post(
        f"/api/jobs/{job_id}/action", json={"action": "saved"}, headers=headers
    )
    assert saved.status_code == 200
    assert saved.json()["previous"]["action"] == "open"
    assert saved.json()["current"]["action"] == "saved"

    reopened = await client.post(
        f"/api/jobs/{job_id}/action", json={"action": "open"}, headers=headers
    )
    assert reopened.status_code == 200
    assert reopened.json()["previous"]["action"] == "saved"
    assert reopened.json()["current"]["action"] == "open"

    aliased = await client.post(
        f"/api/jobs/{job_id}/action", json={"action": "next"}, headers=headers
    )
    assert aliased.status_code == 200
    assert aliased.json()["previous"] == aliased.json()["current"]

    history = await client.get(f"/api/jobs/{job_id}/history", headers=headers)
    events = history.json()["events"]
    assert [event["action"] for event in events] == ["saved", "open"]


async def test_concurrent_first_actions_serialize_previous_and_audit(
    actions_api: tuple[
        httpx.AsyncClient, UUID, UUID, dict[str, UUID], SettingsStore, str
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, first_user, _second_user, ids, _store, _url = actions_api
    job_id = ids["second"]

    original_read = actions_module._read_state
    release = asyncio.Event()
    reads = 0

    async def coordinated_read(
        session: Any, user_id: UUID, posting_id: UUID, *, lock: bool
    ) -> Any:
        nonlocal reads
        state = await original_read(session, user_id, posting_id, lock=lock)
        if lock:
            reads += 1
            if reads == 1:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(release.wait(), timeout=0.75)
            elif reads == 2:
                release.set()
        return state

    monkeypatch.setattr(actions_module, "_read_state", coordinated_read)

    async def act(action: Any) -> Any:
        async with session_scope(user_id=first_user) as session:
            return await actions_module.record_action(
                session, user_id=first_user, posting_id=job_id, action=action
            )

    first, second = await asyncio.gather(act("applied"), act("interview"))
    assert {first.current.action, second.current.action} == {"applied", "interview"}
    assert {first.previous.action, second.previous.action} != {"open"}

    async with session_scope(user_id=first_user) as session:
        history = await get_history(session, user_id=first_user, posting_id=job_id)
    events = history.events
    assert len(events) == 2
    assert events[0].previous_action == "open"
    assert events[1].previous_action == events[0].action
    assert events[1].action != events[0].action


async def test_block_merge_is_inside_the_settings_lock(
    actions_api: tuple[
        httpx.AsyncClient, UUID, UUID, dict[str, UUID], SettingsStore, str
    ],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, first_user, _second_user, _ids, store, _url = actions_api
    await store.update(
        first_user,
        SettingsPatch(
            blocked_companies=["seed"],
            followed_companies=["Keep"],
            auto_pipeline=False,
        ),
    )
    stale = await store.get(first_user)
    original_get = store.get

    async def stale_get(user_id: UUID) -> Any:
        return stale

    monkeypatch.setattr(store, "get", stale_get)

    await set_company_block(store, user_id=first_user, company="Alpha", blocked=True)
    await store.update(first_user, SettingsPatch(auto_pipeline=True))
    await set_company_block(store, user_id=first_user, company="Beta", blocked=True)

    final = await original_get(first_user)
    assert set(final.blocked_companies) == {"seed", "alpha", "beta"}
    assert final.followed_companies == ["Keep"]
    assert final.auto_pipeline is True
    mirror = json.loads(store.mirror_path(first_user).read_text(encoding="utf-8"))
    assert mirror == final.model_dump(mode="json")


async def test_concurrent_blocks_and_settings_patch_keep_every_update(
    actions_api: tuple[
        httpx.AsyncClient, UUID, UUID, dict[str, UUID], SettingsStore, str
    ]
) -> None:
    _, first_user, _second_user, _ids, store, _url = actions_api
    await store.update(
        first_user,
        SettingsPatch(followed_companies=["Keep"], auto_pipeline=False),
    )

    await asyncio.gather(
        set_company_block(store, user_id=first_user, company="Alpha", blocked=True),
        set_company_block(store, user_id=first_user, company="Beta", blocked=True),
        store.update(first_user, SettingsPatch(auto_pipeline=True)),
    )

    final = await store.get(first_user)
    assert set(final.blocked_companies) == {"alpha", "beta"}
    assert final.followed_companies == ["Keep"]
    assert final.auto_pipeline is True


async def test_app_role_rls_limits_pivot_and_history_to_the_caller(
    actions_api: tuple[
        httpx.AsyncClient, UUID, UUID, dict[str, UUID], SettingsStore, str
    ]
) -> None:
    _, first_user, second_user, ids, _, url = actions_api
    job_id = ids["first"]

    async with _app_role_session(url, first_user) as session:
        result = await record_action(
            session, user_id=first_user, posting_id=job_id, action="offer"
        )
    assert result.current.action == "offer"

    async with _app_role_session(url, second_user) as session:
        state = await get_state(session, user_id=second_user, posting_id=job_id)
        history = await get_history(session, user_id=second_user, posting_id=job_id)
    assert state.action == "open"
    assert history.events == []

    with pytest.raises(DBAPIError):
        async with _app_role_session(url, second_user) as session:
            await session.execute(
                text(
                    "INSERT INTO user_job_states (user_id, posting_id, action) "
                    "VALUES (:user_id, :posting_id, 'applied')"
                ),
                {"user_id": first_user, "posting_id": job_id},
            )

    with pytest.raises(DBAPIError):
        async with _app_role_session(url, second_user) as session:
            await session.execute(
                text(
                    "INSERT INTO user_job_events "
                    "(user_id, posting_id, previous_action, action, "
                    "previous_archived, archived) "
                    "VALUES (:user_id, :posting_id, 'open', 'applied', false, false)"
                ),
                {"user_id": first_user, "posting_id": job_id},
            )


async def test_reviewed_action_checks_locked_revision_and_expiry(
    actions_api: tuple[httpx.AsyncClient, UUID, UUID, dict[str, UUID], SettingsStore, str],
) -> None:
    client, user, _other, ids, _store, _url = actions_api
    target = ids["first"]
    future = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()

    async def apply(
        action: str, version: str | None, *, expires: str = future,
        targets: list[UUID] | None = None,
    ) -> httpx.Response:
        return await client.post(
            "/api/jobs/actions",
            json={
                "selection": {
                    "kind": "ids",
                    "ids": [str(item) for item in targets or [target]],
                    "expected": {"updated_at": version, "expires_at": expires},
                },
                "action": action,
            },
            headers=_as(client, user),
        )

    # Two simultaneous first writes saw the same absent pivot. Exactly one can create it.
    outcomes = await asyncio.gather(apply("applied", None), apply("saved", None))
    assert sorted(result.status_code for result in outcomes) == [200, 409]
    assert next(result for result in outcomes if result.status_code == 200).json()["undo_token"]
    current = await _state(client, user, target)
    version = current["updated_at"]
    assert version is not None
    assert (await apply("rejected", version, targets=[target, ids["second"]])).status_code == 422
    assert (await apply("rejected", version, expires="2020-01-01T00:00:00Z")).json() == {
        "detail": "review_expired"
    }
    # A note edit after the browser's final GET races with the guarded POST.
    edited = await client.put(f"/api/jobs/{target}/note", json={"note": "Synthetic edit"})
    assert edited.status_code == 200
    stale = await apply("rejected", version)
    assert stale.status_code == 409 and stale.json()["detail"] == "review_record_changed"
    before = await _state(client, user, target)
    assert before["action"] == current["action"] and before["note"] == "Synthetic edit"
    fresh = await apply("rejected", before["updated_at"])
    assert fresh.status_code == 200
    assert fresh.json()["current"][0]["action"] == "rejected"
    assert (await _state(client, user, ids["second"]))["updated_at"] is None
    events = (await client.get(f"/api/jobs/{target}/history")).json()["events"]
    assert len(events) == 3  # First action, note edit, fresh confirmed action.
