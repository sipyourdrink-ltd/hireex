"""MT-583 — GIN-index migration shape + model parity.

Static-source-level guards on
``core/db/migrations/versions/2026_04_27_0009_jsonb_gin_indexes.py``.
The migration runs ``CONCURRENTLY`` against a live DB so we cannot
exercise it inside the unit-test runner without a Postgres fixture;
these assertions pin the shape so a future refactor can't silently
drop an index or skip the operator class.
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
    / "2026_04_27_0009_jsonb_gin_indexes.py"
)


@pytest.fixture(scope="module")
def migration_src() -> str:
    """Read + flatten the migration source for substring matching."""
    raw = MIGRATION_PATH.read_text()
    flat = (
        raw.replace('"\n            "', "")
        .replace('"\n        "', "")
        .replace('" "', "")
    )
    return " ".join(flat.split())


def test_revision_chains_after_581(migration_src: str) -> None:
    """MT-583 chains directly after MT-581."""
    assert 'revision: str = "2026_04_27_0009"' in migration_src
    assert 'down_revision: str | None = "2026_04_27_0008"' in migration_src


def test_uses_autocommit_block(migration_src: str) -> None:
    """``CONCURRENTLY`` requires the autocommit escape hatch."""
    assert "autocommit_block" in migration_src


@pytest.mark.parametrize(
    ("index_name", "table", "column"),
    [
        ("gin_job_listings_tags", "job_listings", "tags"),
        ("gin_job_listings_keywords", "job_listings", "keywords_extracted"),
        ("gin_job_listings_industries", "job_listings", "industries"),
        ("gin_companies_seed_addresses", "companies_seed", "addresses"),
        ("gin_webhook_inbox_payload", "webhook_inbox", "payload"),
    ],
)
def test_upgrade_creates_each_gin_index(
    migration_src: str,
    index_name: str,
    table: str,
    column: str,
) -> None:
    """Each of the five indexes is created on the right (table, col)."""
    needle = (
        f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {index_name} "
        f"ON {table} USING gin ({column} jsonb_path_ops)"
    )
    assert needle in migration_src, f"MT-583: missing GIN definition for {index_name}"


@pytest.mark.parametrize(
    "index_name",
    [
        "gin_job_listings_tags",
        "gin_job_listings_keywords",
        "gin_job_listings_industries",
        "gin_companies_seed_addresses",
        "gin_webhook_inbox_payload",
    ],
)
def test_downgrade_drops_each_gin_index(
    migration_src: str,
    index_name: str,
) -> None:
    """Symmetric downgrade dropping each index."""
    assert f"DROP INDEX CONCURRENTLY IF EXISTS {index_name}" in migration_src


def test_uses_jsonb_path_ops_not_jsonb_ops(migration_src: str) -> None:
    """``jsonb_path_ops`` is the right default per the ticket.

    ``jsonb_ops`` (the default) supports ``?`` / ``?|`` / ``?&`` but is
    twice the size; ``jsonb_path_ops`` covers the only operator we
    use today (``@>``) and is the recommended default. A future query
    that needs key-existence can flip per-column.
    """
    assert "jsonb_path_ops" in migration_src
    # Must NOT use the heavier default.
    assert "jsonb_ops)" not in migration_src.replace("jsonb_path_ops", "")


def test_models_declare_matching_gin_indexes() -> None:
    """``core/db/models.py`` ``__table_args__`` mirrors the migration.

    Per the ticket: ``models.py`` is the source of truth; future
    autogenerate diffs should report zero drift after this migration.
    """
    src = (
        Path(__file__).resolve().parents[2] / "core" / "db" / "models.py"
    ).read_text()
    for index_name in (
        "gin_job_listings_tags",
        "gin_job_listings_keywords",
        "gin_job_listings_industries",
        "gin_companies_seed_addresses",
        "gin_webhook_inbox_payload",
    ):
        assert f'"{index_name}"' in src, (
            f"MT-583: models.py is missing the {index_name} declaration"
        )
    # And the operator class threading.
    assert 'postgresql_using="gin"' in src
    assert "jsonb_path_ops" in src


def test_raw_payload_and_match_evidence_deferred() -> None:
    """Per the ticket §Out of scope: deferred columns must NOT be indexed.

    A future ticket can opt them in once a concrete consumer needs the
    index — until then the GIN-build cost is wasted. We strip the
    docstring before searching so the deferral note inside the
    migration body does not false-positive the assertion.
    """
    raw = MIGRATION_PATH.read_text()
    # The first triple-quoted block is the module docstring; strip it
    # so the assertion only inspects the executable body.
    after_first = raw.split('"""', 2)[-1]
    assert "raw_payload" not in after_first
    assert "match_evidence" not in after_first
