"""MT-559 [GROWTH] regression: zero-norm embeddings must not poison
the donor + dedup paths.

We exercise the write-side guard (``recompute_user_embedding`` skips
the UPDATE when the embedder returns a zero vector) and assert the
read-side SQL carries the explicit ``vector_norm(...) > 0`` and NaN-
filter clauses.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_write_side_skips_zero_vector_persist(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A zero-norm embedding must NOT be written; warn + return."""
    from core.scoring import reuse

    session = AsyncMock()
    cursor = MagicMock()
    cursor.first.return_value = (1,)
    session.execute = AsyncMock(return_value=cursor)

    async def _zero_embed(_p: Any) -> list[float]:
        return [0.0] * reuse._PROFILE_EMB_DIM

    profile = MagicMock()
    caplog.set_level(logging.WARNING, logger="core.scoring.reuse")
    with patch.object(reuse, "embed_profile", new=_zero_embed):
        await reuse.recompute_user_embedding(
            session,
            user_id="u1",
            profile=profile,
        )

    # Only the bump UPDATE fired; the embedding UPDATE was skipped.
    assert session.execute.await_count == 1
    assert any("embedding_zero_vector" in rec.getMessage() for rec in caplog.records)


def test_find_donor_query_has_nan_filter_and_norm_guard() -> None:
    """Static check on the SQL — keeps the guard from silently regressing."""
    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[2] / "core" / "scoring" / "reuse.py"
    ).read_text()
    # The norm guard and NaN filter must both survive future edits.
    assert "vector_norm(u.profile_embedding) > 0" in src
    assert "vector_norm(me.emb) > 0" in src
    # ``x = x`` NaN-filter idiom — pgvector cosine returns NaN against
    # zero operands; equality is false for NaN so this drops them.
    assert "(1 - (u.profile_embedding <=> me.emb))" in src
    assert "= (1 - (u.profile_embedding <=> me.emb))" in src


def test_nearest_neighbor_query_has_nan_filter_and_norm_guard() -> None:
    """Same guards for the dedup path."""
    from pathlib import Path

    src = (
        Path(__file__).resolve().parents[2] / "core" / "semantic" / "store.py"
    ).read_text()
    assert "vector_norm(je.embedding) > 0" in src
    assert "(1 - (je.embedding <=> :vec))" in src
