"""Offline regression contracts for the assigned runtime scanning findings."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from api.cache import TTLCache
from api.routes import jobs
from api.routes.admin import docs
from core import proc_manager
from fastapi import HTTPException, Request, Response

from app.routes import admin
from domain.posting_fields import _description_candidates


def test_cache_key_uses_sha256_without_changing_serialization() -> None:
    params = {"user_id": "synthetic-user", "q": "Python", "offset": 0}
    expected = hashlib.sha256(
        json.dumps(params, sort_keys=True, default=str).encode()
    ).hexdigest()
    assert TTLCache.key(params) == expected
    assert TTLCache.key(dict(reversed(list(params.items())))) == expected
    assert TTLCache.key({**params, "user_id": "another-user"}) != expected


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Required Python experience. Must know SQL.", [
            "Required Python experience.", "Must know SQL.",
        ]),
        ("Required Python! 3 years required? Familiarity with SQL.", [
            "Required Python!", "3 years required?", "Familiarity with SQL.",
        ]),
        ("Required Python. experience with SQL.", [
            "Required Python. experience with SQL.",
        ]),
        ("Required Python.\t\tMust know SQL.", [
            "Required Python.", "Must know SQL.",
        ]),
        ("Required Python. Équipe internationale.", [
            "Required Python. Équipe internationale.",
        ]),
        (" Required Python.\n Must know SQL. ", [
            "Required Python.", "Must know SQL.",
        ]),
        ("", []),
    ],
)
def test_description_sentence_boundaries_preserve_candidates(
    description: str, expected: list[str]
) -> None:
    assert _description_candidates(SimpleNamespace(description=description)) == expected


@pytest.mark.parametrize(
    ("email", "valid"),
    [
        ("person@example.test", True),
        ("person+tag@sub.example.test", True),
        (" person@example.test ", True),
        ("person@example", False),
        ("@example.test", False),
        ("person@.test", False),
        ("person@example.", False),
        ("person@other@example.test", False),
        ("person name@example.test", False),
        ("person@exam\tple.test", False),
    ],
)
async def test_invitation_address_contract(
    email: str, valid: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = SimpleNamespace(accept_path="/accept", token="synthetic")
    create = AsyncMock(return_value=result)
    monkeypatch.setattr(admin.service, "create_invitation", create)
    monkeypatch.setattr(admin, "require_not_demo", lambda request: None)
    request = Request({
        "type": "http",
        "app": SimpleNamespace(state=SimpleNamespace()),
    })
    body = admin.InvitationRequest(email=email)
    if valid:
        assert await admin.create_invitation(
            body, request, Response(), actor=SimpleNamespace()
        ) is result
        assert create.call_args.kwargs["email"] == email.strip()
    else:
        with pytest.raises(HTTPException) as error:
            await admin.create_invitation(
                body, request, Response(), actor=SimpleNamespace()
            )
        assert error.value.status_code == 422
        create.assert_not_awaited()


def test_translation_path_requires_a_registered_slug() -> None:
    for slug, source in docs._SLUG_TO_PATH.items():
        assert docs._ru_path(slug) == docs._RU_ROOT / source.relative_to(docs._DOCS_ROOT)
    with pytest.raises(KeyError):
        docs._ru_path("not-a-registered-document")


async def test_docs_keep_english_content_when_translation_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "guide.md"
    source.write_text("# Synthetic guide\nContent.", encoding="utf-8")
    translation = tmp_path / "ru" / "guide.md"
    monkeypatch.setattr(docs, "_SLUG_TO_PATH", {"guide": source})
    monkeypatch.setattr(docs, "_ru_path", lambda slug: translation)
    result = await docs.docs_get("guide")
    assert result["content_md"] == "# Synthetic guide\nContent."
    assert result["content_md_ru"] is None
    assert result["last_updated"] is not None


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    popen = MagicMock()
    popen.return_value.pid = 1234
    popen.return_value.poll.return_value = None
    monkeypatch.setattr(proc_manager.subprocess, "Popen", popen)
    monkeypatch.setattr(proc_manager.threading, "Thread", MagicMock())
    from core.cache import proc_metrics

    monkeypatch.setattr(proc_metrics, "reset_sync", MagicMock())
    return popen


@pytest.mark.parametrize(
    ("name", "args", "expected"),
    [
        ("ingest", ["Platform Engineer", "-l", "Tel Aviv", "--limit=30"],
         ["--location=Tel Aviv", "--limit=30", "--", "Platform Engineer"]),
        ("score", ["-b10", "--max-concurrent", "5", "--one-pass"],
         ["--batch-size=10", "--max-concurrent=5", "--one-pass"]),
        ("verify", ["--batch-size", "50", "--dry-run"],
         ["--batch-size=50", "--dry-run"]),
        ("ingest", ["--source", "remoteok", "--no-fetch-details"],
         ["--source=remoteok", "--no-fetch-details"]),
    ],
)
async def test_process_spawn_keeps_values_tied_to_declared_options(
    name: str, args: list[str], expected: list[str], spawned: MagicMock
) -> None:
    manager = proc_manager.ProcManager()
    status = manager.start(name, args)
    call = spawned.call_args
    assert call.args[0][2] == name
    assert call.args[0][3:] == expected
    assert call.kwargs["shell"] is False
    assert status.args == args


@pytest.mark.parametrize("name", proc_manager.ALLOWED_NAMES)
async def test_process_defaults_remain_supported(name: str, spawned: MagicMock) -> None:
    manager = proc_manager.ProcManager()
    status = manager.start(name)
    assert status.args == manager.default_args(name)
    spawned.assert_called_once()


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("score", ["--unsupported"]),
        ("score", ["--batch-size"]),
        ("verify", ["unexpected-position"]),
        ("ingest", ["first-query", "second-query"]),
    ],
)
async def test_invalid_process_arguments_never_spawn(
    name: str, args: list[str], spawned: MagicMock
) -> None:
    with pytest.raises(ValueError):
        proc_manager.ProcManager().start(name, args)
    spawned.assert_not_called()


async def _list_jobs(session: AsyncMock, sort: str, **filters: object) -> object:
    return await jobs.list_jobs(
        session=session,
        current_user=SimpleNamespace(id=uuid4()),
        limit=50, offset=0, sort=sort, action=None,
        min_score=None, max_score=None, remote_only=False, work_type_in=None,
        posted_after=None, collected_after=None, company_in=None,
        country_in=None, source_in=None, is_archived=None, include_archived=False,
        q=None, **filters,
    )


@pytest.mark.parametrize("sort", ["unsupported_column", "-unsupported_column"])
async def test_unregistered_job_sort_never_executes(sort: str) -> None:
    session = AsyncMock()
    with pytest.raises(HTTPException) as error:
        await _list_jobs(session, sort)
    assert error.value.status_code == 400
    session.execute.assert_not_awaited()


async def test_job_sort_cannot_fall_back_to_a_request_column(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A registry mismatch must fail closed instead of copying a request field
    # into SQL. This is a maintenance regression, not a SQL input payload.
    monkeypatch.setattr(jobs, "_SORT_ALLOWED", {*jobs._SORT_ALLOWED, "unmapped_column"})
    session = AsyncMock()
    with pytest.raises(HTTPException) as error:
        await _list_jobs(session, "unmapped_column")
    assert error.value.status_code == 400
    session.execute.assert_not_awaited()


@pytest.mark.parametrize("descending", [False, True])
async def test_every_supported_job_sort_uses_a_registered_expression(descending: bool) -> None:
    for key in jobs._SORT_ALLOWED:
        result = MagicMock()
        result.mappings.return_value = []
        result.scalar.return_value = 0
        session = AsyncMock()
        session.execute.return_value = result
        await _list_jobs(session, ("-" if descending else "") + key)
        sql = str(session.execute.call_args_list[0].args[0])
        expression = {**jobs._SORT_COLUMN_MAP, **jobs._SORT_EXPR_MAP}[key]
        if key in jobs._SORT_CASE_INSENSITIVE:
            expression = f"LOWER({expression})"
        direction = "DESC" if descending else "ASC"
        assert f"ORDER BY {expression} {direction} NULLS LAST" in sql
        assert session.execute.call_args_list[0].args[1]["limit"] == 50
