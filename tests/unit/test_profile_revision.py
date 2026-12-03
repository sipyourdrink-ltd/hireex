"""MT-124 — profile-revision invalidation.

Profile commits used to refresh the embedding without invalidating
``job_scores``. The fix bumps a monotonic ``users.profile_revision``
on every embedding refresh and stamps the value onto every
``job_scores`` upsert. The unscored-jobs SELECT in
``flows.score._get_unscored_jobs`` then re-picks rows whose stamped
revision is older than the user's current revision.

These tests cover the unit-level invariants. The SQL-level join is
exercised against the live Postgres fixture in
``tests/integration/test_per_user_isolation.py`` (out of scope for
this ticket).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.scoring.per_user import _UPSERT_COLUMNS, ScorePayload, upsert_job_score


def test_upsert_columns_include_profile_revision() -> None:
    """Drift guard: the upsert column list must carry profile_revision."""
    assert "profile_revision" in _UPSERT_COLUMNS


@pytest.mark.asyncio
async def test_upsert_stamps_profile_revision() -> None:
    """A revision passed in lands in the bound params."""
    session = AsyncMock()
    captured: dict[str, Any] = {}

    async def _capture(stmt: Any) -> None:
        compiled = stmt.compile()
        captured["params"] = dict(compiled.params)

    session.execute = AsyncMock(side_effect=_capture)
    payload = ScorePayload(match_score=80)
    await upsert_job_score(
        session,
        user_id="alice@example.com",
        job_id=42,
        payload=payload,
        profile_revision=7,
    )

    assert captured["params"]["profile_revision"] == 7


@pytest.mark.asyncio
async def test_upsert_defaults_profile_revision_to_one() -> None:
    """Legacy call-sites that don't thread the revision still upsert."""
    session = AsyncMock()
    captured: dict[str, Any] = {}

    async def _capture(stmt: Any) -> None:
        compiled = stmt.compile()
        captured["params"] = dict(compiled.params)

    session.execute = AsyncMock(side_effect=_capture)
    await upsert_job_score(
        session,
        user_id="bob@example.com",
        job_id=7,
        payload=ScorePayload(match_score=50),
    )
    assert captured["params"]["profile_revision"] == 1


@pytest.mark.asyncio
async def test_recompute_user_embedding_bumps_revision() -> None:
    """``recompute_user_embedding`` bumps the revision, then writes the embedding.

    MT-557: the bump is its own statement and runs first, so an embedding
    failure cannot skip cache invalidation.
    """
    from unittest.mock import MagicMock, patch
    from uuid import uuid4

    captured: list[tuple[str, dict[str, Any]]] = []
    session = AsyncMock()

    async def _capture(stmt: Any, params: Any = None) -> Any:
        rendered = str(stmt.compile())
        captured.append((rendered, params or {}))
        result = MagicMock()
        result.first.return_value = (2,)  # RETURNING profile_revision
        return result

    session.execute = AsyncMock(side_effect=_capture)

    async def _fake_embed(_profile: object) -> list[float]:
        # Non-zero: a zero vector is refused (MT-559) and never written.
        return [0.1] * 384

    user_id = uuid4()
    with patch(
        "core.scoring.reuse.embed_profile",
        side_effect=_fake_embed,
    ):
        from core.profile import CandidateProfile
        from core.scoring.reuse import recompute_user_embedding

        # Minimal profile that passes validation.
        profile = CandidateProfile()
        await recompute_user_embedding(
            session,
            user_id=user_id,
            profile=profile,
        )

    assert len(captured) == 2
    # Whitespace normalisation — the SQL pretty-print pads the right
    # side of the assignment for column alignment.
    bump_sql, embed_sql = (" ".join(sql.split()) for sql, _ in captured)
    assert "profile_revision = profile_revision + 1" in bump_sql
    assert "profile_embedding" not in bump_sql
    assert "profile_embedding" in embed_sql
