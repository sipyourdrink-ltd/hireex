"""MT-128 — LLM cache key includes response-schema hash.

Adding an axis to ``JobScore`` flips the schema hash, which flips the
key, which short-circuits a cached body produced under the old shape
to a paid call exactly once (instead of retry-burning paid cost on a
cached body that no longer parses).
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from core.llm.backends.openrouter import _build_cache_key, _schema_hash


class _SchemaV1(BaseModel):
    """Two-axis baseline."""

    a: int
    b: int


class _SchemaV2(BaseModel):
    """Three-axis variant — should hash differently from V1."""

    a: int
    b: int
    c: int


class _SchemaV3(BaseModel):
    """Different bound on ``a`` — schema dict differs from V1."""

    a: int = Field(ge=0, le=100)
    b: int


def test_cache_key_changes_when_schema_grows() -> None:
    """Adding an axis must invalidate the legacy key."""
    k1 = _build_cache_key("model", "prompt", _SchemaV1)
    k2 = _build_cache_key("model", "prompt", _SchemaV2)
    assert k1 != k2


def test_cache_key_changes_when_axis_constraint_changes() -> None:
    """Re-bounding an axis must also invalidate."""
    k1 = _build_cache_key("model", "prompt", _SchemaV1)
    k3 = _build_cache_key("model", "prompt", _SchemaV3)
    assert k1 != k3


def test_cache_key_idempotent_for_same_inputs() -> None:
    """Same inputs ⇒ same key (the cache hits)."""
    k1 = _build_cache_key("model", "prompt", _SchemaV1)
    k2 = _build_cache_key("model", "prompt", _SchemaV1)
    assert k1 == k2


def test_cache_key_changes_with_temperature() -> None:
    """Temperature is part of the request shape — fold it in."""
    base = _build_cache_key("m", "p", _SchemaV1, temperature=0.1)
    other = _build_cache_key("m", "p", _SchemaV1, temperature=0.7)
    assert base != other


def test_cache_key_changes_with_response_format() -> None:
    """``response_format`` is part of the request shape — fold it in."""
    base = _build_cache_key("m", "p", _SchemaV1, response_format="json_object")
    other = _build_cache_key("m", "p", _SchemaV1, response_format="text")
    assert base != other


def test_schema_hash_is_eight_hex_chars() -> None:
    """Hash width matches the documented ``[:8]`` truncation."""
    h = _schema_hash(_SchemaV1)
    assert len(h) == 8
    assert all(c in "0123456789abcdef" for c in h)
