"""Remember the public employer board behind a shared mirror.

Keep only a board key. The collecting account, visit, URL, job ID on the
original board and observation body stay out of the shared index.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision = "0026_posting_boards"
down_revision = "0025_sources_closures"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Canonical employer links admitted by approved_original_url. Use the same
# extractor for the upgrade and new imports. Never index arbitrary URL paths.
_BOARDS = {
    "greenhouse": r"(?:[b]oards|job-boards)(?:\.eu)?\.greenhouse\.io/",
    "lever": r"jobs(?:\.eu)?\.lever\.co/",
    "ashby": r"jobs\.ashbyhq\.com/",
    "workable": r"apply\.workable\.com/",
    "smartrecruiters": r"jobs\.smartrecruiters\.com/",
    "rippling": r"ats\.rippling\.com/(?:[a-z]{2}-[a-z]{2}/)?",
}


def upgrade() -> None:
    op.create_table(
        "posting_boards",
        sa.Column("posting_id", sa.Uuid(), sa.ForeignKey("job_postings.id", ondelete="CASCADE")),
        sa.Column("board", sa.String(133)),
        sa.PrimaryKeyConstraint("posting_id", "board"),
    )
    op.execute("GRANT SELECT, INSERT ON posting_boards TO hireex_app")
    expressions = ", ".join(
        f"'{source}:' || substring(lower(link) from '^https?://{host}([a-z0-9][a-z0-9_.-]{{0,99}})/')"
        for source, host in _BOARDS.items()
    )
    op.execute(f"""
        CREATE FUNCTION public.posting_board(link text) RETURNS text
        LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
        AS $$ SELECT coalesce({expressions}) $$
    """)
    # Only the migration owner can backfill across workspaces. The exclusive
    # lock and DDL are transactional. Never commit weakened row security.
    op.execute("ALTER TABLE posting_observations NO FORCE ROW LEVEL SECURITY")
    op.execute("SET LOCAL row_security = off")
    op.execute("""
        INSERT INTO posting_boards (posting_id, board)
        SELECT posting_id, public.posting_board(canonical_url)
        FROM posting_observations WHERE public.posting_board(canonical_url) IS NOT NULL
        ON CONFLICT DO NOTHING
    """)
    op.execute("ALTER TABLE posting_observations FORCE ROW LEVEL SECURITY")
    op.execute("SET LOCAL row_security = on")


def downgrade() -> None:
    op.drop_table("posting_boards")
    op.execute("DROP FUNCTION public.posting_board(text)")
