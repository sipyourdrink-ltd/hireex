from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.identity import User
from app.tables.jobs import upsert_posting
from domain.jobs import normalize_posting
from domain.undo import (
    MAX_TOKEN_LENGTH,
    UndoState,
    UndoToken,
    encode_selection_token,
    encode_undo_token,
)
from domain.undo import SelectionToken as SignedSelectionToken
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database
from test_job_persistence import jobs_database as jobs_database

SECRET = "synthetic-undo-secret-only-for-task18-tests"
SOURCE = "greenhouse"
COMPANY = "Undo Synthetic Labs"


def _posting(*, source_job_id: str, company: str, offset: int) -> dict[str, Any]:
    stamp = datetime(2026, 12, 8, 9, tzinfo=UTC) - timedelta(minutes=offset)
    return {
        "source": SOURCE,
        "source_job_id": source_job_id,
        "url": f"https://boards.example.test/synthetic/{source_job_id}",
        "title": f"Synthetic Role {source_job_id}",
        "company": company,
        "location": "Remote",
        "work_type": "remote",
        "description": "Synthetic posting used only to exercise selection and undo.",
        "attribution": "Synthetic feed",
        "collected_at": stamp,
        "first_seen_at": stamp,
        "last_seen_at": stamp,
    }


async def _seed_postings(companies: list[str] | None = None) -> list[UUID]:
    companies = companies or [COMPANY] * 6
    identifiers: list[UUID] = []
    async with session_scope() as session:
        for index, company in enumerate(companies):
            created = await upsert_posting(
                session,
                normalize_posting(
                    _posting(
                        source_job_id=f"undo-{index}",
                        company=company,
                        offset=index,
                    )
                ),
            )
            identifiers.append(created.id)
    return identifiers


async def _seed_bulk_postings(count: int) -> None:
    async with session_scope() as session:
        await session.execute(
            text(
                """
                INSERT INTO job_postings (
                    dedup_key, source, source_job_id, url, title, company,
                    location, work_type, keywords, description, attribution,
                    collected_at, first_seen_at, last_seen_at
                )
                SELECT
                    md5('bulk-undo-a-' || series.value) || md5('bulk-undo-b-' || series.value),
                    :source,
                    'bulk-' || series.value,
                    'https://boards.example.test/bulk/' || series.value,
                    'Bulk Synthetic Role ' || series.value,
                    'Bulk Synthetic Company',
                    'Remote',
                    'remote',
                    '[]'::jsonb,
                    'Synthetic bulk posting used only to exercise the selection cap.',
                    'Synthetic bulk feed',
                    now(), now(), now()
                FROM generate_series(1, :count) AS series(value)
                """
            ),
            {"source": SOURCE, "count": count},
        )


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


def _as(user_id: UUID) -> dict[str, str]:
    return {"x-test-user": str(user_id)}


def _app(database_url: str, data_dir: Path) -> Any:
    return create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            jwt_secret=SECRET,
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=_verifier,
    )


async def _state(client: httpx.AsyncClient, user_id: UUID, posting_id: UUID) -> dict[str, Any]:
    response = await client.get(f"/api/jobs/{posting_id}/state", headers=_as(user_id))
    assert response.status_code == 200
    payload = response.json()
    assert isinstance(payload, dict)
    return payload


async def _selection_token(client: httpx.AsyncClient, user_id: UUID, filter: dict[str, Any]) -> str:
    response = await client.post(
        "/api/jobs/selection", json={"filter": filter}, headers=_as(user_id)
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert isinstance(payload["token"], str)
    assert isinstance(payload["expires_at"], str)
    return str(payload["token"])


@pytest.fixture
async def undo_api(
    jobs_database: str, tmp_path: Path
) -> AsyncIterator[tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any]]:
    first_user = await _create_user()
    second_user = await _create_user()
    identifiers = await _seed_postings()
    app = _app(jobs_database, tmp_path / "users")
    transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://localhost",
        headers=_as(first_user),
    ) as client:
        yield (
            client,
            first_user,
            second_user,
            identifiers,
            app.state.settings_store,
            jobs_database,
            app,
        )


