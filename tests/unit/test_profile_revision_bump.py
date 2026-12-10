"""MT-557 regression: profile-revision bump must NOT depend on a
successful embedding refresh. The legacy combined UPDATE meant a
fastembed cold-start crash silently swallowed both the embedding and
the revision bump, leaving stale ``job_scores`` rows wedged forever.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_bump_user_revision_helper_atomically_increments() -> None:
    """The standalone helper must run a single UPDATE+RETURNING."""
    from core.profile.revision import bump_user_revision

    session = AsyncMock()
    cursor = MagicMock()
    cursor.first.return_value = (5,)
    session.execute = AsyncMock(return_value=cursor)

    new_rev = await bump_user_revision(session, user_id="u1")
    assert new_rev == 5
    session.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_recompute_embedding_bumps_revision_even_on_embed_failure() -> None:
    """The bump fires BEFORE the embedding step so a fastembed crash
    cannot strand the score cache.
    """
    from core.scoring import reuse

    session = AsyncMock()
    cursor = MagicMock()
    cursor.first.return_value = (7,)
    session.execute = AsyncMock(return_value=cursor)

    profile = MagicMock()

    async def _crashing_embed(_p: Any) -> Any:
        raise RuntimeError("fastembed cold-start: model file missing")

    with patch.object(reuse, "embed_profile", new=_crashing_embed):
        # Should not raise — embedding is best-effort.
        await reuse.recompute_user_embedding(
            session,
            user_id="u1",
            profile=profile,
        )

    # The bump-side UPDATE was issued before the embed crash.
    assert session.execute.await_count >= 1
    bump_call = session.execute.await_args_list[0]
    sql_arg = bump_call.args[0]
    assert "profile_revision" in str(sql_arg)
    assert "+ 1" in str(sql_arg)


@pytest.mark.asyncio
async def test_recompute_embedding_writes_vector_when_embed_succeeds() -> None:
    """Happy path: bump UPDATE, then a SET profile_embedding UPDATE."""
    from core.scoring import reuse

    session = AsyncMock()
    cursor = MagicMock()
    cursor.first.return_value = (3,)
    session.execute = AsyncMock(return_value=cursor)

    async def _ok_embed(_p: Any) -> list[float]:
        return [0.1] * reuse._PROFILE_EMB_DIM

    profile = MagicMock()
    with patch.object(reuse, "embed_profile", new=_ok_embed):
        await reuse.recompute_user_embedding(
            session,
            user_id="u1",
            profile=profile,
        )

    # First UPDATE bumps revision; second sets the embedding.
    statements = [str(c.args[0]) for c in session.execute.await_args_list]
    assert any("profile_revision" in s for s in statements[:1])
    assert any("profile_embedding" in s for s in statements[1:])
