"""Create posting_field_records table for structured posting fields and overrides.

Revision ID: 2026_12_03_0003
Revises:    2026_12_03_0002
Create Date: 2026-12-03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "2026_12_03_0003"
down_revision: str | None = "2026_12_03_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "posting_field_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("posting_id", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("status_message", sa.String(length=500), nullable=True),
        sa.Column(
            "raw_text_snapshot",
            sa.Text(),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "extracted_fields_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "evidence_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "user_overrides_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("model_used", sa.String(length=160), nullable=True),
        sa.Column(
            "tokens_used",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.UniqueConstraint(
            "user_id",
            "posting_id",
            name="uq_posting_field_records_user_posting",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'structured', 'unprocessed_limit', 'no_model', 'failed')",
            name="ck_posting_field_records_status",
        ),
    )
    op.create_index(
        "idx_posting_field_records_user_status",
        "posting_field_records",
        ["user_id", "status"],
    )
    op.create_index(
        "idx_posting_field_records_posting_id",
        "posting_field_records",
        ["posting_id"],
    )

    op.execute("ALTER TABLE posting_field_records ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE posting_field_records FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY posting_field_records_tenant_select ON posting_field_records
          FOR SELECT
          USING (
            current_setting('app.current_user_is_admin', true) = 'true'
            OR user_id::text = current_setting('app.current_user_id', true)
          )
        """
    )
    op.execute(
        """
        CREATE POLICY posting_field_records_tenant_modify ON posting_field_records
          FOR ALL
          USING (
            current_setting('app.current_user_is_admin', true) = 'true'
            OR user_id::text = current_setting('app.current_user_id', true)
          )
          WITH CHECK (
            current_setting('app.current_user_is_admin', true) = 'true'
            OR user_id::text = current_setting('app.current_user_id', true)
          )
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP POLICY IF EXISTS posting_field_records_tenant_modify ON posting_field_records"
    )
    op.execute(
        "DROP POLICY IF EXISTS posting_field_records_tenant_select ON posting_field_records"
    )
    op.drop_index(
        "idx_posting_field_records_posting_id",
        table_name="posting_field_records",
    )
    op.drop_index(
        "idx_posting_field_records_user_status",
        table_name="posting_field_records",
    )
    op.drop_table("posting_field_records")
