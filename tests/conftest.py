"""Shared pytest fixtures for the HireEx test suite.

MT-02 made every non-public route on ``api.main.app`` gated by
``get_current_user``. Tests that exercise route logic (not the auth
path itself) install a default override that returns a synthetic admin
``User`` so the gate is transparent. Tests that build their own
``FastAPI`` instances (``tests/integration/test_auth_*.py``) are
unaffected — the override is applied to ``api.main.app`` only.
"""

from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
from uuid import uuid4

import pytest

from api.deps.auth import get_current_user
from api.main import app
from core.db.models import User
from tests._service_guard import find_host_services, refusal_message


def pytest_configure(config: pytest.Config) -> None:
    """Stop before collection if the run would use the host's Redis/Postgres.

    Importing the app opens no connection; test modules probe the
    database at collection time, so this check runs first. See
    ``tests/_service_guard.py`` and "Test services" in ``tests/README.md``.
    """
    from dotenv import dotenv_values

    # ``Settings`` (the database URLs) also reads ``.env`` from the
    # working directory, below the process environment. ``REDIS_URL`` and
    # the test-only DSNs are read from the process environment only.
    dotenv_file = Path.cwd() / ".env"
    env: dict[str, str] = {}
    if dotenv_file.is_file():
        env.update(
            {
                k: v
                for k, v in dotenv_values(dotenv_file).items()
                if v is not None and k.startswith("HIREEX_DATABASE__")
            },
        )
    env.update(os.environ)
    hits = find_host_services(env)
    if hits:
        raise pytest.UsageError(refusal_message(hits))


def _stub_user() -> User:
    """Return a synthetic admin used as the default identity in tests."""
    return User(
        id=uuid4(),
        email="integration-test@example.com",
        is_admin=True,
    )


@pytest.fixture(autouse=True)
def _override_get_current_user() -> Iterator[None]:
    """Bypass MT-02's auth gate on the shared ``api.main.app`` for tests.

    Tests that explicitly want to exercise auth (e.g. ``test_auth_dep``,
    ``test_auth_routes``) build their own ``FastAPI`` instances, so this
    override on the shared app does not leak into them.
    """
    app.dependency_overrides[get_current_user] = _stub_user
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture(autouse=True)
def _agent_audit_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide the agent audit HMAC key; production has no default.

    ``core.agents.audit.hmac_secret_from_env`` raises when
    ``AGENT_AUDIT_HMAC_SECRET`` is unset. Tests that assert that failure
    ``monkeypatch.delenv`` it themselves.
    """
    if not os.environ.get("AGENT_AUDIT_HMAC_SECRET"):
        monkeypatch.setenv("AGENT_AUDIT_HMAC_SECRET", "test-only-agent-audit-secret")


@pytest.fixture(autouse=True)
def _operator_key_closed() -> Iterator[None]:
    """Every test starts and ends with operator keys refused (API default)."""
    from core.llm import operator_key

    operator_key.reset()
    yield
    operator_key.reset()


_ROBOTS_USERS = (
    "core.sources.ats_direct.adapter",
    "core.sources.remote_rss.adapter",
    "core.agents.adapters._http",
)


@pytest.fixture(autouse=True)
def _robots_allow_all(request: pytest.FixtureRequest) -> Iterator[None]:
    """Adapter tests mock board URLs only; robots.txt is allowed for them.

    The robots.txt behaviour itself is tested in ``test_source_robots.py``
    with the ``real_robots`` fixture, which keeps the real check.
    """
    import importlib

    if "real_robots" in request.fixturenames:
        yield
        return

    async def _allowed(*_args: object, **_kwargs: object) -> None:
        return None

    patcher = pytest.MonkeyPatch()
    for name in _ROBOTS_USERS:
        patcher.setattr(importlib.import_module(name), "ensure_allowed", _allowed)
    try:
        yield
    finally:
        patcher.undo()


@pytest.fixture
def real_robots() -> Iterator[None]:
    """Keep the real robots.txt check in adapters, with an empty cache."""
    from core.sources import robots

    robots.clear_cache()
    yield
    robots.clear_cache()


@pytest.fixture
def operator_cli() -> Iterator[None]:
    """Run as an opted-in CLI/eval command that may use the operator key.

    For tests of the user-less backend mechanics (fallback chain, call
    metadata); user-facing paths never get this opt-in.
    """
    from core.llm import operator_key

    operator_key.allow_for_cli()
    yield
    operator_key.reset()


@pytest.fixture
def reopened_sources() -> Iterator[None]:
    """Make the unavailable adapters runnable against fake transports.

    Their robots rules refuse live reading, so the registry ships them without
    a factory. The adapter code is still exercised here.
    """

    from dataclasses import replace

    from domain.sources.registry import _lazy, get_adapter, register_adapter

    factories = {
        "ashby": _lazy("domain.sources.ats", "AshbyAdapter"),
        "smartrecruiters": _lazy("domain.sources.smartrecruiters", "SmartRecruitersAdapter"),
        "airtable": _lazy("domain.sources.airtable", "AirtableAdapter"),
    }
    shipped = {name: get_adapter(name) for name in factories}
    for name, entry in shipped.items():
        assert entry is not None
        register_adapter(
            replace(entry, factory=factories[name], unavailable_reason=None), replace=True
        )
    try:
        yield
    finally:
        for entry in shipped.values():
            assert entry is not None
            register_adapter(entry, replace=True)
