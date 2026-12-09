"""Additive v2 scoring audit columns to ``job_scores``.

Revision ID: 0015_scoring_v2
Revises: 0014_billing
Create Date: 2026-12-09

* ``formula_version`` records which deterministic contract produced the row
  (``1`` legacy, ``2`` v2); existing rows keep ``1``.
* ``assessment`` stores the complete nine-field v2 input object (``{}`` for v1).
* ``haircut_multiplier`` / ``age_multiplier`` are the two audit multipliers
  of the v2 formula and stay ``NULL`` for v1.
* ``tier`` / ``recommendation`` classify the v2 final score and stay ``NULL``
  for v1: a legacy score is never silently reinterpreted as a tier.
* ``provider`` is widened from ``varchar(16)`` to ``varchar(32)`` so the
  custom provider IDs ``openai_compatible`` (17) and ``anthropic_compatible``
  (20) fit without shortening or renaming the provider. The model already
  maps ``provider`` to ``String(32)``; this same unreleased migration carries
  the alter before first publish.

For v1 the final stored ``score`` is unchanged; for v2 ``score`` is the v2
final while ``raw_score``/``model_fit`` remain the positive base. Downgrade
drops the six columns and narrows ``provider`` back to ``varchar(16)``,
refusing (raising) when longer values exist rather than truncating them;
re-upgrade restores the columns with the same defaults and re-widens
``provider``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015_scoring_v2"
down_revision: str | None = "0014_billing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "job_scores",
        sa.Column(
            "formula_version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
    )
    op.add_column(
        "job_scores",
        sa.Column(
            "assessment",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "job_scores",
        sa.Column("haircut_multiplier", sa.Numeric(8, 4), nullable=True),
    )
    op.add_column(
        "job_scores",
        sa.Column("age_multiplier", sa.Numeric(8, 4), nullable=True),
    )
    op.add_column(
        "job_scores",
        sa.Column("tier", sa.String(length=8), nullable=True),
    )
    op.add_column(
        "job_scores",
        sa.Column("recommendation", sa.String(length=16), nullable=True),
    )
    op.alter_column(
        "job_scores",
        "provider",
        existing_type=sa.String(length=16),
        type_=sa.String(length=32),
        existing_nullable=False,
    )


def downgrade() -> None:
    too_long = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM job_scores WHERE char_length(provider) > 16")
    )
    if too_long:
        raise RuntimeError(
            "downgrade refused: "
            f"{too_long} job_scores provider value(s) exceed varchar(16); "
            "narrowing would truncate them"
        )
    op.alter_column(
        "job_scores",
        "provider",
        existing_type=sa.String(length=32),
        type_=sa.String(length=16),
        existing_nullable=False,
    )
    for column in (
        "recommendation",
        "tier",
        "age_multiplier",
        "haircut_multiplier",
        "assessment",
        "formula_version",
    ):
        op.drop_column("job_scores", column)
