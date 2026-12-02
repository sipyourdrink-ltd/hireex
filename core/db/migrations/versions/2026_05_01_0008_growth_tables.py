"""MT-927/928/929 — growth-side tables (referrals, churn alerts, quarterly offers).

Revision ID: 2026_05_01_0008
Revises:    2026_05_01_0005
Create Date: 2026-05-01

Skeleton MVP storage for the three growth campaigns shipped in batch V:

* ``referrals``         — single-hop referral ledger. One row per
                          (inviter, invitee) pairing; ``status`` walks
                          ``pending`` → ``qualified`` → ``rewarded``.
* ``churn_alerts``      — anti-churn cadence stamps. One row per
                          (user, stage) so the cron does not re-mail
                          the D-7 / D-14 / D-30 nudge twice.
* ``quarterly_offers``  — operator-toggled banner copy + eligibility
                          window for the Pro quarterly upsell. One
                          active row at a time; ``is_active`` flag
                          flipped from /admin/growth.

Two ``users`` columns ride along — neither has a write path in this
batch (ticket forbids touching ``core/billing/wallet.py``); they are
provisioned now so MT-93x follow-ups can flip them without another
migration:

* ``users.referral_code``  TEXT UNIQUE — populated lazily on first
                           `/referrals/me` GET. Indexed for the
                           ``/invite/<code>`` landing-page lookup.
* ``users.last_anti_churn_email_at``  TIMESTAMPTZ — set by the cron
                                      after a successful enqueue.

Idempotent: ``CREATE TABLE IF NOT EXISTS`` + ``ADD COLUMN IF NOT
EXISTS`` so a partial-apply re-run is safe. Downgrade drops the three
tables and the two columns — explicit data loss is the expected shape
on a manual ``alembic downgrade``.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_05_01_0008"
down_revision: str | tuple[str, ...] | None = "2026_05_01_0005"
branch_labels: tuple[str, ...] | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Provision the three growth tables + two ``users`` columns."""
    # MT-927: single-hop referral ledger.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS referrals (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            inviter_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            invitee_id UUID REFERENCES users(id) ON DELETE SET NULL,
            invite_code TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'qualified', 'rewarded')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            qualified_at TIMESTAMPTZ,
            rewarded_at TIMESTAMPTZ
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_referrals_inviter "
        "ON referrals (inviter_id, status)",
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_referrals_invitee "
        "ON referrals (invitee_id) WHERE invitee_id IS NOT NULL",
    )

    # MT-928: anti-churn cadence stamps.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS churn_alerts (
            id BIGSERIAL PRIMARY KEY,
            user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            stage TEXT NOT NULL CHECK (stage IN ('d7', 'd14', 'd30')),
            sent_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (user_id, stage)
        )
        """,
    )

    # MT-929: quarterly Pro offer toggle + copy override.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS quarterly_offers (
            id BIGSERIAL PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            is_active BOOLEAN NOT NULL DEFAULT FALSE,
            discount_pct INTEGER NOT NULL DEFAULT 25
                CHECK (discount_pct BETWEEN 0 AND 90),
            banner_copy TEXT,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_by UUID REFERENCES users(id) ON DELETE SET NULL
        )
        """,
    )
    op.execute(
        """
        INSERT INTO quarterly_offers (slug, is_active, discount_pct, banner_copy)
        VALUES ('pro_quarterly_25', FALSE, 25,
                'Pay quarterly, save 25% — $65 every 3 months instead of $87.')
        ON CONFLICT (slug) DO NOTHING
        """,
    )

    # Users columns — referral code + last anti-churn stamp.
    op.execute(
        "ALTER TABLE users "
        "ADD COLUMN IF NOT EXISTS referral_code TEXT",
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_users_referral_code "
        "ON users (referral_code) WHERE referral_code IS NOT NULL",
    )
    op.execute(
        "ALTER TABLE users "
        "ADD COLUMN IF NOT EXISTS last_anti_churn_email_at TIMESTAMPTZ",
    )

    # MT-956 carry-over: GRANT runtime perms so the api-worker (running as
    # ``app_user_login``) can read/write the new tables. The default-
    # privileges ALTER from migration 0005 only covers tables created
    # *after* it; these new ones still need the explicit grant.
    for tbl in ("referrals", "churn_alerts", "quarterly_offers"):
        op.execute(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {tbl} TO app_user_login",
        )
    # BIGSERIAL columns mint a backing sequence; grant USAGE so the
    # runtime role can advance the counter on INSERT.
    for seq in ("churn_alerts_id_seq", "quarterly_offers_id_seq"):
        op.execute(f"GRANT USAGE ON SEQUENCE {seq} TO app_user_login")


def downgrade() -> None:
    """Drop the three tables + the two ``users`` columns."""
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS last_anti_churn_email_at")
    op.execute("DROP INDEX IF EXISTS uq_users_referral_code")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS referral_code")
    op.execute("DROP TABLE IF EXISTS quarterly_offers")
    op.execute("DROP TABLE IF EXISTS churn_alerts")
    op.execute("DROP INDEX IF EXISTS uq_referrals_invitee")
    op.execute("DROP INDEX IF EXISTS ix_referrals_inviter")
    op.execute("DROP TABLE IF EXISTS referrals")
