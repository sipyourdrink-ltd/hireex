"""Job filtering components for HireEx.

Provides LLM-based pre-filtering and cheap deterministic stoplist/fuzz gates
applied before any LLM call. See ADR-013.
"""

from core.filters.fuzz import DEFAULT_THRESHOLD, is_query_relevant
from core.filters.stoplists import Stoplists

__all__ = ["DEFAULT_THRESHOLD", "Stoplists", "is_query_relevant"]
