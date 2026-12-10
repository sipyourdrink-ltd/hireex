"""Optional semantic duplicate matching with an explicit, honest outcome.

Exact identity belongs to :func:`domain.jobs.dedup_key` and never needs a model.
This module only describes what an *injected* embedder could additionally say
about two distinct canonical postings: they are the same job, they are merely
similar, or the matcher is not configured. Nothing here fabricates an embedding,
and the similarity floor is the same 0.97 the database enforces when a duplicate
link is persisted.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from domain.jobs import JobPosting

MIN_DUPLICATE_SIMILARITY = 0.97
MAX_DUPLICATE_SIMILARITY = 1.0

SemanticOutcomeKind = Literal[
    "not_configured",
    "not_linked",
    "below_threshold",
    "duplicate",
    "unavailable",
]


class Embedder(Protocol):
    """A caller-supplied embedding boundary; never constructed here."""

    async def embed(self, posting: JobPosting) -> Sequence[float]: ...


@dataclass(frozen=True, slots=True)
class SemanticOutcome:
    """What the optional matcher concluded for one accepted posting."""

    outcome: SemanticOutcomeKind
    similarity: float | None = None
    posting_id: UUID | None = None


def validate_embedding(values: Sequence[float]) -> tuple[float, ...]:
    """Return a usable vector or raise before it can poison a run.

    Empty, non-numeric, non-finite and zero-norm vectors are rejected here so
    every stored vector has a meaningful direction.
    """

    if isinstance(values, (str, bytes)):
        raise ValueError("embedding must be a sequence of numbers")
    vector = tuple(values)
    if not vector:
        raise ValueError("embeddings must not be empty")
    square = 0.0
    for value in vector:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("embedding values must be numbers")
        if not math.isfinite(value):
            raise ValueError("embedding values must be finite")
        square += value * value
    if not math.isfinite(square):
        raise ValueError("embedding squared norm must be finite")
    if square == 0.0:
        raise ValueError("embeddings must not be zero vectors")
    return vector


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity of two non-empty, finite, equal-length vectors."""

    if len(left) != len(right):
        raise ValueError("embeddings must have the same length")
    if not left:
        raise ValueError("embeddings must not be empty")
    dot = 0.0
    left_square = 0.0
    right_square = 0.0
    for a, b in zip(left, right, strict=True):
        if not math.isfinite(a) or not math.isfinite(b):
            raise ValueError("embeddings must contain finite numbers")
        dot += a * b
        left_square += a * a
        right_square += b * b
    if not math.isfinite(left_square) or not math.isfinite(right_square):
        raise ValueError("embedding squared norm must be finite")
    if left_square == 0.0 or right_square == 0.0:
        raise ValueError("embeddings must not be zero vectors")
    if not math.isfinite(dot):
        raise ValueError("similarity must be finite")
    raw = dot / (math.sqrt(left_square) * math.sqrt(right_square))
    if not math.isfinite(raw):
        raise ValueError("similarity must be finite")
    return max(-1.0, min(1.0, raw))


@dataclass(frozen=True, slots=True)
class SemanticMatcher:
    """An injected embedder plus the hard 0.97 duplicate floor."""

    embedder: Embedder
    threshold: float = MIN_DUPLICATE_SIMILARITY

    def __post_init__(self) -> None:
        threshold = self.threshold
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
            raise ValueError("semantic threshold must be a number")
        if not math.isfinite(threshold):
            raise ValueError("semantic threshold must be finite")
        if not (MIN_DUPLICATE_SIMILARITY <= threshold <= MAX_DUPLICATE_SIMILARITY):
            raise ValueError(
                f"semantic threshold must be between {MIN_DUPLICATE_SIMILARITY} "
                f"and {MAX_DUPLICATE_SIMILARITY}"
            )

    async def embed(self, posting: JobPosting) -> tuple[float, ...]:
        return validate_embedding(await self.embedder.embed(posting))
