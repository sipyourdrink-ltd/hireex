"""Read one explicitly approved synthetic discovery run per fixture user.

Only disposable test databases belong here. The fixture mapping is supplied by
the test host, never by tool arguments. No entry point installs this reader.
"""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from mcp.remote_review import ReadPage, ReviewPage

from app.db import Database
from app.settings_store import UserSettings
from app.tables.settings import UserSettingsRow
from domain.job_query import JobFilter, query_jobs
from domain.search_brief import MAX_EXAMINED

# Keep run metadata, descriptions, raw scores and future JobItem fields local.
_FIELDS = {
    "id", "title", "company", "source", "attribution", "url", "collected_at", "location",
    "work_type", "salary_min", "salary_max", "salary_currency", "salary_period", "score",
    "action", "archived", "closed",
}


def fixture_run_reader(*, database: Database, approved_runs: Mapping[UUID, UUID]) -> ReadPage:
    """Freeze the fixture scope. Recheck visibility and settings on every read."""
    if database.runtime_role != "hireex_app":
        raise ValueError("Fixture review requires the hireex_app runtime role")
    runs = dict(approved_runs)

    async def read(user_id: UUID, query: JobFilter) -> ReviewPage:
        run_id = runs.get(user_id)
        # Passing None to query_jobs would select the shared corpus.
        if not isinstance(user_id, UUID) or not isinstance(run_id, UUID):
            raise ValueError("Missing approved fixture run")
        if query != JobFilter(
            q=query.q, company_exact=query.company_exact, action="open", archived=False,
            closed=False, sort="adjusted", page=1, page_size=MAX_EXAMINED,
        ):
            raise ValueError("Unexpected review filter")

        async with database.session_scope(user_id=user_id) as session:
            # A missing settings row must never silently become an empty block list.
            row = await session.get(UserSettingsRow, user_id)
            if row is None or row.user_id != user_id or "blocked_companies" not in row.document:
                raise ValueError("Missing fixture settings")
            settings = UserSettings.model_validate(row.document)
            page = await query_jobs(
                session, user_id=user_id, run_id=run_id,
                filter=query.with_blocked(settings.blocked_companies),
            )
        run = page.run
        if (
            page.scope != "run" or run is None or run.id != run_id
            or run.status != "completed" or not run.membership_tracked
            or run.has_failures or run.state not in ("ok", "empty") or page.state != run.state
            or page.total > run.observed_count
        ):
            raise ValueError("Unavailable fixture run")

        return ReviewPage(user_id, page.model_dump(mode="json", include={
            "page": True, "page_size": True, "total": True, "items": {"__all__": _FIELDS},
        }))

    return read
