"""Per-user settings backed by the ``user_settings`` Postgres table (MT-50).

Replaces the single ``config/user_settings.json`` file that caused
every user to share one flat dict. Every authenticated read/write is now
keyed on ``users.id`` (UUID).

Public API:
    load_user_settings(user_id)  → dict (SELECT + _DEFAULTS fallback)
    save_user_settings(user_id, data) → None  (UPSERT)

Background callers that have no authenticated user (supervisor, daemon
flows, legacy adapter code) may still call ``load_user_settings(None)``
— this returns ``_DEFAULTS`` and logs a warning. Over time those call
sites should be threaded a real user_id.

``_DEFAULTS`` remains the authoritative schema for column defaults.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import text

log = logging.getLogger(__name__)

_DEFAULTS: dict[str, Any] = {
    "backend": "openrouter",
    "model_default": "inclusionai/ling-2.6-flash:free",
    "model_fallback": "openai/gpt-oss-120b:free",
    "base_url": "https://openrouter.ai/api/v1",
    "prefilter_model": None,
    "openrouter_api_key": None,
    "tavily_api_key": None,
    # Local models (Ollama). ``backend = "ollama"`` selects them; see
    # ``core.llm.local``. ``None`` base URL = the install's default.
    "llm_local_base_url": None,
    "llm_local_model": None,
    # Every source is off until the user turns it on, at first run or in
    # settings (compliance verdict 187): a fresh install fetches nothing.
    "source_enabled": {
        "greenhouse": False,
        "lever": False,
        "ashby": False,
        "remoteok": False,
    },
    "dedup_cosine_threshold": None,
    "dedup_similar_threshold": None,
    "archetype": None,
    "skipped_onboarding": False,
}

_DB_COLUMNS = (
    "archetype",
    "skipped_onboarding",
    "backend",
    "model_default",
    "model_fallback",
    "base_url",
    "prefilter_model",
    "source_enabled",
    "dedup_cosine_threshold",
    "dedup_similar_threshold",
    "openrouter_api_key",
    "tavily_api_key",
    "llm_local_base_url",
    "llm_local_model",
)


def load_user_settings(user_id: UUID | None = None) -> dict[str, Any]:
    """Return this user's settings merged over ``_DEFAULTS``.

    When ``user_id`` is ``None`` (background / daemon callers that have
    not yet been threaded a real user identity), the function returns a
    pure copy of ``_DEFAULTS`` and logs a warning. Authenticated routes
    must always pass ``current_user.id``.

    Args:
        user_id: The ``users.id`` UUID of the actor, or ``None`` for
            legacy background callers.

    Returns:
        Merged settings dict (defaults ← DB row).
    """
    if user_id is None:
        log.warning(
            "load_user_settings called without user_id — returning defaults. "
            "Thread a real user_id through this call site (MT-50).",
        )
        return dict(_DEFAULTS)

    # MT-700-followup: callers thread either a UUID (the modern code
    # path) or an email-shaped string (the typer __main__.py CLI's
    # ``--user-id admin@example.com`` shape). asyncpg infers Python
    # strings as VARCHAR, which Postgres refuses to compare against the
    # UUID column ("operator does not exist: uuid = character varying"
    # on prod 2026-04-29). Resolve email → UUID inline so both shapes
    # land here as a real UUID.
    from uuid import UUID as _UUID

    from core.db.engine import get_session  # avoid circular import at module load

    async def _resolve_uid() -> _UUID | None:
        if isinstance(user_id, _UUID):
            return user_id
        candidate = str(user_id)
        try:
            return _UUID(candidate)
        except (ValueError, TypeError):
            pass
        if "@" not in candidate:
            return None
        async with get_session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT id FROM users WHERE lower(email) = lower(:e)",
                    ).bindparams(e=candidate),
                )
            ).fetchone()
        return row[0] if row is not None else None

    async def _fetch() -> dict[str, Any]:
        resolved = await _resolve_uid()
        if resolved is None:
            return dict(_DEFAULTS)
        async with get_session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT archetype, skipped_onboarding, backend, "
                        "       model_default, model_fallback, base_url, "
                        "       prefilter_model, source_enabled, "
                        "       dedup_cosine_threshold, dedup_similar_threshold, "
                        "       openrouter_api_key, tavily_api_key, "
                        "       llm_local_base_url, llm_local_model "
                        "  FROM user_settings "
                        " WHERE user_id = :uid",
                    ).bindparams(uid=resolved),
                )
            ).fetchone()
        if row is None:
            return dict(_DEFAULTS)
        mapping = dict(zip(_DB_COLUMNS, row, strict=False))
        if mapping.get("source_enabled") is None:
            mapping["source_enabled"] = dict(
                _DEFAULTS["source_enabled"],  # type: ignore[arg-type]
            )
        # Overlay non-None DB values over defaults so callers always get
        # a complete dict with all keys from _DEFAULTS.
        merged = dict(_DEFAULTS)
        for k, v in mapping.items():
            if v is not None:
                merged[k] = v
        return merged

    return _run_async(_fetch)


def save_user_settings(user_id: UUID, data: dict[str, Any]) -> None:
    """UPSERT ``data`` into the user's settings row.

    Args:
        user_id: The ``users.id`` UUID of the authenticated actor.
        data: Settings dict to persist (partial updates are fine;
            unknown keys are silently ignored).
    """
    from core.db.engine import get_session  # avoid circular import

    source_enabled = data.get("source_enabled")
    if source_enabled is not None and not isinstance(source_enabled, str):
        source_enabled = json.dumps(source_enabled)

    # MT-146: bind ``skipped_onboarding`` as None when the caller did not
    # explicitly include it. A first save inserts FALSE (the column is NOT
    # NULL); an update keeps the stored value. Combined with the COALESCE-everywhere SET
    # list below, an absent key preserves the prior value; ``True`` /
    # ``False`` only flow through when the caller meant it. The previous
    # ``bool(data.get("skipped_onboarding", False))`` swallowed every
    # partial save into ``False``, silently un-skipping the user.
    raw_skip = data.get("skipped_onboarding")
    skipped_onboarding: bool | None
    skipped_onboarding = None if raw_skip is None else bool(raw_skip)

    params: dict[str, Any] = {
        "user_id": user_id,
        "archetype": data.get("archetype"),
        "skipped_onboarding": skipped_onboarding,
        "backend": data.get("backend"),
        "model_default": data.get("model_default"),
        "model_fallback": data.get("model_fallback"),
        "base_url": data.get("base_url"),
        "prefilter_model": data.get("prefilter_model"),
        "source_enabled": source_enabled,
        "dedup_cosine_threshold": data.get("dedup_cosine_threshold"),
        "dedup_similar_threshold": data.get("dedup_similar_threshold"),
        "openrouter_api_key": data.get("openrouter_api_key"),
        "tavily_api_key": data.get("tavily_api_key"),
        "llm_local_base_url": data.get("llm_local_base_url"),
        "llm_local_model": data.get("llm_local_model"),
    }

    async def _save() -> None:
        async with get_session() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO user_settings (
                        user_id, archetype, skipped_onboarding, backend,
                        model_default, model_fallback, base_url, prefilter_model,
                        source_enabled, dedup_cosine_threshold,
                        dedup_similar_threshold, openrouter_api_key,
                        tavily_api_key, llm_local_base_url, llm_local_model,
                        updated_at
                    ) VALUES (
                        :user_id, :archetype, COALESCE(:skipped_onboarding, FALSE),
                        :backend,
                        :model_default, :model_fallback, :base_url, :prefilter_model,
                        CAST(:source_enabled AS jsonb), :dedup_cosine_threshold,
                        :dedup_similar_threshold, NULLIF(:openrouter_api_key, ''),
                        NULLIF(:tavily_api_key, ''), :llm_local_base_url,
                        :llm_local_model, now()
                    )
                    ON CONFLICT (user_id) DO UPDATE SET
                        archetype               = COALESCE(EXCLUDED.archetype,
                                                           user_settings.archetype),
                        skipped_onboarding      = COALESCE(:skipped_onboarding,
                                                           user_settings.skipped_onboarding),
                        backend                 = COALESCE(EXCLUDED.backend,
                                                           user_settings.backend),
                        model_default           = COALESCE(EXCLUDED.model_default,
                                                           user_settings.model_default),
                        model_fallback          = COALESCE(EXCLUDED.model_fallback,
                                                           user_settings.model_fallback),
                        base_url                = COALESCE(EXCLUDED.base_url,
                                                           user_settings.base_url),
                        prefilter_model         = COALESCE(EXCLUDED.prefilter_model,
                                                           user_settings.prefilter_model),
                        source_enabled          = COALESCE(EXCLUDED.source_enabled,
                                                           user_settings.source_enabled),
                        dedup_cosine_threshold  = COALESCE(EXCLUDED.dedup_cosine_threshold,
                                                           user_settings.dedup_cosine_threshold),
                        dedup_similar_threshold = COALESCE(EXCLUDED.dedup_similar_threshold,
                                                           user_settings.dedup_similar_threshold),
                        openrouter_api_key      = CASE
                                                    WHEN :openrouter_api_key = '' THEN NULL
                                                    ELSE COALESCE(EXCLUDED.openrouter_api_key,
                                                                  user_settings.openrouter_api_key)
                                                  END,
                        tavily_api_key          = CASE
                                                    WHEN :tavily_api_key = '' THEN NULL
                                                    ELSE COALESCE(EXCLUDED.tavily_api_key,
                                                                  user_settings.tavily_api_key)
                                                  END,
                        llm_local_base_url      = COALESCE(EXCLUDED.llm_local_base_url,
                                                           user_settings.llm_local_base_url),
                        llm_local_model         = COALESCE(EXCLUDED.llm_local_model,
                                                           user_settings.llm_local_model),
                        updated_at              = now()
                    """,
                ),
                params,
            )

    _run_async(_save)