async def test_all_matching_and_undo_restore_actual_previous_state(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, first_user, second_user, ids, _store, _url, _app_instance = undo_api
    headers = _as(first_user)
    previous_rows: dict[UUID, dict[str, Any]] = {
        ids[1]: {
            "action": "open",
            "archived": True,
            "note": "Keep this private note",
            "reason": "Keep this reason",
        },
        ids[2]: {"action": "saved", "archived": False, "note": None, "reason": None},
        ids[4]: {
            "action": "interview",
            "archived": True,
            "note": "Interview note",
            "reason": "Interview reason",
        },
        ids[5]: {"action": "skipped", "archived": False, "note": None, "reason": None},
    }
    async with session_scope(user_id=first_user) as session:
        for posting_id, state in previous_rows.items():
            await session.execute(
                text(
                    "INSERT INTO user_job_states "
                    "(user_id, posting_id, action, archived, note, reason) "
                    "VALUES (:user_id, :posting_id, :action, :archived, :note, :reason)"
                ),
                {
                    "user_id": first_user,
                    "posting_id": posting_id,
                    "action": state["action"],
                    "archived": state["archived"],
                    "note": state["note"],
                    "reason": state["reason"],
                },
            )

    # Three pages of two rows: page boundaries must not limit the selection.
    token = await _selection_token(
        client, first_user, {"source": SOURCE, "page": 1, "page_size": 2}
    )
    applied = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "all_matching", "token": token}, "action": "applied"},
        headers=headers,
    )
    assert applied.status_code == 200, applied.text
    payload = applied.json()
    assert payload["affected"] == 6
    assert len(payload["previous"]) == 6
    assert len(payload["current"]) == 6
    assert [entry["posting_id"] for entry in payload["previous"]] == sorted(
        str(identifier) for identifier in ids
    )
    assert all(entry["action"] == "applied" for entry in payload["current"])
    assert isinstance(payload["undo_token"], str)
    for identifier in ids:
        assert (await _state(client, first_user, identifier))["action"] == "applied"

    undone = await client.post(
        "/api/jobs/undo", json={"token": payload["undo_token"]}, headers=headers
    )
    assert undone.status_code == 200, undone.text
    restored = undone.json()
    assert restored["affected"] == 6
    assert restored["undo_token"] is None
    assert len(restored["previous"]) == 6
    assert len(restored["current"]) == 6
    assert [entry["posting_id"] for entry in restored["current"]] == sorted(
        str(identifier) for identifier in ids
    )

    for identifier in ids:
        state = await _state(client, first_user, identifier)
        expected = previous_rows.get(
            identifier,
            {"action": "open", "archived": False, "note": None, "reason": None},
        )
        assert state["action"] == expected["action"]
        assert state["archived"] == expected["archived"]
        assert state["note"] == expected["note"]
        assert state["reason"] == expected["reason"]

    second_state = await _state(client, second_user, ids[0])
    assert second_state["action"] == "open"

    async with session_scope() as session:
        events = await session.scalar(
            text("SELECT count(*) FROM user_job_events WHERE user_id = :user_id"),
            {"user_id": first_user},
        )
    assert events == 12


async def test_selection_is_user_bound_and_cannot_be_reused_across_endpoints(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, first_user, second_user, ids, _store, _url, _app_instance = undo_api
    token = await _selection_token(client, first_user, {"source": SOURCE})

    cross_user = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "all_matching", "token": token}, "action": "applied"},
        headers=_as(second_user),
    )
    assert cross_user.status_code == 403
    assert (await _state(client, second_user, ids[0]))["action"] == "open"

    applied = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "all_matching", "token": token}, "action": "applied"},
        headers=_as(first_user),
    )
    assert applied.status_code == 200
    undo_token = applied.json()["undo_token"]

    cross_user_undo = await client.post(
        "/api/jobs/undo", json={"token": undo_token}, headers=_as(second_user)
    )
    assert cross_user_undo.status_code == 403
    assert (await _state(client, first_user, ids[0]))["action"] == "applied"

    wrong_kind = await client.post("/api/jobs/undo", json={"token": token}, headers=_as(first_user))
    assert wrong_kind.status_code == 400

    wrong_kind_action = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "all_matching", "token": undo_token}, "action": "open"},
        headers=_as(first_user),
    )
    assert wrong_kind_action.status_code == 400

    tampered = _mutate_signature_byte(token)
    malformed = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "all_matching", "token": tampered}, "action": "open"},
        headers=_as(first_user),
    )
    assert malformed.status_code == 400

    garbage = await client.post(
        "/api/jobs/undo", json={"token": "not-a-signed-token"}, headers=_as(first_user)
    )
    assert garbage.status_code == 400


