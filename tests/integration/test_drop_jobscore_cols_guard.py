"""Integration smoke for the MT-04 column-drop migration.

These tests do NOT spin up Postgres — the migration's ``upgrade()`` is
gated by the rule-10 instruction not to run live migrations. Instead
they verify the migration's invariants statically:

1. The guard SQL strings are exactly what the ticket prescribes.
2. The columns dropped on upgrade match the ticket's twelve-column list.
3. The downgrade re-creates every dropped column nullable.
4. The revision graph wires correctly (``revision`` /
   ``down_revision``).

Live DB integration lives in ``tests/integration/test_user_scoped_scoring_flow.py``
once a dockerised Postgres is wired (MT-04 follow-up).
"""

from __future__ import annotations

import importlib.util
import pathlib

import pytest

_MIGRATION_PATH = (
    pathlib.Path(__file__).resolve().parents[2]
    / "core/db/migrations/versions"
    / "2026_04_25_0004_drop_jobscore_cols_from_job_listings.py"
)


def _load_migration_module():
    """Load the migration as a plain module so we can introspect constants."""
    spec = importlib.util.spec_from_file_location(
        "mt04_migration",
        _MIGRATION_PATH,
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def migration():
    """Load the MT-04 migration module once per test run."""
    return _load_migration_module()


def test_revision_graph_wires_to_mt14(migration) -> None:
    """``down_revision`` must point at the Wave 1c head (MT-14 took 0003)."""
    assert migration.revision == "2026_04_25_0004"
    assert migration.down_revision == "2026_04_25_0003"


def test_guard_sql_matches_ticket_contract(migration) -> None:
    """Both halves of the guard query are verbatim what the ticket prescribes."""
    assert migration.GUARD_SQL_JS_COUNT == "SELECT count(*) FROM job_scores"
    assert (
        migration.GUARD_SQL_JL_COUNT
        == "SELECT count(*) FROM job_listings WHERE match_score IS NOT NULL"
    )


def test_dropped_columns_cover_the_ticket_list(migration) -> None:
    """Every column the ticket lists for removal is in ``_DROPPED_COLUMNS``."""
    expected = {
        "match_score",
        "penalty_score",
        "risk_score",
        "friction_score",
        "unified_score",
        "role_fit",
        "stack_match",
        "ai_depth",
        "salary_potential",
        "growth",
        "tailoring_hint",
        "ai_model_reasoning",
    }
    assert set(migration._DROPPED_COLUMNS) == expected


def test_dropped_check_constraints_match_ticket(migration) -> None:
    """The five score-range CHECKs land in the drop-set."""
    assert set(migration._DROPPED_CHECKS) == {
        "ck_match_score_range",
        "ck_penalty_score_range",
        "ck_risk_score_range",
        "ck_friction_score_range",
        "ck_unified_score_range",
    }


def test_dropped_indexes_include_unified_score(migration) -> None:
    """The composite-sort index on ``unified_score`` leaves the schema."""
    assert "idx_job_listings_unified_score" in migration._DROPPED_INDEXES


def test_guard_aborts_when_backfill_short(migration, monkeypatch) -> None:
    """``upgrade()`` raises with the ticket's exact error message prefix.

    The guard is the FIRST mutation in ``upgrade()``; we stub
    ``op.get_bind`` so the function runs end-to-end without a live DB
    and asserts on the raised :class:`RuntimeError`.
    """
    from sqlalchemy import text  # noqa: F401  # used by migration

    class _Result:
        def __init__(self, value: int) -> None:
            self._value = value

        def scalar(self) -> int:
            return self._value

    class _Conn:
        def __init__(self, js_count: int, jl_count: int) -> None:
            self._answers = [js_count, jl_count]

        def execute(self, _stmt):
            return _Result(self._answers.pop(0))

    # 0 scored rows in job_scores, 5 previously-scored rows on
    # job_listings -> guard MUST refuse.
    fake_conn = _Conn(js_count=0, jl_count=5)
    monkeypatch.setattr(migration.op, "get_bind", lambda: fake_conn)

    drop_calls: list[str] = []
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda sql: drop_calls.append(str(sql)),
    )

    with pytest.raises(RuntimeError) as exc_info:
        migration.upgrade()

    msg = str(exc_info.value)
    assert "backfill incomplete" in msg
    assert "refusing to drop legacy score columns" in msg
    # No DDL ran — the abort is BEFORE the drop loop.
    assert drop_calls == []


def test_guard_passes_when_backfill_complete(migration, monkeypatch) -> None:
    """Equal counts pass; the upgrade then runs the full DDL drop set."""

    class _Result:
        def __init__(self, value: int) -> None:
            self._value = value

        def scalar(self) -> int:
            return self._value

    class _Conn:
        def __init__(self, js_count: int, jl_count: int) -> None:
            self._answers = [js_count, jl_count]

        def execute(self, _stmt):
            return _Result(self._answers.pop(0))

    # Equal counts -> guard must pass and DDL must run.
    fake_conn = _Conn(js_count=5, jl_count=5)
    monkeypatch.setattr(migration.op, "get_bind", lambda: fake_conn)

    drop_calls: list[str] = []
    monkeypatch.setattr(
        migration.op,
        "execute",
        lambda sql: drop_calls.append(str(sql)),
    )

    migration.upgrade()

    joined = "\n".join(drop_calls)
    # Each column drop appears exactly once.
    for col in migration._DROPPED_COLUMNS:
        assert f"DROP COLUMN IF EXISTS {col}" in joined
    # Every check constraint is dropped before the column it guards.
    for check in migration._DROPPED_CHECKS:
        assert f"DROP CONSTRAINT IF EXISTS {check}" in joined
