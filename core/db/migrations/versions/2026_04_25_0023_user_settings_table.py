"""MT-50: per-user user_settings table with RLS (replaces shared JSON file).

Revision ID: 2026_04_25_0023
Revises:    2026_04_25_0022
Create Date: 2026-04-25

Root cause: ``core/settings_store.py`` wrote a single
``config/user_settings.json`` shared by every user in the process. One
user clicking "Skip onboarding" stamped the flag for everyone
(MT-50 P0).

This migration:
  1. Creates ``user_settings`` keyed by ``users.id`` UUID (PK = FK).
  2. Enables RLS with a policy that lets each user see only their own
     row (admin bypass via ``app.current_user_is_admin``).
  3. GRANTs explicit DML to ``app_user_login`` and ``app_user``.

One-shot data migration (idempotent):
  Reads every ``config/user_settings/<email>.json`` and the legacy
  ``config/user_settings.json`` (global file), looks up the matching
  ``users.id`` by email, and UPSERTs the merged dict into the new
  table. The global file's content seeds the FIRST ultra-admin row
  only — not broadcast to all users.

``down_revision`` chains after MT-38 (job_scores user_id uuid retype)
in the linearised 2026-04-25 migration sequence.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from alembic import op
import sqlalchemy as sa

from core.llm.safe_log import hash_email

log = logging.getLogger(__name__)

revision = "2026_04_25_0023"
down_revision = "2026_04_25_0022"
branch_labels = None
depends_on = None

# Repo root relative to this file: migrations/versions/ → core/db/ → core/ → root
_REPO_ROOT = Path(__file__).resolve().parents[4]
_SETTINGS_DIR = _REPO_ROOT / "config" / "user_settings"
_LEGACY_PATH = _REPO_ROOT / "config" / "user_settings.json"


def upgrade() -> None:
    """Create user_settings, RLS policy, grants, and migrate legacy data."""
    # ------------------------------------------------------------------
    # 1. Table
    # ------------------------------------------------------------------
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS user_settings (
            user_id                  UUID        PRIMARY KEY
                                                 REFERENCES users(id)
                                                 ON DELETE CASCADE,
            archetype                TEXT,
            skipped_onboarding       BOOLEAN     NOT NULL DEFAULT FALSE,
            backend                  TEXT,
            model_default            TEXT,
            model_fallback           TEXT,
            base_url                 TEXT,
            prefilter_model          TEXT,
            source_enabled           JSONB,
            dedup_cosine_threshold   REAL,
            dedup_similar_threshold  REAL,
            openrouter_api_key       TEXT,
            tavily_api_key           TEXT,
            linkedin_username        TEXT,
            linkedin_password        TEXT,
            updated_at               TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )

    # ------------------------------------------------------------------
    # 2. RLS
    # ------------------------------------------------------------------
    op.execute("ALTER TABLE user_settings ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_policies
                 WHERE tablename = 'user_settings'
                   AND policyname = 'user_settings_self'
            ) THEN
                EXECUTE $sql$
                    CREATE POLICY user_settings_self ON user_settings
                        USING (
                            (current_setting('app.current_user_is_admin', true) = 'true')
                            OR user_id::text =
                               current_setting('app.current_user_id', true)
                        )
                        WITH CHECK (
                            (current_setting('app.current_user_is_admin', true) = 'true')
                            OR user_id::text =
                               current_setting('app.current_user_id', true)
                        )
                $sql$;
            END IF;
        END
        $$
        """,
    )

    # ------------------------------------------------------------------
    # 3. Grants
    # ------------------------------------------------------------------
    for role in ("app_user_login", "app_user"):
        op.execute(
            f"DO $$ BEGIN "
            f"  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{role}') THEN "
            f"    EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE "
            f"             ON user_settings TO {role}'; "
            f"  END IF; "
            f"END $$;",
        )

    # ------------------------------------------------------------------
    # 4. One-shot data migration (idempotent UPSERT)
    # ------------------------------------------------------------------
    conn = op.get_bind()
    _migrate_legacy_data(conn)


