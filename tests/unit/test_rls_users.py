"""MT-910 unit-level guard: ``users`` table picks up self-row RLS policies.

Asserts the new migration ``2026_05_01_0007`` carries:
* the canonical fail-closed predicate keyed off ``id`` (PK of users);
* admin-only policies for ``agent_job_postings`` (MT-919);
* explicit GRANTs for the runtime role (MT-956 pattern);
* ``ALTER ROLE app_user_login BYPASSRLS`` (MT-915).

Behavioural cross-tenant tests live in ``tests/integration/test_pgvector_rls.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "core/db/migrations/versions/2026_05_01_0007_rls_users_and_pgvector.py"
)


@pytest.fixture(scope="module")
def migration_text() -> str:
    """Return the migration source for grep-style assertions."""
    assert _MIGRATION_PATH.exists(), f"missing migration: {_MIGRATION_PATH}"
    return _MIGRATION_PATH.read_text(encoding="utf-8")


def test_users_rls_policy_keys_off_id_not_user_id(migration_text: str) -> None:
    """``users`` PK is ``id``; copy-pasting the user_id template breaks it."""
    assert "users_self_select" in migration_text
    assert "users_self_modify" in migration_text
    assert "id::text =" in migration_text
    assert "user_id::text =" not in migration_text, (
        "users.id is the PK; copy-pasting the user_id template breaks "
        "the migration apply. Re-base on the id::text predicate."
    )


def test_users_rls_uses_failclosed_predicate(migration_text: str) -> None:
    """Mirrors MT-147 — admin via COALESCE, user via NOT NULL + non-empty."""
    flat = " ".join(migration_text.split())
    assert (
        "COALESCE(current_setting('app.current_user_is_admin', true), "
        "'false') = 'true'" in flat
    )
    assert "current_setting('app.current_user_id', true) IS NOT NULL" in flat
    assert "current_setting('app.current_user_id', true) <> ''" in flat


def test_agent_job_postings_admin_only_rls(migration_text: str) -> None:
    """MT-919: ``agent_job_postings`` is admin-only, not per-user."""
    assert "agent_job_postings_admin_select" in migration_text
    assert "agent_job_postings_admin_modify" in migration_text


def test_migration_codifies_app_user_login_bypassrls(migration_text: str) -> None:
    """MT-915: prod hotfix is now in the Alembic chain."""
    assert "ALTER ROLE app_user_login BYPASSRLS" in migration_text


def test_migration_grants_runtime_role(migration_text: str) -> None:
    """MT-956 GRANT pattern on both new RLS-fenced tables."""
    # Collapse adjacent-string concatenation joiners so the assertion
    # matches the runtime SQL the migration executes, not source layout.
    runtime_sql = migration_text.replace('"\n        "', "").replace('" "', "")
    assert (
        "GRANT SELECT, INSERT, UPDATE, DELETE ON users TO app_user_login"
        in runtime_sql
    )
    assert (
        "GRANT SELECT, INSERT, UPDATE, DELETE ON agent_job_postings "
        "TO app_user_login" in runtime_sql
    )


def test_migration_revision_chain_consistent(migration_text: str) -> None:
    """Rev id + down rev correct for the most recent merged head."""
    assert 'revision: str = "2026_05_01_0007"' in migration_text
    # 2026_05_01_0004/0005 were removed with their features; the chain
    # now continues from their parent.
    assert 'down_revision: str | None = "2026_05_01_0003"' in migration_text


def test_legacy_rls_policy_lists_unchanged() -> None:
    """0013's ``_USER_SCOPED_TABLES`` MUST still NOT include ``users``.

    Re-adding ``users`` there would crash the migration — its tuple
    template keys off ``user_id::text``, but ``users`` PK is ``id``.
    The dedicated 0007 migration is the source of truth.
    """
    base = (
        Path(__file__).resolve().parents[2]
        / "core/db/migrations/versions/2026_04_25_0013_rls_policies.py"
    )
    src = base.read_text(encoding="utf-8")
    assert '"users"' not in src.split("_USER_SCOPED_TABLES")[1].split(")")[0]
