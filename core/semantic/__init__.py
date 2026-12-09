"""Semantic dedup + score-reuse package.

Public surface used by ``flows/ingest.py`` (T-413) and
``api/routes/jobs.py`` (T-414). See the ticket
``dev/tickets/open/2026-04-22-semantic-dedup-and-score-reuse.md`` for the
end-to-end design.
"""

from core.semantic.dedup import (
    SemanticMatch,
    is_enabled,
    persist_embedding,
    semantic_lookup,
)
from core.semantic.embedder import Embedder, get_embedder
from core.semantic.stats import (
    get_stats,
    get_stats_from_db,
    record_hit,
    record_miss,
)

__all__ = [
    "Embedder",
    "SemanticMatch",
    "get_embedder",
    "get_stats",
    "get_stats_from_db",
    "is_enabled",
    "persist_embedding",
    "record_hit",
    "record_miss",
    "semantic_lookup",
]
