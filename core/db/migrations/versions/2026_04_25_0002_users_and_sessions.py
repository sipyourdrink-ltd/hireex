"""users and user_sessions tables for MT-02 auth foundation.

Revision ID: 2026_04_25_0002
Revises:    2026_04_25_0001
Create Date: 2026-04-25

Creates two new app-side tables (``public.users`` / ``public.user_sessions``)
to back the GoTrue magic-link flow. GoTrue itself owns the ``auth.*``
schema; the rows here are an app-side projection that every user-scoped
table created by MT-04+ FKs onto.

Plan slugs are ``free`` / ``plus`` / ``pro`` (per the MT-02 amendment;
older drafts mention ``standard`` / ``premium`` — those map to ``plus`` /
``pro``). The ``billing_*`` columns are provider-agnostic per MT-09
amendment 3 (Lemon Squeezy is the v1 provider, populated by MT-09).
``downgrade`` drops only the two new tables; the ``citext`` extension is
left in place because it is cheap and may be reused.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "2026_04_25_0002"
down_revision = "2026_04_25_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Enable citext, create users + user_sessions, and their indexes."""
    op.execute("CREATE EXTENSION IF NOT EXISTS citext")
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")  # gen_random_uuid()

    op.create_table(
        "users",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column("email", postgresql.CITEXT(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column(
            "is_admin",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "plan",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'free'"),
        ),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
        sa.Column("billing_customer_id", sa.Text(), nullable=True),
        sa.Column("billing_subscription_id", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "last_active_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.UniqueConstraint("email", name="uq_users_email"),
        sa.CheckConstraint(
            "plan IN ('free','plus','pro')",
            name="ck_users_plan_slug",
        ),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_org_id", "users", ["org_id"])

    op.create_table(
        "user_sessions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("jwt_id", sa.Text(), nullable=False),
        sa.Column("refresh_token_hash", sa.Text(), nullable=True),
        sa.Column(
            "last_active_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "expires_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.Column("ip", sa.Text(), nullable=True),
        sa.Column("user_agent", sa.Text(), nullable=True),
        sa.Column(
            "revoked_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.UniqueConstraint("jwt_id", name="uq_user_sessions_jti"),
    )
    op.create_index(
        "ix_user_sessions_user_id",
        "user_sessions",
        ["user_id"],
    )

    # Seed the two admin users idempotently. ``gen_random_uuid()`` fills
    # the PK via the column default; ``ON CONFLICT (email) DO NOTHING``
    # keeps re-runs free of churn (the orchestrator amendment forbids
    # generating UUIDs in the seed body).
    for email in ("admin@hireex.ai", "user@hireex.ai"):
        op.execute(
            sa.text(
                "INSERT INTO users (email, is_admin, plan) "
                "VALUES (:email, TRUE, 'free') "
                "ON CONFLICT (email) DO NOTHING",
            ).bindparams(email=email),
        )


def downgrade() -> None:
    """Drop the two new tables in FK-safe order; leave citext in place."""
    op.drop_index("ix_user_sessions_user_id", table_name="user_sessions")
    op.drop_table("user_sessions")
    op.drop_index("ix_users_org_id", table_name="users")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_table("users")
