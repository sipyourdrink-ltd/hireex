"""MT-551 regression: ``JobListing`` must NOT expose ``user_action``.

Triage actions live on the per-user ``job_scores`` row only. Removing
the attribute from the ORM model is the static-analysis tripwire that
catches a future refactor accidentally re-introducing the cross-tenant
write path.
"""

from __future__ import annotations

from core.db.models import JobListing


def test_user_action_field_dropped_from_joblisting() -> None:
    fields = JobListing.model_fields  # SQLModel reuses pydantic's
    assert "user_action" not in fields
    assert "user_action_ts" not in fields
    assert "user_action_reason" not in fields


def test_user_action_field_still_on_job_score() -> None:
    """Sanity: the per-user column is the ONE source of truth."""
    from core.db.models import JobScore

    fields = JobScore.model_fields
    assert "user_action" in fields
    assert "user_action_ts" in fields
    assert "user_action_reason" in fields
