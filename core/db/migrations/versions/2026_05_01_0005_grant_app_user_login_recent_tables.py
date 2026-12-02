"""MT-956 — restore app_user_login GRANTs on supabase_admin-owned tables.

Revision ID: 2026_05_01_0005
Revises:    2026_05_01_0004
Create Date: 2026-05-01

Recurring class of regression: a migration creates a new table while
running as ``supabase_admin``; the runtime DSN connects as
``app_user_login`` which is not auto-granted on tables it does not own,
so every read raises ``permission denied for table <name>``. The most
recent victim was ``pricing_config`` — the admin Plans tab fell back to
``DEFAULT_PLANS`` from code (showing $9 / $29 instead of the operator-
set $19 / $49) because :func:`core.billing.plans._load_from_db`
swallowed the ``InsufficientPrivilegeError`` and returned defaults.

Audit on 2026-05-01 surfaced 9 tables in the same shape:

* ``agent_dead_letter``
* ``companies_seed``
* ``email_suppressions``
* ``free_pool_cache``
* ``notifications``
* ``payment_processor_products``
* ``payment_processors``
* ``pricing_config``
* ``pricing_config_audit``
* ``user_notification_log``

This migration codifies the GRANTs so a fresh database (or a DB recreated
without the manual hotfix already applied to prod 2026-05-01 07:50 UTC)
lands with the correct privileges. Idempotent — running on a DB where
the GRANTs already exist is a no-op.

Also flips the privilege-default for FUTURE tables created by
``supabase_admin`` so this regression cannot recur. After this DDL
``supabase_admin`` will auto-grant ``SELECT, INSERT, UPDATE, DELETE``
to ``app_user_login`` on every new table it creates in ``public``.
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "2026_05_01_0005"
down_revision = "2026_05_01_0004"
branch_labels = None
depends_on = None


_TABLES = (
    "agent_dead_letter",
    "companies_seed",
    "email_suppressions",
    "free_pool_cache",
    "notifications",
    "payment_processor_products",
    "payment_processors",
    "pricing_config",
    "pricing_config_audit",
    "user_notification_log",
)


def upgrade() -> None:
    """Grant runtime perms on the 10 supabase_admin-owned tables.

    Plus set the privilege-default so future tables created by
    ``supabase_admin`` auto-grant the same set to ``app_user_login``.
    """
    for table in _TABLES:
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO app_user_login;",
        )

    # Future-proofing: any table supabase_admin creates from now on auto-
    # grants the runtime role. Belt-and-braces against the next migration
    # that forgets to add the GRANT.
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA public "
        "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_user_login;",
    )


def downgrade() -> None:
    """Reverse the GRANTs + the privilege-default."""
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA public "
        "REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM app_user_login;",
    )
    for table in _TABLES:
        op.execute(
            f"REVOKE SELECT, INSERT, UPDATE, DELETE ON {table} FROM app_user_login;",
        )
