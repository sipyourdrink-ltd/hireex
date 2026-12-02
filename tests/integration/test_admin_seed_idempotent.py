"""Static checks on the MT-02 users/sessions migration.

This suite asserts the migration's *shape* rather than its runtime
effect (no live database):

* No admin account is seeded: admins come only from the
  ``HIREEX_ADMIN__ULTRA_ADMINS`` allow-list and normal sign-up.
* No UUID is generated inline — the column default
  ``gen_random_uuid()`` is responsible.
* ``downgrade`` does not drop ``citext``.

A live-DB integration test will land alongside MT-12 once the e2e
fixture provisions a disposable DB with ``citext`` + ``pgcrypto``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "core"
    / "db"
    / "migrations"
    / "versions"
    / "2026_04_25_0002_users_and_sessions.py"
)


@pytest.fixture(scope="module")
def migration_text() -> str:
    return MIGRATION_PATH.read_text(encoding="utf-8")


def test_migration_file_exists() -> None:
    assert MIGRATION_PATH.exists(), MIGRATION_PATH


def test_revision_chain_is_correct(migration_text: str) -> None:
    assert 'revision = "2026_04_25_0002"' in migration_text
    assert 'down_revision = "2026_04_25_0001"' in migration_text


def test_no_admin_users_seeded(migration_text: str) -> None:
    """The migration inserts no user rows and names no email address."""
    upgrade_block = migration_text.split("def upgrade()")[1]
    upgrade_block = upgrade_block.split("def downgrade()")[0]
    assert "INSERT INTO users" not in upgrade_block
    assert "@" not in upgrade_block


def test_seed_does_not_generate_uuid_inline(migration_text: str) -> None:
    """Seed bodies must let the column default fill ``id``."""
    # The amendment forbids ``gen_random_uuid()`` *inside* the INSERT
    # body — it lives on the column default only.
    insert_block = migration_text.split("def upgrade()")[1]
    insert_block = insert_block.split("def downgrade()")[0]
    insert_lines = [
        line for line in insert_block.splitlines() if "INSERT INTO users" in line
    ]
    for line in insert_lines:
        assert "gen_random_uuid" not in line, (
            "Seed must not inline gen_random_uuid(); column default owns it"
        )


def test_downgrade_preserves_citext(migration_text: str) -> None:
    """Downgrade may drop tables but must not remove the citext extension."""
    downgrade_block = migration_text.split("def downgrade()")[1]
    assert "DROP EXTENSION" not in downgrade_block.upper()
    # Sanity: it should drop the two new tables.
    assert 'drop_table("user_sessions")' in downgrade_block
    assert 'drop_table("users")' in downgrade_block


def test_no_destructive_ops_on_existing_tables(migration_text: str) -> None:
    """Job-corpus data is sacred — upgrade body must not touch it."""
    upgrade_block = migration_text.split("def upgrade()")[1].split(
        "def downgrade()", maxsplit=1
    )[0]
    forbidden = (
        "DELETE FROM job_listings",
        "DELETE FROM agent_",
        "TRUNCATE",
        "drop_table(",
        "drop_index(",
    )
    for needle in forbidden:
        assert needle not in upgrade_block, (
            f"Forbidden destructive op in upgrade(): {needle}"
        )
