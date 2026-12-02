"""MT-146: stop ``user_settings`` UPSERTs from clobbering ``skipped_onboarding``.

Revision ID: 2026_04_26_0008
Revises:    2026_04_26_0007
Create Date: 2026-04-26

The MT-50 migration's UPSERT (``2026_04_25_0023``) and the runtime
upsert in ``core/settings_store.py`` write
``skipped_onboarding = EXCLUDED.skipped_onboarding`` unconditionally.
Every other column in the same SET list uses
``COALESCE(EXCLUDED.col, user_settings.col)``. Partial settings saves
(the only kind the dashboard makes — it PATCHes one field at a time)
carry no ``skipped_onboarding`` key; the bind defaults to ``false``;
the UPSERT silently un-skips the user's onboarding. The MT-50 P0 walks
back in via the same statement that fixed it.

This migration handles the *DATA* side:
  * Resurrects the flag for users who clearly already used the app —
    a non-synthetic user with a ``last_active_at`` row, a completed
    onboarding marker (``profile_revision > 1`` after MT-124), or any
    job_scores / agent_runs / model_calls / wallet_ledger row pointing
    at them. These users almost certainly clicked "Skip onboarding" or
    completed the wizard; the flag was clobbered by a subsequent partial
    save. Idempotent — only flips ``false → true``, never the other way.

The runtime SQL fix lives in ``core/settings_store.py`` (this commit
ships the migration + the source change together).
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_26_0008"
down_revision = "2026_04_26_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Repair clobbered ``skipped_onboarding`` flags for active users."""
    # Heuristic: a user who has any audit footprint (jobs scored, agent
    # run, wallet ledger entry, model call, profile revision > 1) has
    # already crossed the onboarding gate. If their flag is currently
    # ``false`` it is the partial-save clobber bug; flip back to true.
    #
    # Skips synthetic users (MT-X ``users.is_synthetic = TRUE``) so seed
    # rows do not get touched. Idempotent — re-running is a no-op once
    # every active row is true.
    op.execute(
        """
        UPDATE user_settings us
           SET skipped_onboarding = TRUE,
               updated_at         = now()
          FROM users u
         WHERE us.user_id = u.id
           AND us.skipped_onboarding = FALSE
           AND COALESCE(u.is_synthetic, FALSE) = FALSE
           AND (
                u.profile_revision > 1
             OR EXISTS (
                    SELECT 1 FROM job_scores js
                     WHERE js.user_id = u.id
                )
             OR EXISTS (
                    SELECT 1 FROM agent_runs ar
                     WHERE ar.user_id = u.id
                )
             OR EXISTS (
                    SELECT 1 FROM model_calls mc
                     WHERE mc.user_id = u.id
                )
             OR EXISTS (
                    SELECT 1 FROM wallet_ledger wl
                     WHERE wl.user_id = u.id
                )
           )
        """,
    )


def downgrade() -> None:
    """No structural change to revert; the data flip is one-way safe."""
    # Intentionally a no-op. Reverting "skipped_onboarding=true" rows
    # back to false would re-introduce the bug for every legitimately-
    # repaired user. Operators who really want to undo can run the
    # opposite UPDATE by hand.
