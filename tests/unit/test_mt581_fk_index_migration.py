"""MT-581 — assert the FK-index backfill migration shape.

Static-source-level guards on
``core/db/migrations/versions/2026_04_27_0008_fk_index_backfill.py``.
These tests do NOT need a live Postgres — they just pin the migration's
contract:

* Three ``CREATE INDEX CONCURRENTLY`` statements covering exactly the
  three FK columns called out in the ticket
  (``model_calls.job_id``, ``score_reuse_audit.job_id``,
  ``job_listings.score_reused_from``).
* Wrapped in ``autocommit_block`` (so ``CONCURRENTLY`` doesn't crash
  inside the env.py txn).
* ``IF NOT EXISTS`` so a partial-failure rerun is safe.
* Symmetric downgrade with ``DROP INDEX CONCURRENTLY``.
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
    / "2026_04_27_0008_fk_index_backfill.py"
)


@pytest.fixture(scope="module")
def migration_src() -> str:
    """Read the migration source once per module.

    Python adjacent-string concat lets the migration body break long
    DDL across multiple lines (e.g. ``"CREATE..." " idx_..."``). We
    collapse the literal string fragments here so the assertions can
    use one canonical form regardless of how the source is wrapped:
    every quoted literal is concatenated with a single space (not a
    newline), and runs of whitespace collapse to one space.
    """
    raw = MIGRATION_PATH.read_text()
    # Strip Python source punctuation that breaks across literals so
    # the resulting ``flat`` string matches the runtime DDL byte-by-byte
    # regardless of whether the source uses ``"..." "..."`` chunking.
    flat = (
        raw.replace('"\n            "', "")
        .replace('"\n        "', "")
        .replace('" "', "")
    )
    return " ".join(flat.split())


def test_migration_revision_chain(migration_src: str) -> None:
    """Revision MUST chain after 2026_04_27_0007."""
    assert 'revision: str = "2026_04_27_0008"' in migration_src
    assert 'down_revision: str | None = "2026_04_27_0007"' in migration_src


def test_migration_uses_autocommit_block(migration_src: str) -> None:
    """``CREATE INDEX CONCURRENTLY`` must run in an autocommit block.

    ``op.get_context().autocommit_block()`` is Alembic's sanctioned way
    to opt out of the env.py-imposed transaction so Postgres accepts the
    ``CONCURRENTLY`` keyword. Without it the migration crashes with
    ``cannot run inside a transaction block``.
    """
    assert "autocommit_block" in migration_src, (
        "MT-581: CREATE INDEX CONCURRENTLY requires an autocommit block."
    )


@pytest.mark.parametrize(
    ("index_name", "table"),
    [
        ("idx_model_calls_job_id", "model_calls"),
        ("idx_score_reuse_audit_job_id", "score_reuse_audit"),
        ("idx_job_listings_score_reused_from", "job_listings"),
    ],
)
def test_upgrade_creates_index(
    migration_src: str,
    index_name: str,
    table: str,
) -> None:
    """Each of the three required indexes is created by the upgrade.

    The ``IF NOT EXISTS`` clause is asserted alongside so a rerun (after
    partial failure) does not bubble a duplicate-index error.
    """
    assert (
        f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {index_name}" in migration_src
        or f'CREATE INDEX CONCURRENTLY IF NOT EXISTS" " {index_name}'
        in migration_src.replace("\n", " ")
    ), f"MT-581 missing CREATE INDEX for {index_name}"
    # The created index targets the right table.
    assert table in migration_src


@pytest.mark.parametrize(
    "index_name",
    [
        "idx_model_calls_job_id",
        "idx_score_reuse_audit_job_id",
        "idx_job_listings_score_reused_from",
    ],
)
def test_downgrade_drops_index(migration_src: str, index_name: str) -> None:
    """Symmetric downgrade dropping each of the indexes."""
    needle = f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}"
    assert needle in migration_src or needle in migration_src.replace("\n", " "), (
        f"MT-581 missing DROP INDEX for {index_name}"
    )


def test_partial_indexes_for_set_null_columns(migration_src: str) -> None:
    """``ON DELETE SET NULL`` columns get partial ``WHERE col IS NOT NULL``.

    Both ``model_calls.job_id`` and ``job_listings.score_reused_from``
    use ``SET NULL`` semantics; the ticket calls for partial indexes to
    keep them small. ``score_reuse_audit.job_id`` is ``CASCADE`` so a
    full index is the right shape there.
    """
    flat = migration_src.replace("\n", " ")
    assert "model_calls (job_id) WHERE job_id IS NOT NULL" in flat
    assert (
        "job_listings (score_reused_from) WHERE score_reused_from IS NOT NULL" in flat
    )
    # CASCADE column doesn't get a WHERE clause.
    assert "idx_score_reuse_audit_job_id ON score_reuse_audit (job_id)" in flat, (
        "CASCADE column must use a full (non-partial) index"
    )


def test_models_declare_fk_indexes_to_match_migration() -> None:
    """``core/db/models.py`` declares the indexes that still apply.

    ``idx_model_calls_job_id`` went away with the ``model_calls`` table
    (migration ``2026_05_02_0002``).

    Per the ticket's autogenerate contract: ``models.py`` is the source
    of truth; future autogenerate diffs should report zero drift after
    this migration lands.
    """
    models_src = (
        Path(__file__).resolve().parents[2] / "core" / "db" / "models.py"
    ).read_text()
    assert '"idx_score_reuse_audit_job_id"' in models_src
    assert '"idx_job_listings_score_reused_from"' in models_src
