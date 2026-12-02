"""MT-700-followup — ``load_user_settings`` must resolve email → UUID.

Background (commit a65e315):
    The CLI ``__main__.py ingest --user-id admin@hireex.ai`` shape
    threaded the raw email through to asyncpg as a VARCHAR. Postgres
    refused the ``users.id (uuid) = $1::varchar`` compare with
    ``operator does not exist: uuid = character varying`` and the CLI
    crashed.

    The fix tries ``UUID(candidate)`` first; on failure, when the
    candidate has an ``@`` it falls through to a
    ``SELECT id FROM users WHERE lower(email) = lower(:e)`` lookup so
    both shapes (UUID-direct, email) terminate at the user_settings
    SELECT with a real UUID parameter.

This test pins the resolution path against an in-memory session so the
fix never silently regresses. We assert:

* a UUID input never executes the email-lookup branch (fast path),
* an email input executes the email lookup AND returns the same shape
  as the UUID-direct path,
* an unknown email returns the defaults (no row),
* a non-email, non-UUID string returns defaults (no DB call wasted).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest

from core.settings_store import _DEFAULTS, load_user_settings

_UID = UUID("00000000-0000-4000-8000-000000000700")
_EMAIL = "mt700@example.com"


class _RowResult:
    """Shape-compatible with ``Result.fetchone()`` consumers."""

    def __init__(self, row: tuple[Any, ...] | None) -> None:
        self._row = row

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class _Recorder:
    """Tiny recording session that answers the two queries we issue.

    Question 1 — the email-resolution probe:
        ``SELECT id FROM users WHERE lower(email) = lower(:e)``

    Question 2 — the user_settings fetch:
        ``SELECT … FROM user_settings WHERE user_id = :uid``

    The recorder asserts the second query's bound parameter is a
    UUID instance — that's the bug fix the test is anchoring.
    """

    def __init__(
        self,
        *,
        users_lookup: tuple[Any, ...] | None,
        settings_row: tuple[Any, ...] | None,
    ) -> None:
        self._users_lookup = users_lookup
        self._settings_row = settings_row
        self.email_lookup_calls: int = 0
        self.settings_lookup_calls: int = 0
        self.last_uid_bind_type: type | None = None

    async def execute(self, stmt: Any) -> _RowResult:
        sql = str(stmt)
        params = getattr(stmt, "_bindparams", {}) or {}
        if "FROM users" in sql:
            self.email_lookup_calls += 1
            return _RowResult(self._users_lookup)
        if "FROM user_settings" in sql:
            self.settings_lookup_calls += 1
            uid_bind = params.get("uid")
            self.last_uid_bind_type = (
                type(uid_bind.value) if uid_bind is not None else None
            )
            return _RowResult(self._settings_row)
        # Catch-all so an unexpected query loud-fails — we want any
        # future change to load_user_settings's SQL surface to land
        # here as a tripped-test, not a silent default.
        raise AssertionError(f"unexpected SQL in test: {sql}")

    async def commit(self) -> None:
        return None

    async def close(self) -> None:
        return None


@pytest.fixture
def patched_session(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    """Wire ``core.db.engine.get_session`` to the in-memory recorder."""
    recorder = _Recorder(
        users_lookup=(_UID,),
        settings_row=(
            None,  # archetype
            None,  # skipped_onboarding
            "openrouter",  # backend
            "model-x",  # model_default
            "model-y",  # model_fallback
            "https://or",  # base_url
            None,  # prefilter_model
            None,  # source_enabled
            None,  # dedup_cosine_threshold
            None,  # dedup_similar_threshold
            None,  # openrouter_api_key
            None,  # tavily_api_key
            None,  # linkedin_username
            None,  # linkedin_password
        ),
    )

    @asynccontextmanager
    async def _fake_session() -> Any:
        yield recorder

    import core.db.engine as engine_mod

    monkeypatch.setattr(engine_mod, "get_session", _fake_session)
    return recorder


def test_email_resolves_to_uuid_and_returns_settings(
    patched_session: _Recorder,
) -> None:
    """Email-input path resolves email → UUID, then loads settings."""
    result = load_user_settings(user_id=_EMAIL)  # type: ignore[arg-type]

    assert result["backend"] == "openrouter"
    assert result["model_default"] == "model-x"
    # MT-700-followup proof: the email-lookup branch fired once.
    assert patched_session.email_lookup_calls == 1
    assert patched_session.settings_lookup_calls == 1
    # The bug-fix anchor: the user_settings SELECT received a real UUID
    # via bindparam, not a Python str. asyncpg's UUID handling rides on
    # this — a str parameter would force VARCHAR inference and bring
    # back the original "operator does not exist: uuid = character
    # varying" failure.
    assert patched_session.last_uid_bind_type is UUID, (
        f"MT-700-followup regression: user_settings query bind type was "
        f"{patched_session.last_uid_bind_type}; must be UUID."
    )


def test_uuid_direct_skips_email_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """UUID-input path must not pay the email-resolution round-trip."""
    recorder = _Recorder(
        users_lookup=None,  # would fail if email path ran by mistake
        settings_row=None,  # → defaults
    )

    @asynccontextmanager
    async def _fake_session() -> Any:
        yield recorder

    import core.db.engine as engine_mod

    monkeypatch.setattr(engine_mod, "get_session", _fake_session)

    result = load_user_settings(user_id=_UID)

    # Pure-UUID input: no email round-trip, exactly one settings probe.
    assert recorder.email_lookup_calls == 0
    assert recorder.settings_lookup_calls == 1
    # No row → defaults.
    assert result == _DEFAULTS or result.keys() == _DEFAULTS.keys()


def test_uuid_input_and_email_input_agree_on_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both paths terminate at the same SELECT and produce the same dict.

    This is the higher-leverage assertion: a future caller pivoting
    between admin-CLI (email) and API request (UUID) must see an
    identical settings dict for the same logical user.
    """
    settings_row = (
        "scientist",  # archetype
        False,  # skipped_onboarding
        "openrouter",  # backend
        "m-default",  # model_default
        "m-fallback",  # model_fallback
        "https://or",  # base_url
        "m-prefilter",  # prefilter_model
        None,  # source_enabled
        None,  # dedup_cosine_threshold
        None,  # dedup_similar_threshold
        "or-key",  # openrouter_api_key
        "tav-key",  # tavily_api_key
        "li-user",  # linkedin_username
        "li-pass",  # linkedin_password
    )

    @asynccontextmanager
    async def _factory_uuid() -> Any:
        yield _Recorder(users_lookup=None, settings_row=settings_row)

    @asynccontextmanager
    async def _factory_email() -> Any:
        yield _Recorder(users_lookup=(_UID,), settings_row=settings_row)

    import core.db.engine as engine_mod

    monkeypatch.setattr(engine_mod, "get_session", _factory_uuid)
    via_uuid = load_user_settings(user_id=_UID)

    monkeypatch.setattr(engine_mod, "get_session", _factory_email)
    via_email = load_user_settings(user_id=_EMAIL)  # type: ignore[arg-type]

    assert via_uuid == via_email, (
        "MT-700-followup contract: email-input and UUID-input paths "
        "must produce byte-identical settings dicts for the same user."
    )


