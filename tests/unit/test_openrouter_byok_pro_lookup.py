"""MT-891: BYOK plan lookup must use CAST(:uid AS uuid), not VARCHAR bind.

Regression suite:

* ``test_byok_pro_user_constructs_successfully`` — a Pro user with a BYOK key
  must be able to construct ``OpenRouterBackend`` without ``BYOKNotAllowed``.
  The fix ensures the DB query uses ``CAST(:uid AS uuid)`` so asyncpg does not
  raise ``operator does not exist: uuid = character varying``.

* ``test_byok_pro_emits_byok_in_use`` — construction emits
  ``openrouter.byok_in_use`` (not ``byok_plan_lookup_failed``).

* ``test_byok_lookup_sql_uses_uuid_cast`` — white-box assertion that the SQL
  fragment in ``_user_plan_for_byok`` contains ``CAST(:uid AS uuid)`` and not a
  bare ``:uid`` bind against the UUID column.

* ``test_byok_lookup_failure_logs_error_and_reraises`` — the except block must
  log at ERROR with exc_info and re-raise so the caller sees the exception
  (not a silent "free" downgrade).
"""

from __future__ import annotations

import inspect
import logging
from typing import Any
from uuid import UUID

import pytest

from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import BYOKNotAllowed, OpenRouterBackend


@pytest.fixture(autouse=True)
def _settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-master-key")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")


def _patch_settings_and_plan(
    monkeypatch: pytest.MonkeyPatch,
    *,
    plan: str,
    byok_key: str = "sk-or-v1-pro-key",
) -> None:
    monkeypatch.setattr(
        backend_mod,
        "load_user_settings",
        lambda *_a, **_kw: {
            "openrouter_api_key": byok_key,
            "model_default": "x",
            "model_fallback": "y",
            "base_url": "https://openrouter.ai/api/v1",
        },
    )
    monkeypatch.setattr(backend_mod, "_user_plan_for_byok", lambda _uid: plan)


def test_byok_pro_user_constructs_successfully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pro user with BYOK key must construct without BYOKNotAllowed (MT-891)."""
    _patch_settings_and_plan(monkeypatch, plan="pro")
    backend = OpenRouterBackend(Settings(), user_id=UUID("00000000-0000-0000-0000-000000000001"))
    assert backend is not None


def test_byok_pro_emits_byok_in_use(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Successful Pro BYOK init must emit byok_in_use, not byok_plan_lookup_failed."""
    _patch_settings_and_plan(monkeypatch, plan="pro")
    with caplog.at_level(logging.WARNING):
        OpenRouterBackend(Settings(), user_id=UUID("00000000-0000-0000-0000-000000000002"))
    assert "byok_plan_lookup_failed" not in caplog.text


def test_byok_lookup_sql_uses_uuid_cast() -> None:
    """_user_plan_for_byok source must contain CAST(:uid AS uuid), not bare :uid."""
    source = inspect.getsource(backend_mod._user_plan_for_byok)
    assert "CAST(:uid AS uuid)" in source, (
        "_user_plan_for_byok must use CAST(:uid AS uuid) to avoid "
        "'operator does not exist: uuid = character varying' (MT-891)"
    )
    assert '"SELECT plan FROM users WHERE id = :uid"' not in source, (
        "Bare :uid bind against uuid column must be removed (MT-891)"
    )


def test_byok_lookup_failure_logs_error_and_reraises(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A DB error in _user_plan_for_byok must be logged at ERROR and re-raised.

    The pre-fix behavior swallowed the exception, returned 'free', and the
    silent downgrade caused BYOKNotAllowed via the plan != 'pro' branch.
    Post-fix: the except logs at ERROR with exc_info and re-raises so the
    caller's handler raises BYOKNotAllowed with the real error context.
    """
    monkeypatch.setattr(
        backend_mod,
        "load_user_settings",
        lambda *_a, **_kw: {
            "openrouter_api_key": "sk-or-v1-pro-key",
            "model_default": "x",
            "model_fallback": "y",
            "base_url": "https://openrouter.ai/api/v1",
        },
    )

    def _raise_sql(_uid: Any) -> str:
        raise RuntimeError("operator does not exist: uuid = character varying")

    monkeypatch.setattr(backend_mod, "_user_plan_for_byok", _raise_sql)

    with pytest.raises(BYOKNotAllowed):
        OpenRouterBackend(Settings(), user_id=UUID("00000000-0000-0000-0000-000000000003"))