async def test_expired_tokens_fail_safely_without_mutation(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, first_user, _second_user, ids, _store, _url, _app_instance = undo_api
    past = datetime.now(UTC) - timedelta(seconds=1)

    expired_selection = encode_selection_token(
        SECRET,
        SignedSelectionToken(filters={"source": SOURCE}, expires_at=past, user_id=first_user),
    )
    rejected_selection = await client.post(
        "/api/jobs/actions",
        json={
            "selection": {"kind": "all_matching", "token": expired_selection},
            "action": "applied",
        },
        headers=_as(first_user),
    )
    assert rejected_selection.status_code == 410
    assert (await _state(client, first_user, ids[0]))["action"] == "open"

    previous = UndoState(
        posting_id=ids[0],
        action="open",
        archived=False,
        note=None,
        reason=None,
        updated_at=None,
    )
    resulting = UndoState(
        posting_id=ids[0],
        action="applied",
        archived=False,
        note=None,
        reason=None,
        updated_at=None,
    )
    expired_undo = encode_undo_token(
        SECRET,
        UndoToken(
            previous_states=[previous],
            resulting_states=[resulting],
            expires_at=past,
            user_id=first_user,
            action="applied",
        ),
    )
    rejected_undo = await client.post(
        "/api/jobs/undo", json={"token": expired_undo}, headers=_as(first_user)
    )
    assert rejected_undo.status_code == 410
    assert (await _state(client, first_user, ids[0]))["action"] == "open"


async def test_undo_replay_is_idempotent_and_concurrent_undo_writes_once(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, first_user, _second_user, ids, _store, _url, _app_instance = undo_api
    headers = _as(first_user)
    selected = [str(identifier) for identifier in ids[:3]]
    applied = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "ids", "ids": selected}, "action": "applied"},
        headers=headers,
    )
    assert applied.status_code == 200
    token = applied.json()["undo_token"]

    first, second = await asyncio.gather(
        client.post("/api/jobs/undo", json={"token": token}, headers=headers),
        client.post("/api/jobs/undo", json={"token": token}, headers=headers),
    )
    assert {first.status_code, second.status_code} == {200}
    assert first.json()["affected"] + second.json()["affected"] == 3

    replay = await client.post("/api/jobs/undo", json={"token": token}, headers=headers)
    assert replay.status_code == 200
    replay_payload = replay.json()
    assert replay_payload["affected"] == 0
    assert replay_payload["previous"] == replay_payload["current"]

    async with session_scope() as session:
        events = await session.scalar(
            text("SELECT count(*) FROM user_job_events WHERE user_id = :user_id"),
            {"user_id": first_user},
        )
    assert events == 6


async def test_intervening_change_conflicts_without_partial_restore(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, first_user, _second_user, ids, _store, _url, _app_instance = undo_api
    headers = _as(first_user)
    selected = [str(identifier) for identifier in ids[:3]]
    applied = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "ids", "ids": selected}, "action": "applied"},
        headers=headers,
    )
    assert applied.status_code == 200
    token = applied.json()["undo_token"]

    noted = await client.put(
        f"/api/jobs/{ids[0]}/note",
        json={"note": "Changed after the action"},
        headers=headers,
    )
    assert noted.status_code == 200

    conflict = await client.post("/api/jobs/undo", json={"token": token}, headers=headers)
    assert conflict.status_code == 409

    assert (await _state(client, first_user, ids[0]))["note"] == "Changed after the action"
    assert (await _state(client, first_user, ids[0]))["action"] == "applied"
    assert (await _state(client, first_user, ids[1]))["action"] == "applied"
    assert (await _state(client, first_user, ids[2]))["action"] == "applied"


async def test_selection_over_500_is_rejected_before_any_mutation(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, _first_user, second_user, _ids, _store, _url, _app_instance = undo_api
    await _seed_bulk_postings(505)
    token = await _selection_token(client, second_user, {"source": SOURCE})
    rejected = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "all_matching", "token": token}, "action": "applied"},
        headers=_as(second_user),
    )
    assert rejected.status_code == 413
    async with session_scope() as session:
        state_count = await session.scalar(
            text("SELECT count(*) FROM user_job_states WHERE user_id = :user_id"),
            {"user_id": second_user},
        )
    assert state_count == 0