def test_unknown_email_returns_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An email that doesn't map to any users.id falls back to defaults."""
    recorder = _Recorder(users_lookup=None, settings_row=None)

    @asynccontextmanager
    async def _fake_session() -> Any:
        yield recorder

    import core.db.engine as engine_mod

    monkeypatch.setattr(engine_mod, "get_session", _fake_session)

    result = load_user_settings(user_id="ghost@nowhere.test")  # type: ignore[arg-type]

    # Email-lookup ran exactly once and came back empty → no
    # user_settings probe at all (defaults short-circuit).
    assert recorder.email_lookup_calls == 1
    assert recorder.settings_lookup_calls == 0
    assert result == dict(_DEFAULTS)


def test_non_uuid_non_email_string_returns_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A garbage string (no ``@``) must NOT touch the DB at all."""
    recorder = _Recorder(users_lookup=None, settings_row=None)

    @asynccontextmanager
    async def _fake_session() -> Any:
        yield recorder

    import core.db.engine as engine_mod

    monkeypatch.setattr(engine_mod, "get_session", _fake_session)

    result = load_user_settings(user_id="not-a-uuid-or-email")  # type: ignore[arg-type]

    # No DB calls at all on this branch — the resolver bails early.
    assert recorder.email_lookup_calls == 0
    assert recorder.settings_lookup_calls == 0
    assert result == dict(_DEFAULTS)


def test_none_user_id_returns_defaults_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Background callers (``user_id=None``) get defaults + a log line."""
    import logging

    with caplog.at_level(logging.WARNING):
        result = load_user_settings(None)

    assert result == dict(_DEFAULTS)
    assert any(
        "load_user_settings called without user_id" in rec.message
        for rec in caplog.records
    )
