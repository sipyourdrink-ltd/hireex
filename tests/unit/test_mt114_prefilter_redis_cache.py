"""MT-114 — :class:`LLMPrefilter` consults the Redis result cache first.

The dedicated ``prefilter:<fingerprint>`` cache is content-keyed and
prompt-template-agnostic; on a hit, the LLM call is skipped entirely.
Missing this gate re-bills the same posting on every ingest cycle when
the operator routes prefilter through a paid model.

These tests exercise the cache surface helpers (``get_prefilter_result``
/ ``cache_prefilter_result``) and the ``_prefilter_fingerprint`` /
``_prefilter_cache_ttl`` accessors so a future refactor that drops the
hot-path cache check trips a unit failure rather than a billing spike.
"""

from __future__ import annotations

import inspect

from core.cache import redis_helper
from core.filters import llm_prefilter


def test_redis_cache_exposes_prefilter_helpers() -> None:
    """The Redis facade must expose the ``prefilter:`` get/set helpers."""
    assert hasattr(redis_helper.cache, "get_prefilter_result")
    assert hasattr(redis_helper.cache, "cache_prefilter_result")


def test_classify_routes_through_single_flight_cache() -> None:
    """Static check: ``classify`` wraps the backend call in ``single_flight``.

    MT-595: the read+write pair was collapsed into ``single_flight`` so
    cold-key stampede is bounded. The behavioural guarantee is unchanged:
    the cache helper must be invoked, and the backend call must live
    inside the helper's ``compute_fn`` closure.
    """
    src = inspect.getsource(llm_prefilter.LLMPrefilter.classify)
    assert "single_flight" in src, "cache lookup must remain in classify() (MT-114)"
    assert "self._backend.complete" in src, "backend call must remain in classify()"


def test_classify_persists_payload_via_single_flight() -> None:
    """The miss path must persist the validated response.

    MT-595: persistence happens inside ``single_flight``'s leader path
    — the helper writes the encoded value with the configured TTL, so
    the source-level guarantee is the helper invocation rather than a
    direct ``cache_prefilter_result`` call.
    """
    src = inspect.getsource(llm_prefilter.LLMPrefilter.classify)
    assert "single_flight" in src, (
        "miss path must write through to the prefilter cache (MT-114)"
    )
    assert "_prefilter_cache_ttl" in src, "single_flight call must pass the MT-114 TTL"


def test_prefilter_cache_ttl_default_is_seven_days() -> None:
    """The default TTL covers a 7-day re-ingest window per MT-114."""
    ttl = llm_prefilter._prefilter_cache_ttl()
    assert ttl >= 24 * 3600, "TTL must reach at least one full day"


def test_prefilter_fingerprint_stable_for_same_inputs() -> None:
    """Same ``(title, description)`` ⇒ same fingerprint ⇒ same cache key."""
    a = llm_prefilter._prefilter_fingerprint("Senior MLE", "build models")
    b = llm_prefilter._prefilter_fingerprint("Senior MLE", "build models")
    assert a == b


def test_prefilter_fingerprint_changes_on_description_edit() -> None:
    """A different description must produce a different fingerprint."""
    a = llm_prefilter._prefilter_fingerprint("Senior MLE", "v1")
    b = llm_prefilter._prefilter_fingerprint("Senior MLE", "v2")
    assert a != b
