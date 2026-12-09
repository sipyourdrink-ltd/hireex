"""DSN safety guard for DB-backed unit / integration tests.

Context — the 2026-04-23 incident. A unit-test fixture in
``tests/unit/test_agent_signal_resolution.py`` ran
``TRUNCATE TABLE agent_signals, agent_companies, ...`` against whatever
DSN ``HIREEX_DATABASE__URL`` pointed at. In the dev container that env
var points at the *live* Postgres, so the fixture wiped 278 tracked
companies + 398 signals that the agent pipeline had just produced.
The same defect exists across eight other DB-backed test modules.

This helper centralises the rule: destructive DB tests MUST resolve
their DSN from ``HIREEX_TEST_DB_DSN`` (which points at a throw-away DB)
— falling back to the production-shaped ``HIREEX_DATABASE__URL`` or a
hardcoded ``postgres@db:5432/postgres`` is a loaded foot-gun that
has already cost us real data twice. The fall-back is allowed only
when the operator explicitly opts in via
``HIREEX_ALLOW_DESTRUCTIVE_TESTS=1`` (used by CI against its disposable
DB).

Usage inside a test module:

    import pytest
    from tests._db_guard import resolve_test_dsn

    def _async_dsn() -> str:
        dsn = resolve_test_dsn()
        if dsn is None:
            pytest.skip(
                "set HIREEX_TEST_DB_DSN to an isolated test DB"
            )
        return dsn
"""

from __future__ import annotations

import os

_ALLOW_ENV = "HIREEX_ALLOW_DESTRUCTIVE_TESTS"
_TEST_DSN_ENV = "HIREEX_TEST_DB_DSN"


def resolve_test_dsn() -> str | None:
    """Return an asyncpg DSN safe for destructive DB tests, or ``None``.

    Resolution order:
      1. ``HIREEX_TEST_DB_DSN`` (explicit, preferred — CI sets this to a
         disposable ``hireex_test_<uuid>`` DB).
      2. If ``HIREEX_ALLOW_DESTRUCTIVE_TESTS=1``, allow
         ``HIREEX_DATABASE__URL`` / the legacy hardcoded default. This is
         the escape hatch for CI jobs that already own an isolated
         cluster.
      3. Otherwise — return ``None``. The caller is expected to
         ``pytest.skip`` so a default ``pytest`` invocation in the dev
         container cannot accidentally blow the live DB away.
    """
    explicit = os.environ.get(_TEST_DSN_ENV)
    if explicit:
        if explicit.startswith("postgresql://"):
            return explicit.replace(
                "postgresql://",
                "postgresql+asyncpg://",
                1,
            )
        return explicit

    if os.environ.get(_ALLOW_ENV) == "1":
        live = os.environ.get("HIREEX_DATABASE__URL")
        if live:
            return live
        return "postgresql+asyncpg://postgres:postgres@db:5432/postgres"

    return None