def _migrate_legacy_data(conn: sa.engine.Connection) -> None:
    """Read legacy JSON files and UPSERT into user_settings.

    Strategy:
    - Per-user files in ``config/user_settings/<email>.json`` → look up
      the user by email and upsert their row.
    - The global ``config/user_settings.json`` seeds the first
      ultra-admin row ONLY (ordered by ``created_at ASC``). This is the
      bug we are fixing — the global file must NOT fan out to all users.

    Idempotent: re-running is a no-op because of ``ON CONFLICT DO UPDATE``.
    """
    migrated: set[str] = set()

    # Per-email files first (authoritative for that user's data).
    if _SETTINGS_DIR.is_dir():
        for json_path in _SETTINGS_DIR.glob("*.json"):
            email = json_path.stem  # filename without .json = email
            try:
                data = json.loads(json_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                log.warning("user_settings_migrate: skip %s — %s", json_path, exc)
                continue
            if not isinstance(data, dict):
                continue
            row = conn.execute(
                sa.text("SELECT id FROM users WHERE email = :email LIMIT 1"),
                {"email": email},
            ).fetchone()
            if row is None:
                # MT-194: hash email before logging — the migration is run
                # in CI/CD pipelines that ship logs to forwarders.
                log.info(
                    "user_settings_migrate: no user for email_h=%s, skipping",
                    hash_email(email),
                )
                continue
            _upsert(conn, str(row[0]), data)
            migrated.add(str(row[0]))
            log.info(
                "user_settings_migrate: migrated per-email file (email_h=%s)",
                hash_email(email),
            )

    # Global legacy file → first ultra-admin only.
    if _LEGACY_PATH.exists():
        try:
            global_data = json.loads(_LEGACY_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("user_settings_migrate: cannot read global file — %s", exc)
            global_data = {}

        if isinstance(global_data, dict):
            # Pick the earliest-created admin user as the seed target.
            row = conn.execute(
                sa.text(
                    "SELECT id FROM users WHERE is_admin = TRUE "
                    "ORDER BY created_at ASC NULLS LAST LIMIT 1",
                ),
            ).fetchone()
            if row is not None and str(row[0]) not in migrated:
                _upsert(conn, str(row[0]), global_data)
                log.info(
                    "user_settings_migrate: seeded global file into ultra-admin %s",
                    row[0],
                )


_COLUMNS = (
    "archetype",
    "skipped_onboarding",
    "backend",
    "model_default",
    "model_fallback",
    "base_url",
    "prefilter_model",
    "source_enabled",
    "dedup_cosine_threshold",
    "dedup_similar_threshold",
    "openrouter_api_key",
    "tavily_api_key",
    "linkedin_username",
    "linkedin_password",
)


def _upsert(conn: sa.engine.Connection, user_id: str, data: dict) -> None:
    """UPSERT one row into user_settings, extracting only known columns."""
    import json as _json

    source_enabled = data.get("source_enabled")
    if source_enabled is not None and not isinstance(source_enabled, str):
        source_enabled = _json.dumps(source_enabled)

    conn.execute(
        sa.text(
            """
            INSERT INTO user_settings (
                user_id, archetype, skipped_onboarding, backend,
                model_default, model_fallback, base_url, prefilter_model,
                source_enabled, dedup_cosine_threshold, dedup_similar_threshold,
                openrouter_api_key, tavily_api_key, linkedin_username,
                linkedin_password, updated_at
            ) VALUES (
                :user_id, :archetype, :skipped_onboarding, :backend,
                :model_default, :model_fallback, :base_url, :prefilter_model,
                CAST(:source_enabled AS jsonb), :dedup_cosine_threshold,
                :dedup_similar_threshold, :openrouter_api_key, :tavily_api_key,
                :linkedin_username, :linkedin_password, now()
            )
            ON CONFLICT (user_id) DO UPDATE SET
                archetype                = COALESCE(EXCLUDED.archetype,
                                                    user_settings.archetype),
                skipped_onboarding       = EXCLUDED.skipped_onboarding,
                backend                  = COALESCE(EXCLUDED.backend,
                                                    user_settings.backend),
                model_default            = COALESCE(EXCLUDED.model_default,
                                                    user_settings.model_default),
                model_fallback           = COALESCE(EXCLUDED.model_fallback,
                                                    user_settings.model_fallback),
                base_url                 = COALESCE(EXCLUDED.base_url,
                                                    user_settings.base_url),
                prefilter_model          = COALESCE(EXCLUDED.prefilter_model,
                                                    user_settings.prefilter_model),
                source_enabled           = COALESCE(EXCLUDED.source_enabled,
                                                    user_settings.source_enabled),
                dedup_cosine_threshold   = COALESCE(EXCLUDED.dedup_cosine_threshold,
                                                    user_settings.dedup_cosine_threshold),
                dedup_similar_threshold  = COALESCE(EXCLUDED.dedup_similar_threshold,
                                                    user_settings.dedup_similar_threshold),
                openrouter_api_key       = COALESCE(EXCLUDED.openrouter_api_key,
                                                    user_settings.openrouter_api_key),
                tavily_api_key           = COALESCE(EXCLUDED.tavily_api_key,
                                                    user_settings.tavily_api_key),
                linkedin_username        = COALESCE(EXCLUDED.linkedin_username,
                                                    user_settings.linkedin_username),
                linkedin_password        = COALESCE(EXCLUDED.linkedin_password,
                                                    user_settings.linkedin_password),
                updated_at               = now()
            """,
        ),
        {
            "user_id": user_id,
            "archetype": data.get("archetype"),
            "skipped_onboarding": bool(data.get("skipped_onboarding", False)),
            "backend": data.get("backend"),
            "model_default": data.get("model_default"),
            "model_fallback": data.get("model_fallback"),
            "base_url": data.get("base_url"),
            "prefilter_model": data.get("prefilter_model"),
            "source_enabled": source_enabled,
            "dedup_cosine_threshold": data.get("dedup_cosine_threshold"),
            "dedup_similar_threshold": data.get("dedup_similar_threshold"),
            "openrouter_api_key": data.get("openrouter_api_key"),
            "tavily_api_key": data.get("tavily_api_key"),
            "linkedin_username": data.get("linkedin_username"),
            "linkedin_password": data.get("linkedin_password"),
        },
    )


def downgrade() -> None:
    """Drop user_settings (data loss — back up the table before downgrading)."""
    op.execute("DROP TABLE IF EXISTS user_settings")
