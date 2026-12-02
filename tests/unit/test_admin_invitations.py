"""Unit tests for ``core.admin.invitations`` + ultra-admin matcher (MT-19).

Covers:

* :func:`is_ultra_admin_email` — case + whitespace insensitive,
  empty-email tolerance.
* The ``pending_invitations`` partial-unique constraint signature is
  asserted against the migration body (full DB integration is gated
  on testcontainers — covered by the migration smoke test).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.admin import is_ultra_admin_email

# ----------------------------------------------------------------------------
# is_ultra_admin_email — case insensitive + whitespace tolerant
# ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("email", "allowlist", "expected"),
    [
        ("admin@example.com", ["admin@example.com"], True),
        ("ADMIN@EXAMPLE.COM", ["admin@example.com"], True),
        ("Admin@Example.COM", ["admin@example.com"], True),
        ("  admin@example.com  ", ["admin@example.com"], True),
        ("admin@example.com", ["ADMIN@EXAMPLE.COM"], True),
        ("second-admin@example.com", ["owner@example.com"], False),
        ("", ["admin@example.com"], False),
        (None, ["admin@example.com"], False),
        ("admin@example.com", [], False),
        ("admin@example.com", ["", None, "admin@example.com"], True),
    ],
)
def test_ultra_admin_matcher_is_case_insensitive(
    email: str | None,
    allowlist: list[str],
    expected: bool,
) -> None:
    """Case + whitespace + empty handling — single source of truth."""
    assert is_ultra_admin_email(email, allowlist) is expected  # type: ignore[arg-type]


# ----------------------------------------------------------------------------
# Pending-invitations partial-unique constraint (migration shape test)
# ----------------------------------------------------------------------------


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "core"
    / "db"
    / "migrations"
    / "versions"
    / "2026_04_25_0011_admin_console_pending_invites.py"
)


@pytest.fixture(scope="module")
def migration_text() -> str:
    return _MIGRATION_PATH.read_text(encoding="utf-8")


def test_partial_unique_blocks_two_pending_rows(migration_text: str) -> None:
    """The migration declares the partial-unique index that blocks dupes."""
    assert "uq_pending_invitations_email_open" in migration_text
    assert "WHERE status = 'pending'" in migration_text
    # And the table itself exists with the right primary key.
    assert "CREATE TABLE IF NOT EXISTS pending_invitations" in migration_text


def test_migration_revision_chain_is_correct(migration_text: str) -> None:
    """Pre-genesis chain — 0011 follows 0010 (MT-16)."""
    assert 'revision = "2026_04_25_0011"' in migration_text
    assert 'down_revision = "2026_04_25_0010"' in migration_text


def test_migration_seeds_no_admin_users(migration_text: str) -> None:
    """No admin account is seeded: admins come only from the env allow-list."""
    assert "INSERT INTO users" not in migration_text
    assert (
        "@"
        not in migration_text.split("def upgrade()")[1].split(
            "def downgrade()",
        )[0]
    )


def test_migration_no_destructive_ops_in_upgrade(migration_text: str) -> None:
    """No drop_/delete in upgrade — corpus is sacred."""
    upgrade_block = migration_text.split("def upgrade()")[1].split(
        "def downgrade()",
        maxsplit=1,
    )[0]
    forbidden = (
        "op.drop_table",
        "op.drop_column",
        "op.drop_index",
        "DELETE FROM job_listings",
        "DELETE FROM users",
        "TRUNCATE",
    )
    for needle in forbidden:
        assert needle not in upgrade_block, (
            f"Forbidden destructive op in upgrade(): {needle!r}"
        )


def test_migration_adds_is_ultra_admin_and_deleted_at(migration_text: str) -> None:
    """The two new ``users`` columns ship with the migration."""
    assert 'sa.Column(\n            "is_ultra_admin"' in migration_text
    assert 'sa.Column(\n            "deleted_at"' in migration_text


def test_migration_seeds_app_settings_mode_preflight(migration_text: str) -> None:
    """The mode key ships seeded to ``"preflight"`` so a fresh DB is gated."""
    assert "INSERT INTO app_settings" in migration_text
    assert "'mode'" in migration_text
    assert '"preflight"' in migration_text
