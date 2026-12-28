"""Durable per-user saved job filters.

Saved views are named, validated job-list queries stored inside the caller's
own ``UserSettings`` document. They survive process restarts, are invisible to
every other user, and are written through ``SettingsStore.mutate`` so a
concurrent settings patch cannot overwrite them (or the reverse). The API
returns the canonical query string that can be handed straight back to
``GET /api/jobs`` without touching browser storage.

Duplicate names are rejected with ``409`` rather than silently overwritten:
saving the same name twice is a caller mistake, and an explicit conflict keeps
the mapping from name to view unambiguous. Comparison is exact after trimming
surrounding whitespace.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.config import Settings
from app.main import create_app
from app.settings_store import (
    MAX_QUERY_LENGTH,
    MAX_SAVED_VIEWS,
    SettingsPatch,
    SettingsStore,
    UserSettings,
    canonical_saved_query,
)
from app.tables.identity import User
from domain.job_query import JobFilter
from test_identity_db import _create_user
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_settings import settings_database as settings_database

NO_STORE = "no-store"


def _verifier(request: Any, session: Any) -> Any:
    raw = request.headers.get("x-test-user")
    if not raw:
        return None
    try:
        identifier = UUID(raw)
    except ValueError:
        return None
    return session.get(User, identifier)


def _app(database_url: str, data_dir: Path) -> FastAPI:
    app = create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            jwt_secret="synthetic-secret-only-for-saved-view-tests",
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=_verifier,
    )
    return app


@pytest.fixture
async def saved_views_api(
    settings_database: str, tmp_path: Path
) -> AsyncIterator[tuple[httpx.AsyncClient, UUID, UUID, SettingsStore, Path]]:
    data_dir = tmp_path / "users"
    first = await _create_user()
    second = await _create_user()
    app = _app(settings_database, data_dir)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://localhost",
        headers={"x-test-user": str(first)},
    ) as client:
        yield client, first, second, app.state.settings_store, data_dir


def _as(user_id: UUID) -> dict[str, str]:
    return {"x-test-user": str(user_id)}


async def _create(
    client: httpx.AsyncClient,
    user_id: UUID,
    name: str,
    query: str,
) -> httpx.Response:
    return await client.post(
        "/api/saved-views", json={"name": name, "query": query}, headers=_as(user_id)
    )


async def _list(client: httpx.AsyncClient, user_id: UUID) -> list[dict[str, Any]]:
    response = await client.get("/api/saved-views", headers=_as(user_id))
    assert response.status_code == 200
    payload = response.json()
    assert isinstance(payload["views"], list)
    return payload["views"]


async def test_views_are_private_persistent_and_apply_ready(
    saved_views_api: tuple[httpx.AsyncClient, UUID, UUID, SettingsStore, Path],
) -> None:
    client, first, second, store, data_dir = saved_views_api

    empty = await client.get("/api/saved-views", headers=_as(first))
    assert empty.status_code == 200
    assert empty.json() == {"views": []}
    assert empty.headers["cache-control"] == NO_STORE

    response = await _create(
        client,
        first,
        "  Applied engineer  ",
        "action=applied&q=%20engineer%20&sort=recent&page=1&page_size=20",
    )
    assert response.status_code == 201
    assert response.headers["cache-control"] == NO_STORE
    created = response.json()["view"]
    assert set(created) == {"id", "name", "query"}
    assert created["name"] == "Applied engineer"
    assert created["query"] == "q=engineer&action=applied&sort=recent"
    UUID(created["id"])

    # The stored query is apply-ready: it feeds the existing Jobs filter.
    applied = JobFilter.model_validate(dict(parse_qsl(created["query"])))
    assert applied.q == "engineer"
    assert applied.action == "applied"

    # The same logical filter in a different order/encoding is one canonical view.
    second_form = await _create(
        client,
        first,
        "Applied engineer again",
        "q=engineer&action=applied&sort=recent",
    )
    assert second_form.status_code == 201
    assert second_form.json()["view"]["query"] == created["query"]

    assert await _list(client, first) == [
        created,
        second_form.json()["view"],
    ]
    assert await _list(client, second) == []

    # The other user cannot see or delete it.
    foreign_delete = await client.delete(f"/api/saved-views/{created['id']}", headers=_as(second))
    assert foreign_delete.status_code == 404
    assert foreign_delete.headers["cache-control"] == NO_STORE
    assert await _list(client, first) == [
        created,
        second_form.json()["view"],
    ]

    # Durable: a different SettingsStore over the same database agrees.
    recreated = SettingsStore(data_dir)
    stored = await recreated.get(first)
    assert [(str(view.id), view.name, view.query) for view in stored.saved_views] == [
        (created["id"], created["name"], created["query"]),
        (
            second_form.json()["view"]["id"],
            second_form.json()["view"]["name"],
            second_form.json()["view"]["query"],
        ),
    ]
    assert (await recreated.get(second)).saved_views == []

    # The mirror is the database document, including the saved views.
    mirror = json.loads((data_dir / str(first) / "settings.json").read_text(encoding="utf-8"))
    assert mirror == stored.model_dump(mode="json")
    assert mirror["saved_views"][0]["query"] == "q=engineer&action=applied&sort=recent"
    serialized = json.dumps(mirror).lower()
    for forbidden in ("secret", "password", "token", "database_url"):
        assert forbidden not in serialized


async def test_old_documents_without_views_stay_valid_and_delete_is_idempotent(
    saved_views_api: tuple[httpx.AsyncClient, UUID, UUID, SettingsStore, Path],
) -> None:
    client, first, _second, _store, _data_dir = saved_views_api
    legacy = UserSettings.model_validate({})
    assert legacy.saved_views == []

    created = (await _create(client, first, "Remote only", "work_type=remote")).json()["view"]
    assert await _list(client, first) == [created]

    deleted = await client.delete(f"/api/saved-views/{created['id']}", headers=_as(first))
    assert deleted.status_code == 204
    assert deleted.headers["cache-control"] == NO_STORE
    assert await _list(client, first) == []

    repeated = await client.delete(f"/api/saved-views/{created['id']}", headers=_as(first))
    assert repeated.status_code == 404
    assert repeated.headers["cache-control"] == NO_STORE

    unknown = await client.delete(f"/api/saved-views/{uuid4()}", headers=_as(first))
    assert unknown.status_code == 404

    for malformed in ("not-a-uuid", "1-1-1-1-1", "00000000-0000-0000-0000-00000000000"):
        response = await client.delete(f"/api/saved-views/{malformed}", headers=_as(first))
        assert response.status_code == 422, malformed
        assert response.headers["cache-control"] == NO_STORE


@pytest.mark.parametrize(
    "query",
    [
        "unknown=1",
        "blocked_companies=Acme",
        "action=applied&action=saved",
        "action=bogus",
        "work_type=onsite&work_type=remote",
        "sort=sideways",
        "page=0",
        "page=10001",
        "page=not-a-number",
        "page_size=0",
        "page_size=101",
        "min_score=nan",
        "max_score=inf",
        "min_score=0.9&max_score=0.1",
        "posted_from=2026-02-01&posted_to=2026-01-01",
        "posted_from=not-a-date",
        "archived=yes",
        "closed=1",
        "q",
        "q=100%",
        "q=bad\x00name",
        "q=" + "a" * (MAX_QUERY_LENGTH + 1),
    ],
)
async def test_malformed_queries_are_rejected(
    saved_views_api: tuple[httpx.AsyncClient, UUID, UUID, SettingsStore, Path],
    query: str,
) -> None:
    client, first, _second, _store, _data_dir = saved_views_api
    response = await _create(client, first, "Bad filter", query)
    assert response.status_code == 422, query
    assert response.headers["cache-control"] == NO_STORE
    assert await _list(client, first) == []


@pytest.mark.parametrize(
    "name",
    ["", "   ", "x" * 101, "bad\x00name", "line\nbreak", 7, None],
)
async def test_malformed_names_are_rejected(
    saved_views_api: tuple[httpx.AsyncClient, UUID, UUID, SettingsStore, Path],
    name: Any,
) -> None:
    client, first, _second, _store, _data_dir = saved_views_api
    response = await client.post(
        "/api/saved-views",
        json={"name": name, "query": "q=engineer"},
        headers=_as(first),
    )
    assert response.status_code == 422
    assert response.headers["cache-control"] == NO_STORE
    assert await _list(client, first) == []


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "No query"},
        {"query": "q=engineer"},
        {"name": "Extra", "query": "q=engineer", "unknown": True},
        {"name": "Wrong type", "query": 5},
        {"name": "Array query", "query": ["q=engineer"]},
        [],
    ],
)
async def test_malformed_bodies_are_rejected(
    saved_views_api: tuple[httpx.AsyncClient, UUID, UUID, SettingsStore, Path],
    payload: Any,
) -> None:
    client, first, _second, _store, _data_dir = saved_views_api
    response = await client.post("/api/saved-views", json=payload, headers=_as(first))
    assert response.status_code == 422
    assert response.headers["cache-control"] == NO_STORE
    assert await _list(client, first) == []


async def test_duplicate_names_conflict_and_quota_is_enforced(
    saved_views_api: tuple[httpx.AsyncClient, UUID, UUID, SettingsStore, Path],
) -> None:
    client, first, second, _store, _data_dir = saved_views_api

    created = await _create(client, first, "My filter", "q=engineer")
    assert created.status_code == 201

    duplicate = await _create(client, first, "  My filter  ", "q=designer")
    assert duplicate.status_code == 409
    assert duplicate.headers["cache-control"] == NO_STORE
    views = await _list(client, first)
    assert len(views) == 1
    assert views[0]["query"] == "q=engineer"

    # Names are compared exactly after trimming: a different case is a new name.
    assert (await _create(client, first, "my filter", "q=designer")).status_code == 201

    # Another user may reuse the same name; isolation is per user.
    assert (await _create(client, second, "My filter", "q=manager")).status_code == 201

    for index in range(2, MAX_SAVED_VIEWS):
        response = await _create(client, first, f"View {index}", "q=engineer")
        assert response.status_code == 201, index
    assert len(await _list(client, first)) == MAX_SAVED_VIEWS

    over_quota = await _create(client, first, "One too many", "q=engineer")
    assert over_quota.status_code == 422
    assert over_quota.headers["cache-control"] == NO_STORE
    assert len(await _list(client, first)) == MAX_SAVED_VIEWS

    # Deleting frees a slot.
    victim = (await _list(client, first))[0]
    assert (
        await client.delete(f"/api/saved-views/{victim['id']}", headers=_as(first))
    ).status_code == 204
    assert (await _create(client, first, "One too many", "q=engineer")).status_code == 201


async def test_concurrent_creates_and_settings_patch_lose_nothing(
    saved_views_api: tuple[httpx.AsyncClient, UUID, UUID, SettingsStore, Path],
) -> None:
    client, first, _second, store, data_dir = saved_views_api

    creates = [
        asyncio.create_task(_create(client, first, f"Concurrent {index}", "q=engineer"))
        for index in range(10)
    ]
    settings_writes = [
        asyncio.create_task(
            store.update(first, SettingsPatch.model_validate({"sources": {"greenhouse": True}}))
        ),
        asyncio.create_task(
            store.update(first, SettingsPatch.model_validate({"auto_pipeline": True}))
        ),
        asyncio.create_task(
            store.update(first, SettingsPatch.model_validate({"followed_companies": ["Acme"]}))
        ),
    ]
    responses = await asyncio.gather(*creates)
    await asyncio.gather(*settings_writes)
    assert all(response.status_code == 201 for response in responses)

    views = await _list(client, first)
    assert sorted(view["name"] for view in views) == sorted(
        f"Concurrent {index}" for index in range(10)
    )

    committed = await store.get(first)
    assert committed.sources.greenhouse is True
    assert committed.auto_pipeline is True
    assert committed.followed_companies == ["Acme"]
    assert len(committed.saved_views) == 10

    mirror = json.loads((data_dir / str(first) / "settings.json").read_text(encoding="utf-8"))
    assert mirror == committed.model_dump(mode="json")
    assert len(mirror["saved_views"]) == 10


async def test_saved_view_preserves_tri_state_sort_direction(
    saved_views_api: tuple[httpx.AsyncClient, UUID, UUID, SettingsStore, Path],
) -> None:
    client, first, _second, _store, _data_dir = saved_views_api
    response = await _create(client, first, "Oldest posted", "sort=posted&direction=asc")
    assert response.status_code == 201
    query = response.json()["view"]["query"]
    assert query == "sort=posted&direction=asc"
    parsed = JobFilter.model_validate(dict(parse_qsl(query)))
    assert parsed.sort == "posted"
    assert parsed.direction == "asc"


async def test_duplicate_view_ids_are_rejected_without_mutation(
    saved_views_api: tuple[httpx.AsyncClient, UUID, UUID, SettingsStore, Path],
) -> None:
    client, first, _second, _store, _data_dir = saved_views_api
    first_view = (await _create(client, first, "First", "q=engineer")).json()["view"]
    second_view = (await _create(client, first, "Second", "q=designer")).json()["view"]

    settings_before = (await client.get("/api/settings", headers=_as(first))).json()
    views_before = await _list(client, first)
    assert settings_before["saved_views"] == views_before
    assert len(views_before) == 2

    tampered = [
        dict(views_before[0]),
        {**views_before[1], "id": views_before[0]["id"], "name": "Same id, new name"},
    ]
    response = await client.put("/api/settings", json={"saved_views": tampered}, headers=_as(first))
    assert response.status_code == 422
    assert response.headers["cache-control"] == NO_STORE

    assert (await client.get("/api/settings", headers=_as(first))).json() == settings_before
    assert await _list(client, first) == views_before

    # The id still names exactly one view, so one delete removes one row.
    deleted = await client.delete(f"/api/saved-views/{first_view['id']}", headers=_as(first))
    assert deleted.status_code == 204
    assert await _list(client, first) == [second_view]

    # A well-formed full-document PUT is still accepted.
    settings_after = (await client.get("/api/settings", headers=_as(first))).json()
    accepted = await client.put("/api/settings", json=settings_after, headers=_as(first))
    assert accepted.status_code == 200
    assert accepted.json()["saved_views"] == [second_view]


async def test_settings_roundtrip_canonicalizes_saved_views(
    saved_views_api: tuple[httpx.AsyncClient, UUID, UUID, SettingsStore, Path],
) -> None:
    client, first, _second, _store, _data_dir = saved_views_api
    created = (
        await _create(client, first, "Applied engineer", "action=applied&q=engineer")
    ).json()["view"]
    assert created["query"] == "q=engineer&action=applied"

    settings = (await client.get("/api/settings", headers=_as(first))).json()
    assert settings["saved_views"] == [created]

    # Direction survives the generic settings roundtrip unchanged.
    roundtrip = await client.put("/api/settings", json=settings, headers=_as(first))
    assert roundtrip.status_code == 200
    assert roundtrip.json() == settings

    # A non-canonical spelling is normalized on the same write path.
    settings["saved_views"] = [{**created, "query": "sort=posted&direction=asc&q=%20engineer%20"}]
    canonical = await client.put("/api/settings", json=settings, headers=_as(first))
    assert canonical.status_code == 200
    assert canonical.json()["saved_views"][0]["query"] == ("q=engineer&sort=posted&direction=asc")
    assert await _list(client, first) == [
        {
            "id": created["id"],
            "name": created["name"],
            "query": "q=engineer&sort=posted&direction=asc",
        }
    ]

def test_saved_closure_filter_round_trips_without_changing_existing_views() -> None:
    assert canonical_saved_query("action=open") == "action=open"
    assert canonical_saved_query("closed=false&action=open") == "action=open&closed=false"
    assert canonical_saved_query("closed=true") == "closed=true"
