"""Embedder implementations for the semantic-dedup pipeline.

Two backends live behind a shared :class:`Embedder` protocol:

* :class:`FastEmbedEmbedder` (default) wraps ``fastembed.TextEmbedding`` with
  the ``BAAI/bge-small-en-v1.5`` model — 384 dims, local weights, no API key.
* :class:`OpenAIEmbedder` (opt-in) hits ``POST /v1/embeddings`` with
  ``text-embedding-3-small`` (1536 dims). Requires ``OPENAI_API_KEY``.

Selection happens through :func:`get_embedder`, which reads (in order):
``user_settings.embedder`` → env var ``HIREEX_EMBEDDER`` → default ``"local"``.

The model weights are **not** loaded at import time — ``FastEmbedEmbedder``
holds a cached :func:`_load_fastembed_model` handle that fires on the first
:meth:`embed` / :meth:`embed_batch` call. This keeps worker cold-start free
of IO and makes the adapter cheap to instantiate.

.. note::
    The v1 ``job_embeddings.embedding`` column is declared ``vector(384)``.
    Switching to :class:`OpenAIEmbedder` (1536 dims) requires a follow-up
    migration that widens the column; until that lands, selecting ``openai``
    as the embedder will raise :class:`RuntimeError` before any API call to
    keep mismatched vectors out of the store.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
import logging
import os
import threading
from typing import Protocol, runtime_checkable

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

logger = logging.getLogger(__name__)


_LOCAL_MODEL_ID = "BAAI/bge-small-en-v1.5"
_LOCAL_MODEL_NAME = "bge-small-en-v1.5"
_LOCAL_DIM = 384

_OPENAI_MODEL_NAME = "text-embedding-3-small"
_OPENAI_DIM = 1536
_OPENAI_URL = "https://api.openai.com/v1/embeddings"

_SUPPORTED_COLUMN_DIM = 384  # matches migration 2026_04_22_0005.


@runtime_checkable
class Embedder(Protocol):
    """Common surface for every embedder backend.

    Attributes:
        model_name: Human-friendly identifier persisted in
            ``job_embeddings.model`` (e.g. ``"bge-small-en-v1.5"``).
        dim: Output vector dimensionality.
    """

    model_name: str
    dim: int

    async def embed(self, text: str) -> list[float]:
        """Return a single embedding for ``text``."""

    async def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        """Return embeddings for each entry in ``texts`` (order preserved)."""


# --------------------------------------------------------------------------- #
# FastEmbed (local, default)                                                  #
# --------------------------------------------------------------------------- #


_model_lock = threading.Lock()
_model_instance = None


def _load_fastembed_model():
    """Lazy-load the fastembed model once per process.

    ``TextEmbedding`` construction is ~1-3s and triggers a one-off weight
    download on first run via HuggingFace ``snapshot_download``, which
    internally spawns a ``tqdm.thread_map``. When multiple ingest workers
    race on the first call, concurrent ``tqdm`` instances collide on the
    class-level ``_lock`` attribute and crash with
    ``AttributeError: type object 'tqdm' has no attribute '_lock'``.

    Double-checked ``threading.Lock`` serializes that cold-start path so
    only one thread actually downloads + constructs the model; subsequent
    callers hit the fast ``is not None`` path without acquiring the lock.
    """
    global _model_instance
    if _model_instance is not None:
        return _model_instance
    with _model_lock:
        if _model_instance is None:
            # Re-initialize tqdm's class-level lock defensively before the
            # nested thread_map fires — prior concurrent calls may have
            # cleared the attribute during a race.
            try:
                import tqdm as _tqdm  # local import; avoids import-time dep.

                _tqdm.tqdm.set_lock(threading.RLock())
            except Exception:
                logger.debug("Could not pre-init tqdm lock", exc_info=True)
            from fastembed import TextEmbedding

            logger.info("Loading fastembed model %s (first call)", _LOCAL_MODEL_ID)
            _model_instance = TextEmbedding(model_name=_LOCAL_MODEL_ID)
    return _model_instance


def _fastembed_sync(texts: Sequence[str]) -> list[list[float]]:
    """Run the synchronous fastembed generator and collect the output."""
    model = _load_fastembed_model()
    # ``embed`` yields numpy arrays; convert to plain ``list[float]`` so
    # asyncpg / pgvector can adapt them without a numpy dependency downstream.
    return [vec.tolist() for vec in model.embed(list(texts))]


class FastEmbedEmbedder:
    """Local BGE-small embedder. No network, no API key."""

    model_name = _LOCAL_MODEL_NAME
    dim = _LOCAL_DIM

    async def embed(self, text: str) -> list[float]:
        vecs = await self.embed_batch([text])
        return vecs[0]

    async def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        # fastembed is synchronous; offload to a worker thread so we don't
        # block the event loop while ONNX runs.
        return await asyncio.to_thread(_fastembed_sync, texts)


# --------------------------------------------------------------------------- #
# OpenAI (remote, optional)                                                   #
# --------------------------------------------------------------------------- #


class OpenAIEmbedder:
    """OpenAI ``text-embedding-3-small`` embedder (1536 dims).

    Requires ``OPENAI_API_KEY``. Raises :class:`RuntimeError` on construction
    if the key is missing or the current ``job_embeddings`` schema cannot
    store 1536-dim vectors (see module docstring for migration note).
    """

    model_name = _OPENAI_MODEL_NAME
    dim = _OPENAI_DIM

    def __init__(self, *, api_key: str | None = None, timeout: float = 30.0) -> None:
        # MT-17: read the OpenAI key via the typed ``LLMSettings.openai_api_key``
        # surface (which honours both the bare ``OPENAI_API_KEY`` and the
        # prefixed ``HIREEX_LLM__OPENAI_API_KEY`` env vars). Constructed on
        # demand so this module stays import-cheap for fastembed-only paths.
        if not api_key:
            # Review round 2: the installation-wide OpenAI key is for opted-in
            # CLI/evaluation commands only, never for user-facing embeddings.
            from core.llm.operator_key import (
                OperatorKeyNotAllowedError,
                operator_key_allowed,
            )

            if not operator_key_allowed():
                raise OperatorKeyNotAllowedError("The OpenAI embedder")
            from core.config import LLMSettings

            api_key = LLMSettings().openai_api_key or None
        key = api_key
        if not key:
            raise RuntimeError(
                "OpenAIEmbedder selected but OPENAI_API_KEY is not set",
            )
        if self.dim != _SUPPORTED_COLUMN_DIM:
            raise RuntimeError(
                f"OpenAIEmbedder emits {self.dim}-dim vectors but the "
                f"job_embeddings.embedding column is vector({_SUPPORTED_COLUMN_DIM}). "
                "Widen the column with a follow-up migration before switching.",
            )
        self._api_key = key
        self._timeout = timeout

    async def embed(self, text: str) -> list[float]:
        vecs = await self.embed_batch([text])
        return vecs[0]

    async def embed_batch(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        payload = {"model": self.model_name, "input": list(texts)}
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        def _is_retryable_status(exc: BaseException) -> bool:
            # Retry on 429 (rate limit) and 5xx (server error) only.
            if isinstance(exc, httpx.HTTPStatusError):
                status = exc.response.status_code
                return status == 429 or 500 <= status < 600
            return False

        async with httpx.AsyncClient(timeout=self._timeout) as client:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(3),
                wait=wait_exponential(multiplier=1, min=2, max=10),
                retry=(
                    retry_if_exception_type(httpx.TransportError)
                    | retry_if_exception(_is_retryable_status)
                ),
                reraise=True,
            ):
                with attempt:
                    resp = await client.post(_OPENAI_URL, json=payload, headers=headers)
                    resp.raise_for_status()
                    data = resp.json()
        # API returns items in the same order as ``input``; sort defensively.
        try:
            items = sorted(data["data"], key=lambda row: row["index"])
            return [row["embedding"] for row in items]
        except (KeyError, TypeError) as exc:
            raise RuntimeError(
                f"OpenAI embeddings response malformed (keys={list(data) if isinstance(data, dict) else type(data).__name__}): {exc}",
            ) from exc


# --------------------------------------------------------------------------- #
# Factory                                                                     #
# --------------------------------------------------------------------------- #


def _resolve_embedder_name() -> str:
    """Pick the embedder backend: user_settings → env → ``"local"``."""
    try:
        from core.settings_store import load_user_settings  # local import.

        settings = load_user_settings()
        choice = settings.get("embedder")
        if isinstance(choice, str) and choice.strip():
            return choice.strip().lower()
    except Exception:  # pragma: no cover — settings store optional in tests.
        logger.debug("Could not read user_settings.embedder", exc_info=True)
    env_choice = os.environ.get("HIREEX_EMBEDDER", "").strip().lower()
    if env_choice:
        return env_choice
    return "local"


def get_embedder(name: str | None = None) -> Embedder:
    """Return a ready-to-use :class:`Embedder` instance.

    Args:
        name: Explicit backend id. One of ``"local"`` / ``"fastembed"`` or
            ``"openai"``. When ``None`` (default), falls back to
            ``user_settings.embedder`` → env ``HIREEX_EMBEDDER`` → ``"local"``.

    Raises:
        RuntimeError: When ``name`` is ``"openai"`` and the key / schema
            precondition is not met. See :class:`OpenAIEmbedder`.
        ValueError: For unrecognised backend names.
    """
    choice = (name or _resolve_embedder_name()).lower()
    if choice in ("local", "fastembed", "bge", "bge-small"):
        return FastEmbedEmbedder()
    if choice in ("openai", "openai-small", "text-embedding-3-small"):
        from core.llm.operator_key import operator_key_allowed

        if not operator_key_allowed():
            # The OpenAI embedder runs on an installation-wide key; outside
            # an opted-in CLI command the local model is used instead, so
            # profile text never leaves the machine on an operator key.
            logger.warning(
                "embedder.openai_needs_cli_opt_in — using the local embedder",
            )
            return FastEmbedEmbedder()
        return OpenAIEmbedder()
    raise ValueError(f"Unknown embedder backend: {choice!r}")


__all__ = [
    "Embedder",
    "FastEmbedEmbedder",
    "OpenAIEmbedder",
    "get_embedder",
]
