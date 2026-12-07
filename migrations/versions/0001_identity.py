"""Identity baseline: users and revocable sessions with row-level security.

Revision ID: 0001_identity
Revises:
Create Date: 2026-12-07

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_identity"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_USER = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "is_owner",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="users_pkey"),
    )
    op.create_index(
        "users_single_owner_key",
        "users",
        ["is_owner"],
        unique=True,
        postgresql_where=sa.text("is_owner"),
    )

    op.create_table(
        "user_sessions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="user_sessions_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="user_sessions_pkey"),
        sa.UniqueConstraint("token_hash", name="user_sessions_token_hash_key"),
    )
    op.create_index("user_sessions_user_id_idx", "user_sessions", ["user_id"])

    op.execute("ALTER TABLE users ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE users FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_sessions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_sessions FORCE ROW LEVEL SECURITY")

    op.execute(
        f"""
        CREATE POLICY users_bootstrap_read ON users
        FOR SELECT
        USING (is_owner OR id = {CURRENT_USER})
        """
    )
    op.execute(
        """
        CREATE POLICY users_owner_insert ON users
        FOR INSERT
        WITH CHECK (is_owner)
        """
    )
    op.execute(
        f"""
        CREATE POLICY user_sessions_self ON user_sessions
        USING (user_id = {CURRENT_USER})
        WITH CHECK (user_id = {CURRENT_USER})
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS user_sessions_self ON user_sessions")
    op.execute("DROP POLICY IF EXISTS users_owner_insert ON users")
    op.execute("DROP POLICY IF EXISTS users_bootstrap_read ON users")
    op.drop_index("user_sessions_user_id_idx", table_name="user_sessions")
    op.drop_table("user_sessions")
    op.drop_index("users_single_owner_key", table_name="users")
    op.drop_table("users")
