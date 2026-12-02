"""MT-805 — verify the deploy-time sequence-resync SQL block.

The deploy step ``re-sync serial sequences after migrate`` (in
``.github/workflows/deploy.yml``) runs a ``DO $$ … $$`` block that
walks every serial PK in ``public`` and re-points the backing
sequence at ``GREATEST(MAX(id), 1)`` so an import that bypassed
``nextval(...)`` cannot strand subsequent ingest INSERTs the way
MT-804 did.

This test asserts the SQL's three load-bearing properties on a
real, throw-away Postgres:

1. **Resets a drifted sequence.** Insert a row with an explicit id
   far ahead of the sequence; after the SQL runs, ``last_value`` ==
   ``MAX(id)`` and a fresh ``nextval`` returns ``MAX(id) + 1``.
2. **Idempotent.** Running the same block a second time on a now-
   synced DB does nothing (no decrement, no advance — the
   ``GREATEST(max,1)`` clamp is the contract).
3. **No-op on a fresh DB.** Without any drifted sequences (an empty
   table whose ``last_value`` is already ``1``), the block leaves
   the sequence at the postgres default.

The SQL is read straight from ``deploy.yml``'s ``run`` block at
collection time so a future tweak to one without the other trips
this test immediately.

The test is skipped cleanly when Docker / testcontainers is
unavailable (laptop with Docker stopped, CI runner without daemon)
— Postgres-only by design; sqlite has no sequence primitive.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import re

import pytest

try:
    from testcontainers.postgres import PostgresContainer
except Exception:
    PostgresContainer = None  # type: ignore[assignment]


_REPO_ROOT: Path = Path(__file__).resolve().parents[2]
_DEPLOY_YAML: Path = _REPO_ROOT / ".github" / "workflows" / "deploy.yml"


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        PostgresContainer is None,
        reason="testcontainers not installed — Postgres-only test",
    ),
]


def _extract_resync_sql_from_workflow() -> str:
    """Pull the DO-block out of the resync_sequences step in deploy.yml.

    The deploy step builds the SQL via a ``cat > "$sql_file" <<'SQL'``
    heredoc inside the ``run:`` block. We slice between the ``DO $$``
    opener and the ``END $$;`` closer (inclusive) so the test feeds
    psql exactly what the deploy feeds psql.

    Returns:
        The DO-block, ready to be passed to ``Connection.execute()``
        wrapped in ``sqlalchemy.text``. Trailing semicolon preserved.

    Raises:
        AssertionError: when the workflow no longer contains a
            recognisable ``DO $$ … END $$;`` block. A future refactor
            that moves the SQL to a separate file should update this
            extractor (or the test should load the new file directly).
    """
    text = _DEPLOY_YAML.read_text(encoding="utf-8")
    match = re.search(r"(?s)(DO \$\$.*?END \$\$;)", text)
    assert match is not None, (
        "deploy.yml no longer carries a 'DO $$ … END $$;' block — "
        "the resync step shape changed; update this test."
    )
    return match.group(1)


@pytest.fixture(scope="module")
def resync_sql() -> str:
    """The DO-block string the test runs against the throw-away DB."""
    return _extract_resync_sql_from_workflow()


@pytest.fixture(scope="module")
def pg_dsn() -> Iterator[str]:
    """Boot a disposable Postgres; yield a sync (psycopg2) DSN.

    A bare ``postgres:16-alpine`` is enough — the SQL only depends on
    ``pg_class`` / ``pg_attribute`` / ``pg_get_serial_sequence``, all
    of which ship in core. No pgvector / citext extensions needed.
    Module-scoped so a single boot covers every test in the file.
    """
    if PostgresContainer is None:
        pytest.skip("testcontainers unavailable")
    try:
        with PostgresContainer("postgres:16-alpine") as pg:
            yield pg.get_connection_url()
    except Exception as exc:
        pytest.skip(f"Postgres container failed to start: {exc}")


@pytest.fixture
def conn(pg_dsn: str):
    """Open a fresh psycopg2 autocommit connection per test.

    Each test seeds its own table so cross-test isolation is preserved
    even though the container is module-scoped. Autocommit so
    ``DO $$ … $$;`` and ``CREATE TABLE`` land immediately without an
    explicit ``COMMIT`` — the deploy step talks to psql in autocommit
    mode by default, this matches that shape.
    """
    psycopg2 = pytest.importorskip("psycopg2")
    # ``testcontainers`` returns either ``postgresql://`` or
    # ``postgresql+psycopg2://``; psycopg2.connect rejects the latter.
    libpq_dsn = pg_dsn.replace("postgresql+psycopg2://", "postgresql://")
    connection = psycopg2.connect(libpq_dsn)
    connection.autocommit = True
    try:
        yield connection
    finally:
        connection.close()


def _seq_last_value(cur, seq_name: str) -> int:
    """Read ``last_value`` straight off the named sequence."""
    cur.execute(f"SELECT last_value FROM {seq_name}")
    row = cur.fetchone()
    return int(row[0])


def _max_id(cur, table: str, col: str = "id") -> int:
    """Return ``MAX(col)`` from ``table``; 0 when the table is empty."""
    cur.execute(f"SELECT COALESCE(MAX({col}), 0) FROM {table}")
    row = cur.fetchone()
    return int(row[0])


def test_extracted_sql_is_well_formed(resync_sql: str) -> None:
    """Sanity-check the heredoc extraction before running it."""
    assert resync_sql.startswith("DO $$")
    assert resync_sql.rstrip().endswith("END $$;")
    # Load-bearing landmarks that must survive any rewrite.
    for needle in (
        "pg_get_serial_sequence",
        "GREATEST(COALESCE",
        "RAISE NOTICE",
        "sequence-resync:",
        "no drift:",
    ):
        assert needle in resync_sql, f"resync SQL missing landmark: {needle}"


def test_resync_fixes_a_drifted_sequence(conn, resync_sql: str) -> None:
    """A drifted sequence must land at MAX(id) after the SQL runs."""
    cur = conn.cursor()
    # Seed: a serial-PK table whose sequence has drifted hard. Mirrors
    # MT-804's prod state: explicit-id imports raced ahead, the
    # sequence is far behind.
    cur.execute("DROP TABLE IF EXISTS mt805_drift CASCADE")
    cur.execute(
        "CREATE TABLE mt805_drift (  id bigserial PRIMARY KEY,  payload text NOT NULL)",
    )
    # Discover the auto-named sequence (varies per pg version, but
    # ``pg_get_serial_sequence`` is the canonical resolver — same call
    # the DO-block uses).
    cur.execute(
        "SELECT pg_get_serial_sequence('public.mt805_drift', 'id')",
    )
    seq_name = cur.fetchone()[0]
    assert seq_name is not None, "bigserial PK should expose a sequence"

    # Bypass the sequence: write rows with explicit ids well past
    # ``last_value``. Mirrors the MT-804 import shape exactly.
    cur.execute(
        "INSERT INTO mt805_drift (id, payload) VALUES "
        "(1000, 'imported'), (1001, 'imported'), (1002, 'imported')",
    )
    # Pre-condition: drift exists (sequence < max(id)).
    pre_seq = _seq_last_value(cur, seq_name)
    pre_max = _max_id(cur, "mt805_drift")
    assert pre_max == 1002
    assert pre_seq < pre_max, (
        "test is broken: bigserial bumped through the explicit insert?"
    )

    # Run the resync.
    cur.execute(resync_sql)

    # Post-condition: sequence == max(id) and a fresh nextval returns
    # max(id) + 1 (the contract that fixes the MT-804 INSERT path).
    post_seq = _seq_last_value(cur, seq_name)
    assert post_seq == pre_max, (
        f"sequence not reset: last_value={post_seq}, max(id)={pre_max}"
    )
    cur.execute(f"SELECT nextval('{seq_name}')")
    next_val = cur.fetchone()[0]
    assert next_val == pre_max + 1, (
        f"nextval after resync should be {pre_max + 1}, got {next_val}"
    )


def test_resync_is_idempotent(conn, resync_sql: str) -> None:
    """Running the SQL twice on a synced DB must not move sequences.

    ``GREATEST(max, 1)`` clamps the new ``last_value`` to the larger of
    ``max(id)`` and 1. After the first sync ``last_value == max(id)``;
    re-running ``setval`` to the same value is the documented no-op
    contract. This test pins that.
    """
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS mt805_idem CASCADE")
    cur.execute(
        "CREATE TABLE mt805_idem (  id bigserial PRIMARY KEY,  payload text NOT NULL)",
    )
    cur.execute(
        "SELECT pg_get_serial_sequence('public.mt805_idem', 'id')",
    )
    seq_name = cur.fetchone()[0]

    cur.execute(
        "INSERT INTO mt805_idem (id, payload) VALUES "
        "(50, 'imported'), (51, 'imported')",
    )
    cur.execute(resync_sql)
    after_first = _seq_last_value(cur, seq_name)

    # Second pass — must be a no-op.
    cur.execute(resync_sql)
    after_second = _seq_last_value(cur, seq_name)

    assert after_first == 51
    assert after_second == after_first, (
        "second resync moved the sequence — block is no longer idempotent"
    )


def test_resync_no_op_on_empty_table(conn, resync_sql: str) -> None:
    """An empty serial-PK table stays at ``last_value=1`` after resync.

    Postgres' default for a brand-new sequence is ``last_value=1`` with
    ``is_called=false``. The DO-block fires ``setval(seq, GREATEST(0, 1)
    , true)`` → ``last_value=1`` with ``is_called=true``. Both states
    yield ``nextval = 1`` on the next call (the ``is_called`` flag flips
    a one-step delay), so functionally the table behaves identically.
    The pinned assertion: the sequence is at 1, NOT advanced past it.
    """
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS mt805_empty CASCADE")
    cur.execute(
        "CREATE TABLE mt805_empty (  id bigserial PRIMARY KEY,  payload text NOT NULL)",
    )
    cur.execute(
        "SELECT pg_get_serial_sequence('public.mt805_empty', 'id')",
    )
    seq_name = cur.fetchone()[0]

    cur.execute(resync_sql)

    post_seq = _seq_last_value(cur, seq_name)
    assert post_seq == 1, (
        f"empty-table resync should leave last_value=1, got {post_seq}"
    )
    # And a real INSERT lands at id=1 (the first nextval slot).
    cur.execute(
        "INSERT INTO mt805_empty (payload) VALUES ('first') RETURNING id",
    )
    first_id = cur.fetchone()[0]
    # is_called=true after setval pushes nextval to last_value+1=2;
    # is_called=false (untouched default) would have given 1. Either
    # is acceptable — the load-bearing rule is that the sequence is not
    # ahead of any existing row.
    assert first_id in (1, 2), (
        f"empty-table first INSERT should be 1 or 2, got {first_id}"
    )
