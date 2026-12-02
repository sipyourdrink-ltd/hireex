"""Widen user_action domain to include 'interview' and 'offer'.

Revision ID: 2026_04_22_0003
Revises: 2026_04_22_0002
Create Date: 2026-04-22

The ``user_action`` column on ``job_listings`` and ``job_scores`` is a
plain ``TEXT`` with no DB-level CHECK constraint; the allowed domain is
enforced in the API layer via Pydantic ``Literal``. This migration
widens the domain to include two new terminal states:

- ``interview`` — ordered between ``applied`` and ``offer``
- ``offer``     — terminal success state

The existing values (``applied``, ``skipped``, ``next``) and ``NULL``
(unmarked) are preserved.

Since there's no CHECK at the DB layer to widen, ``upgrade()`` drops any
legacy ``ck_user_action_domain`` constraint should it exist in a future
hardened variant and otherwise no-ops. The widening takes effect
through ``api.schemas.JobRow`` / ``JobActionRequest`` which accept the
new ``Literal`` values. Kept as a dedicated revision so the intent is
traceable in ``alembic history``.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_22_0003"
down_revision = "2026_04_22_0002"
branch_labels = None
depends_on = None


_TABLES: tuple[str, ...] = ("job_listings", "job_scores")
_CK_NAME = "ck_user_action_domain"


def upgrade() -> None:
    """Drop any pre-existing narrow CHECK on user_action; otherwise no-op."""
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {_CK_NAME}")


def downgrade() -> None:
    """Re-introduce a narrow CHECK that excludes 'interview' and 'offer'.

    Not symmetric with upgrade (which is a permissive no-op) because the
    prior state was unconstrained. Rolling back would mean disallowing the
    widened values, which requires an explicit constraint; we install it
    here so downgrade restores the *logical* pre-widening domain.
    """
    for table in _TABLES:
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {_CK_NAME} "
            f"CHECK (user_action IS NULL OR user_action IN "
            f"('applied','skipped','next'))",
        )