async def test_all_matching_rereads_blocklist_and_ignores_client_blocklist(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, first_user, _second_user, ids, store, _url, _app_instance = undo_api
    headers = _as(first_user)

    rejected = await client.post(
        "/api/jobs/selection",
        json={"filter": {"source": SOURCE, "blocked_companies": [COMPANY]}},
        headers=headers,
    )
    assert rejected.status_code == 400

    token = await _selection_token(client, first_user, {"source": SOURCE})
    await store.update(first_user, SettingsPatch(blocked_companies=[COMPANY]))
    applied = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "all_matching", "token": token}, "action": "applied"},
        headers=headers,
    )
    assert applied.status_code == 200
    assert applied.json()["affected"] == 0
    for identifier in ids:
        assert (await _state(client, first_user, identifier))["action"] == "open"


async def test_undo_survives_app_restart(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
    tmp_path: Path,
) -> None:
    client, first_user, _second_user, ids, _store, url, _app_instance = undo_api
    headers = _as(first_user)
    applied = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "ids", "ids": [str(ids[0])]}, "action": "saved"},
        headers=headers,
    )
    assert applied.status_code == 200
    token = applied.json()["undo_token"]

    restarted = _app(url, tmp_path / "restarted-users")
    transport = httpx.ASGITransport(app=restarted)  # type: ignore[arg-type]
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost", headers=headers
    ) as restarted_client:
        undone = await restarted_client.post("/api/jobs/undo", json={"token": token})
        assert undone.status_code == 200, undone.text
        assert undone.json()["affected"] == 1
        assert (await _state(restarted_client, first_user, ids[0]))["action"] == "open"


async def test_ids_results_are_deterministic_and_affected_counts_real_changes(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, first_user, _second_user, ids, _store, _url, _app_instance = undo_api
    headers = _as(first_user)
    requested = [str(ids[2]), str(ids[0]), str(ids[1])]
    applied = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "ids", "ids": requested}, "action": "applied"},
        headers=headers,
    )
    assert applied.status_code == 200
    payload = applied.json()
    assert payload["affected"] == 3
    assert [entry["posting_id"] for entry in payload["previous"]] == sorted(requested)
    assert [entry["posting_id"] for entry in payload["current"]] == sorted(requested)

    repeated = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "ids", "ids": requested}, "action": "applied"},
        headers=headers,
    )
    assert repeated.status_code == 200
    repeated_payload = repeated.json()
    assert repeated_payload["affected"] == 0
    assert repeated_payload["previous"] == repeated_payload["current"]
    assert [entry["posting_id"] for entry in repeated_payload["previous"]] == sorted(requested)