async def require_user_llm_key(session: Any, user_id: UUID | str) -> None:
    """Raise :class:`UserApiKeyMissingError` unless the user has a model provider.

    LLM features run on the caller's own OpenRouter key or on the caller's
    own local model (``backend = "ollama"`` with a model chosen). Routes
    call this before queueing background LLM work so the client gets an
    immediate, actionable error instead of a silent background failure.

    Args:
        session: Active async DB session.
        user_id: ``users.id`` of the caller.

    Raises:
        UserApiKeyMissingError: AI features are off for this user (no key,
            mode ``none``, or local mode without a chosen model).
    """
    from core.llm.errors import UserApiKeyMissingError
    from core.llm.local import MODE_LOCAL, MODE_OWN_KEY, llm_mode

    row = (
        await session.execute(
            text(
                "SELECT openrouter_api_key, backend, llm_local_model "
                "  FROM user_settings WHERE user_id = :uid",
            ).bindparams(uid=user_id if isinstance(user_id, UUID) else UUID(str(user_id))),
        )
    ).first()
    if row is None:
        raise UserApiKeyMissingError(user_id)
    mode = llm_mode({"openrouter_api_key": row[0], "backend": row[1]})
    if mode == MODE_LOCAL:
        if not (row[2] or "").strip():
            raise UserApiKeyMissingError(user_id, local_model_missing=True)
        return
    if mode != MODE_OWN_KEY:
        raise UserApiKeyMissingError(user_id)


def _run_async(coro_fn) -> Any:
    """Run an async coroutine from sync context, handling running event loops.

    When called from within an already-running event loop (e.g. inside a
    FastAPI request handler), spins up a new event loop in a thread pool
    worker to avoid "event loop already running" errors.
    """
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = None

    if loop is not None and loop.is_running():
        # We're inside an async context (FastAPI, pytest-asyncio, etc.).
        # Spawn the coroutine in a fresh thread with its own event loop.
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(asyncio.run, coro_fn())
            return future.result()

    if loop is not None and not loop.is_closed():
        return loop.run_until_complete(coro_fn())

    return asyncio.run(coro_fn())
