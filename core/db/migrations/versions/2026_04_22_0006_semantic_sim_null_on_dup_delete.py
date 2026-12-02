"""Clear ``semantic_sim`` + ``score_reused_from`` when ``duplicate_of`` nulls out.

Revision ID: 2026_04_22_0006
Revises: 2026_04_22_0005
Create Date: 2026-04-22

Bug B#7 in the semantic-dedup bug-hunt report.

``duplicate_of`` has an ``ON DELETE SET NULL`` self-FK (see migration
``2026_04_22_0005``). When the parent row is deleted, the FK clears
``duplicate_of`` but leaves ``semantic_sim`` + ``score_reused_from``
dangling — the UI then shows a similarity score with no source job, and
``score_reused_from`` still points at the now-gone row (its own FK will
either null it out too or leave it, depending on delete order; either
way the two columns disagree with ``duplicate_of``).

Fix: a ``BEFORE UPDATE OF duplicate_of`` trigger that nulls both sibling
columns whenever ``duplicate_of`` transitions to ``NULL``. This catches
both the FK SET NULL path and any manual ``UPDATE ... SET duplicate_of =
NULL`` issued by ops. A BEFORE trigger mutates ``NEW`` in place so the
write is a single round-trip with no re-UPDATE.

Idempotent: trigger & function use ``CREATE OR REPLACE`` / ``DROP IF
EXISTS`` so partial replays are safe.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_22_0006"
down_revision = "2026_04_22_0005"
branch_labels = None
depends_on = None


_FN_NAME = "hireex_clear_semantic_sim_on_null_dup"
_TRIGGER_NAME = "trg_hireex_clear_semantic_sim"
_TABLE = "job_listings"


def upgrade() -> None:
    """Install the BEFORE-UPDATE trigger on ``job_listings.duplicate_of``."""
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {_FN_NAME}()
        RETURNS TRIGGER LANGUAGE plpgsql AS $$
        BEGIN
          IF NEW.duplicate_of IS NULL THEN
            NEW.semantic_sim := NULL;
            NEW.score_reused_from := NULL;
          END IF;
          RETURN NEW;
        END;
        $$;
        """,
    )
    # CREATE TRIGGER has no IF NOT EXISTS in Postgres; drop-then-create is the
    # canonical idempotent pattern.
    op.execute(f"DROP TRIGGER IF EXISTS {_TRIGGER_NAME} ON {_TABLE}")
    op.execute(
        f"""
        CREATE TRIGGER {_TRIGGER_NAME}
          BEFORE UPDATE OF duplicate_of ON {_TABLE}
          FOR EACH ROW EXECUTE FUNCTION {_FN_NAME}();
        """,
    )


def downgrade() -> None:
    """Drop the trigger + function."""
    op.execute(f"DROP TRIGGER IF EXISTS {_TRIGGER_NAME} ON {_TABLE}")
    op.execute(f"DROP FUNCTION IF EXISTS {_FN_NAME}()")