async def test_oversized_token_is_rejected(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, first_user, _second_user, _ids, _store, _url, _app_instance = undo_api
    oversized = "x" * (MAX_TOKEN_LENGTH + 1)
    rejected = await client.post(
        "/api/jobs/undo", json={"token": oversized}, headers=_as(first_user)
    )
    assert rejected.status_code in {413, 422}


async def test_same_action_new_reason_undo_clears_reason_and_audits_truthfully(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, first_user, _second_user, ids, _store, _url, _app_instance = undo_api
    headers = _as(first_user)
    posting_id = ids[0]

    applied = await client.post(
        "/api/jobs/actions",
        json={"selection": {"kind": "ids", "ids": [str(posting_id)]}, "action": "applied"},
        headers=headers,
    )
    assert applied.status_code == 200
    assert applied.json()["current"][0]["reason"] is None

    with_reason = await client.post(
        "/api/jobs/actions",
        json={
            "selection": {"kind": "ids", "ids": [str(posting_id)]},
            "action": "applied",
            "reason": "why",
        },
        headers=headers,
    )
    assert with_reason.status_code == 200
    with_reason_payload = with_reason.json()
    assert with_reason_payload["affected"] == 1
    assert with_reason_payload["previous"][0]["reason"] is None
    assert with_reason_payload["current"][0]["reason"] == "why"

    undone = await client.post(
        "/api/jobs/undo",
        json={"token": with_reason_payload["undo_token"]},
        headers=headers,
    )
    assert undone.status_code == 200, undone.text
    undone_payload = undone.json()
    assert undone_payload["affected"] == 1
    assert undone_payload["previous"][0]["reason"] == "why"
    assert undone_payload["current"][0]["reason"] is None

    state = await _state(client, first_user, posting_id)
    assert state["action"] == "applied"
    assert state["reason"] is None

    history = await client.get(f"/api/jobs/{posting_id}/history", headers=headers)
    events = history.json()["events"]
    assert [(event["previous_action"], event["action"], event["reason"]) for event in events] == [
        ("open", "applied", None),
        ("applied", "applied", "why"),
        ("applied", "applied", None),
    ]


async def test_same_action_undo_clears_note_and_reports_truthful_affected(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, first_user, _second_user, ids, _store, _url, _app_instance = undo_api
    headers = _as(first_user)
    posting_id = ids[0]
    async with session_scope(user_id=first_user) as session:
        await session.execute(
            text(
                "INSERT INTO user_job_states "
                "(user_id, posting_id, action, archived, note, reason) "
                "VALUES (:user_id, :posting_id, 'applied', false, :note, NULL)"
            ),
            {
                "user_id": first_user,
                "posting_id": posting_id,
                "note": "temporary note",
            },
        )

    previous = UndoState(
        posting_id=posting_id,
        action="applied",
        archived=False,
        note=None,
        reason=None,
        updated_at=None,
    )
    resulting = UndoState(
        posting_id=posting_id,
        action="applied",
        archived=False,
        note="temporary note",
        reason=None,
        updated_at=None,
    )
    token = encode_undo_token(
        SECRET,
        UndoToken(
            previous_states=[previous],
            resulting_states=[resulting],
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
            user_id=first_user,
            action="applied",
        ),
    )
    undone = await client.post("/api/jobs/undo", json={"token": token}, headers=headers)
    assert undone.status_code == 200, undone.text
    payload = undone.json()
    assert payload["affected"] == 1
    assert payload["previous"][0]["note"] == "temporary note"
    assert payload["current"][0]["note"] is None
    assert (await _state(client, first_user, posting_id))["note"] is None

    async with session_scope() as session:
        events = (
            await session.execute(
                text(
                    "SELECT previous_action, action, note FROM user_job_events "
                    "WHERE user_id = :user_id AND posting_id = :posting_id ORDER BY id"
                ),
                {"user_id": first_user, "posting_id": posting_id},
            )
        ).all()
    assert [(row.previous_action, row.action, row.note) for row in events] == [
        ("applied", "applied", None)
    ]


_B64URL_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def _mutate_signature_padding_bits(token: str) -> str:
    """Change only signature bits the base64 decoder normally ignores."""

    payload, signature = token.split(".")
    index = _B64URL_ALPHABET.index(signature[-1])
    variant = _B64URL_ALPHABET[index ^ 1]
    return f"{payload}.{signature[:-1]}{variant}"


def _mutate_signature_byte(token: str) -> str:
    """Deterministically flip one decoded signature byte and re-encode."""

    payload, signature = token.split(".")
    padding = "=" * (-len(signature) % 4)
    raw = bytearray(base64.urlsafe_b64decode(signature + padding))
    raw[0] ^= 0x01
    mutated = base64.urlsafe_b64encode(bytes(raw)).rstrip(b"=").decode("ascii")
    return f"{payload}.{mutated}"


async def test_noncanonical_base64_and_padded_segments_are_rejected(
    undo_api: tuple[httpx.AsyncClient, UUID, UUID, list[UUID], SettingsStore, str, Any],
) -> None:
    client, first_user, _second_user, _ids, _store, _url, _app_instance = undo_api
    headers = _as(first_user)
    token = await _selection_token(client, first_user, {"source": SOURCE})

    noncanonical = _mutate_signature_padding_bits(token)
    assert noncanonical != token
    rejected = await client.post(
        "/api/jobs/actions",
        json={
            "selection": {"kind": "all_matching", "token": noncanonical},
            "action": "applied",
        },
        headers=headers,
    )
    assert rejected.status_code == 400

    payload, signature = token.split(".")
    padded = f"{payload}.{signature}="
    padded_rejected = await client.post("/api/jobs/undo", json={"token": padded}, headers=headers)
    assert padded_rejected.status_code == 400
