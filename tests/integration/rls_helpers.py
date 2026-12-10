"""Shared setup for the RLS integration tests (review B2).

- Seeds run on the test DSN, which is usually the bootstrap superuser and
  bypasses RLS. Observations must not: :func:`act_as_app_user` switches the
  current transaction to the runtime role ``app_user``, for which RLS
  applies (no ``BYPASSRLS``), exactly like a request in production.
- ``job_scores.job_id`` references ``job_listings``, so a score row needs a
  real listing: :func:`seed_job_listing` inserts one with every NOT NULL
  column set, including ``uuid``.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from sqlalchemy import text

APP_ROLE = "app_user"


async def act_as_app_user(conn: Any, *tables: str) -> None:
    """Run the rest of the current transaction as the RLS-bound app role.

    ``app_user`` is the role the policies are written for (no
    ``BYPASSRLS``); the schema grants table access to its login member
    ``app_user_login``, which carries ``BYPASSRLS`` (MT-915). So the probe
    grants ``SELECT`` on ``tables`` to ``app_user`` inside this same
    transaction; the observing sessions never commit, so the grant is
    rolled back with them. Only a superuser connection is switched; a
    connection that already uses a dedicated login role keeps it.
    """
    superuser = (await conn.execute(text("SHOW is_superuser"))).scalar_one()
    if superuser != "on":
        return
    for table in tables:
        await conn.execute(text(f"GRANT SELECT ON {table} TO {APP_ROLE}"))
    await conn.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))


async def seed_job_listing(conn: Any, *, tag: str = "rls") -> int:
    """Insert one minimal ``job_listings`` row and return its id."""
    marker = uuid4()
    row = await conn.execute(
        text(
            "INSERT INTO job_listings (uuid, source, external_id, role_title, "
            "company_title, role_location, role_description, job_posting_url) "
            "VALUES (:uuid, :source, :external_id, 'Engineer', 'Acme', 'Remote', "
            "'Test listing', :url) RETURNING id"
        ),
        {
            "uuid": str(marker),
            "source": f"test-{tag}",
            "external_id": marker.hex,
            "url": f"https://jobs.invalid/{marker.hex}",
        },
    )
    return int(row.scalar_one())
