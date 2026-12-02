"""MT-583 — GIN indexes on hot JSONB columns.

Revision ID: 2026_04_27_0009
Revises:    2026_04_27_0008
Create Date: 2026-04-27

Six tables declare JSONB columns; the planner falls back to seq scan on
``@>`` containment / key-existence queries because none of them have a
supporting GIN. Five of those columns are exercised today (or about to
be) by triage filters or admin tooling and earn an index now;
``raw_payload`` and ``match_evidence`` are deferred — payload blobs are
large enough that the GIN-build cost beats the read-side benefit until
a concrete consumer lands.

Indexes created (all ``CONCURRENTLY``, ``jsonb_path_ops`` operator
class — half the size of ``jsonb_ops`` and supports the ``@>`` operator
every consumer needs):

* ``gin_job_listings_tags`` — facet aggregation in ``/jobs/facets``
  plus the planned "filter by tag X" UI.
* ``gin_job_listings_keywords`` — same shape.
* ``gin_job_listings_industries`` — used by the role-fit drawer.
* ``gin_companies_seed_addresses`` — ATS planner filters by
  ``addresses[*].city``.
* ``gin_webhook_inbox_payload`` — admin "find webhook by field" grid
  uses containment.

Deferred (per the ticket §Out of scope):

* ``job_listings.raw_payload`` — ~5-10 KB blobs, no current consumer
  doing ``@>`` against it. GIN-build cost dominates until incident
  triage lands a concrete query.
* ``job_listings.job_functions`` — covered by the ``industries``
  index for the dominant query shape; revisit if a future consumer
  needs ``job_functions @> '...'``.
* ``job_scores.match_evidence`` — drawer reads it as a single value
  (no containment), GIN is wasted.

Per the runbook, runs ``CONCURRENTLY`` inside an
``op.get_context().autocommit_block()`` so Postgres accepts the
keyword. Idempotent ``IF NOT EXISTS`` clauses make a partial-failure
rerun safe; symmetric ``DROP INDEX CONCURRENTLY`` in the downgrade.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_27_0012"
down_revision: str | None = "2026_04_27_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the five GIN indexes ``CONCURRENTLY``."""
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS gin_job_listings_tags "
            "ON job_listings USING gin (tags jsonb_path_ops)",
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS gin_job_listings_keywords "
            "ON job_listings USING gin (keywords_extracted jsonb_path_ops)",
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS gin_job_listings_industries "
            "ON job_listings USING gin (industries jsonb_path_ops)",
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS gin_companies_seed_addresses "
            "ON companies_seed USING gin (addresses jsonb_path_ops)",
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS gin_webhook_inbox_payload "
            "ON webhook_inbox USING gin (payload jsonb_path_ops)",
        )


def downgrade() -> None:
    """Drop the five GIN indexes ``CONCURRENTLY``."""
    with op.get_context().autocommit_block():
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS gin_webhook_inbox_payload",
        )
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS gin_companies_seed_addresses",
        )
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS gin_job_listings_industries",
        )
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS gin_job_listings_keywords",
        )
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS gin_job_listings_tags",
        )
