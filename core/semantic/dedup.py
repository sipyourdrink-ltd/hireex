"""Public ingest-side API for semantic dedup + score-reuse.

:func:`semantic_lookup` is called between the SHA256-dedup stage and the
prefilter: given a normalized ingest row, it embeds the text and asks
pgvector for the closest already-scored neighbour. On a cosine hit above
the threshold, it bundles the neighbour's scored axes into a
:class:`SemanticMatch` so ``flows/ingest.py`` can skip the scorer and copy
the fields straight onto the new row.

:func:`persist_embedding` is called **after** a fresh score lands so the
next batch can reuse those axes.

Both functions short-circuit to ``None`` / no-op when
:func:`is_enabled` returns ``False`` (feature flag
``HIREEX_SEMANTIC_DEDUP_ENABLED``). The flag is read per-call — tests can
toggle it via ``monkeypatch.setenv`` without re-importing the module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import logging
import os
from typing import Any

from core.semantic.embedder import Embedder, get_embedder
from core.semantic.store import (
    fetch_scored_axes,
    nearest_neighbor,
    upsert_embedding,
)

logger = logging.getLogger(__name__)


_DEFAULT_COSINE = 0.97
_DESC_CAP = 2000
# Minimum combined length of informative text (title + company + location +
# description). Below this, the embedding is too noisy — unrelated rows with
# identical titles routinely cosine > 0.95, producing false dedup hits. Bug
# B#4 in the dedup report.
_MIN_INFORMATIVE_CHARS = 40
_TRUTHY = {"1", "true", "yes", "on"}


# --------------------------------------------------------------------------- #
# Public dataclass                                                            #
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class SemanticMatch:
    """Outcome of a successful neighbour lookup.

    ``scored_axes`` carries the full payload T-413 needs to copy onto the
    duplicate row — pre-fetched here so the ingest flow never re-queries
    the database.
    """

    source_job_id: int
    cosine: float
    model: str
    scored_axes: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- #
# Feature flag + settings                                                     #
# --------------------------------------------------------------------------- #


def is_enabled() -> bool:
    """Whether the semantic-dedup stage is live in this process.

    Reads env ``HIREEX_SEMANTIC_DEDUP_ENABLED``. Truthy values
    (``1``/``true``/``yes``/``on``, case-insensitive) switch the feature on;
    anything else (including unset) keeps it off so the flag is safe to ship
    in production by default.
    """
    val = os.environ.get("HIREEX_SEMANTIC_DEDUP_ENABLED", "").strip().lower()
    return val in _TRUTHY


def _resolve_threshold(
    caller: float | None,
    *,
    user_id: str | None = None,
) -> float:
    """Pick the cosine threshold: caller → user settings → default.

    MT-116: ``user_id`` was missing, so the per-tenant
    ``dedup_cosine_threshold`` override never reached the matcher and
    every tenant defaulted to ``_DEFAULT_COSINE``.
    """
    if caller is not None:
        return float(caller)
    try:
        from core.settings_store import load_user_settings  # local import.

        settings = load_user_settings(user_id) if user_id else load_user_settings()
        raw = settings.get("dedup_cosine_threshold")
        if raw is not None:
            return float(raw)
    except Exception:  # pragma: no cover — settings store optional.
        logger.debug("Could not read dedup_cosine_threshold", exc_info=True)
    return _DEFAULT_COSINE


# --------------------------------------------------------------------------- #
# Text composition                                                            #
# --------------------------------------------------------------------------- #


def _text_for_embedding(row: dict[str, Any]) -> str:
    """Compose the string we embed.

    Kept short and stable: title + company + location + first 2000 chars of
    description. This mirrors the dedup-hash surface (title/company/location)
    while letting the JD body nudge near-duplicates apart when the metadata
    lines match verbatim across sources.

    Short-circuit: when the combined informative text (all four fields,
    stripped) is under :data:`_MIN_INFORMATIVE_CHARS`, returns ``""``. Degenerate
    rows — common for RSS sources without company/location and a one-line JD —
    produce near-identical embeddings for unrelated titles, so the caller is
    expected to bail out instead of emitting a false positive (bug B#4).
    """
    title = (row.get("role_title") or "").strip()
    company = (row.get("company_title") or "").strip()
    location = (row.get("role_location") or "").strip()
    desc = (row.get("role_description") or "")[:_DESC_CAP].strip()
    combined_len = len(title) + len(company) + len(location) + len(desc)
    if combined_len < _MIN_INFORMATIVE_CHARS:
        return ""
    return "\n".join([title, company, location, desc])


def _content_sha(text: str) -> str:
    """SHA256 of the embedded text — stored alongside the vector."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- #
# Public API                                                                  #
# --------------------------------------------------------------------------- #


async def semantic_lookup(
    raw_row: dict[str, Any],
    *,
    min_cosine: float | None = None,
    embedder: Embedder | None = None,
    exclude_job_id: int | None = None,
    user_id: str | None = None,
) -> SemanticMatch | None:
    """Return a :class:`SemanticMatch` when an existing row clears the
    similarity threshold; ``None`` otherwise.

    Called by ``flows/ingest.py`` after ``dedup_hash`` misses and before the
    prefilter. Early-returns ``None`` when the feature flag is off so the
    ingest path pays no cost when disabled.

    Args:
        raw_row: Normalized ingest dict. Must carry at least ``role_title``
            / ``company_title`` / ``role_location`` / ``role_description``.
        min_cosine: Optional per-call override. Falls through to
            ``user_settings.dedup_cosine_threshold`` → ``0.95``.
        embedder: Optional injected embedder — primarily for tests. Default
            uses :func:`core.semantic.embedder.get_embedder`.
        exclude_job_id: When re-embedding an existing row (future backfill
            paths), pass the row's own ``id`` so the NN query can't return it
            as its own neighbour. Forwarded verbatim to
            :func:`core.semantic.store.nearest_neighbor` (bug B#3).
        user_id: MT-116: owner of the ingest run. Routes the threshold
            lookup to the tenant's ``user_settings`` row so a paid user's
            tightened / loosened override actually fires.
    """
    if not is_enabled():
        return None

    threshold = _resolve_threshold(min_cosine, user_id=user_id)
    emb_inst = embedder or get_embedder()
    text_ = _text_for_embedding(raw_row)
    if not text_:
        # Nothing meaningful to embed — skip; ingest falls through to prefilter.
        # ``_text_for_embedding`` already returns "" for degenerate rows (B#4).
        return None

    try:
        vec = await emb_inst.embed(text_)
    except Exception:
        logger.exception("Embedding call failed; skipping semantic lookup")
        return None

    try:
        hit = await nearest_neighbor(
            vec,
            min_cosine=threshold,
            exclude_job_id=exclude_job_id,
        )
    except Exception:
        logger.exception("pgvector NN search failed; skipping semantic lookup")
        return None
    if hit is None:
        return None

    source_id, cosine = hit
    # MT-553: thread ``user_id`` through so ``fetch_scored_axes`` doesn't
    # short-circuit to ``{}`` (MT-252's anti-leakage guard). Without
    # this every ingest-time near-duplicate re-scored from scratch and
    # the "tokens saved" telemetry stayed pinned at zero.
    axes = await fetch_scored_axes(source_id, user_id=user_id)
    if not axes:
        # Either the neighbour row vanished or no per-user score exists
        # (anonymous run / cross-tenant lookup). Fall through to scoring.
        logger.warning(
            "semantic_lookup: neighbour job_id=%s user_id=%s has no scored-axes row",
            source_id,
            user_id,
        )
        return None
    return SemanticMatch(
        source_job_id=source_id,
        cosine=cosine,
        model=emb_inst.model_name,
        scored_axes=axes,
    )


async def persist_embedding(
    job_id: int,
    raw_row: dict[str, Any],
    *,
    embedder: Embedder | None = None,
) -> None:
    """Embed ``raw_row`` and upsert the vector for ``job_id``.

    Called by ``flows/ingest.py`` after a fresh score lands. No-op when the
    feature flag is off — makes it safe to leave this in the flow even for
    users who haven't opted in. Safe to re-invoke: :func:`upsert_embedding`
    uses ``ON CONFLICT DO UPDATE``.

    Args:
        job_id: Primary key of the JobListing whose embedding we persist.
        raw_row: Same dict shape as :func:`semantic_lookup`.
        embedder: Optional injected embedder (tests).
    """
    if not is_enabled():
        return

    emb_inst = embedder or get_embedder()
    text_ = _text_for_embedding(raw_row)
    if not text_:
        # Degenerate row — same short-circuit as ``semantic_lookup`` (B#4).
        return
    try:
        vec = await emb_inst.embed(text_)
    except Exception:
        logger.exception("persist_embedding: embedding failed for job_id=%s", job_id)
        return

    try:
        await upsert_embedding(
            job_id=job_id,
            embedding=vec,
            model=emb_inst.model_name,
            content_sha=_content_sha(text_),
        )
    except Exception:
        logger.exception(
            "persist_embedding: upsert failed for job_id=%s",
            job_id,
        )


__all__ = [
    "SemanticMatch",
    "is_enabled",
    "persist_embedding",
    "semantic_lookup",
]
