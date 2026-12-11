"""Operator and admin console service layer.

Enforces all product invariants:
- No admin tool ever reads or calls a user's AI key, search key, or any other
  keyed service.
- Admin responses return counts, statuses, sanitized errors, and timestamps
  only — never CV text, user notes, scores, or API keys.
- Every admin mutation writes an append-only ``admin_audit`` row (who, what,
  when) without ever logging secrets.
- The last active administrator cannot be demoted, deactivated, or deleted.
- Lite mode exposes only Section 1 (operator model check) and Section 2
  (background jobs).
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import time
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from core.admin.audit import write_audit
from core.admin.operator_models import (
    BackgroundJobControl,
    DiscoveryControlState,
    DiscoverySourceFailure,
    OperatorInvite,
    OperatorModelConfig,
    UserAdminState,
)
from core.alerts.mailer import MailTransport, OperatorMailConfig, send_operator_mail
from core.config import get_settings
from core.db.models import User
from core.discovery.models import (
    AttemptPhase,
    DiscoveryAttempt,
    DiscoveryAttemptEvent,
    DiscoverySchedule,
    EventLevel,
    TriggerKind,
)
from core.discovery.periodic import (
    _SCHEDULE_TABLE,
    TASK_METADATA,
    lite_mode_enabled,
    load_periodic_tasks,
    run_periodic_task,
)
from core.discovery.service import append_event, enqueue_attempt
from core.llm.local import (
    default_local_base_url,
    ollama_chat_body,
    ollama_chat_url,
    pin_model_target,
)
from core.posting_fields.model_client import (
    InvalidModelBaseUrlError,
    validate_model_base_url,
)
from core.settings.personalization import user_files_root
from core.settings_store import load_user_settings
from sqlalchemy import asc, desc, func, select, text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CHECK_PROMPT = "Reply with the single word OK."
_SENSITIVE_AUDIT_KEYS = frozenset(
    {"api_key", "key", "secret", "token", "password", "openrouter_api_key", "tavily_api_key"}
)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
OperatorModelCaller = Callable[
    [str, str, str, str | None, str],
    Awaitable[tuple[bool, str | None, str]],
]
JobRunner = Callable[[SessionFactory, str], Awaitable[int | None]]


class LastAdminGuardError(ValueError):
    """Raised when an action would remove or disable the last active admin."""


class OperatorKeyPolicyError(PermissionError):
    """Raised when an admin tries to trigger work that would spend a user's key."""


class OperatorInviteError(ValueError):
    """Raised when an invite token is expired, withdrawn, or does not match."""

    def __init__(self, message: str, *, code: str = "invalid") -> None:
        super().__init__(message)
        self.code = code


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _is_postgres(session: AsyncSession) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


def _uid_param(session: AsyncSession, uid: UUID) -> Any:
    return uid if _is_postgres(session) else uid.hex


def _is_missing_table_error(exc: Exception) -> bool:
    if not isinstance(exc, (OperationalError, ProgrammingError)):
        return False
    orig = getattr(exc, "orig", exc)
    pgcode = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if pgcode == "42P01":
        return True
    msg = f"{exc} {orig}".lower()
    return "no such table" in msg or "does not exist" in msg or "undefinedtable" in msg


def is_lite_mode() -> bool:
    """Return True when running as a single-user lite install."""
    if lite_mode_enabled():
        return True
    try:
        return bool(get_settings().auth.local_single_user)
    except Exception:
        return False


def _resolve_public_origin(explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip().rstrip("/")
    settings_origin = (get_settings().web.public_origin or "").strip()
    env_origin = os.environ.get("HIREEX_PUBLIC_ORIGIN", "").strip()
    if settings_origin and (
        settings_origin != "http://localhost:3000" or not env_origin
    ):
        return settings_origin.rstrip("/")
    return (env_origin or settings_origin or "http://localhost:3000").rstrip("/")


def _extract_host_only(raw_url: str) -> str:
    """Return host[:port] only, never credentials, path, or query string."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return ""
    try:
        parsed = urlsplit(cleaned)
        host = parsed.hostname or ""
    except ValueError:
        return ""
    if not host:
        return ""
    return f"{host}:{parsed.port}" if parsed.port is not None else host


def _sanitize_error_reason(raw: str | None, fallback: str = "Operation failed.") -> str:
    """Return a short, single-line sanitized error message with zero user content."""
    if not raw:
        return fallback
    line = raw.splitlines()[0].strip()
    # Redact anything looking like an API key or bearer token.
    line = re.sub(r"(sk-[a-zA-Z0-9_-]{6,}|tvly-[a-zA-Z0-9_-]{6,}|Bearer\s+\S+)", "[redacted]", line)
    if not line:
        return fallback
    return line[:220]


def _redact_audit_payload(payload: dict[str, Any] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in (payload or {}).items():
        if k.lower() in _SENSITIVE_AUDIT_KEYS:
            continue
        out[k] = v
    return out


async def record_operator_audit(
    session: AsyncSession,
    *,
    actor_user_id: UUID | str | None,
    actor_email: str | None,
    action: str,
    target: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    """Record an append-only audit row in ``admin_audit`` across Postgres and SQLite."""
    clean_payload = _redact_audit_payload(payload)
    actor_str = str(actor_user_id) if actor_user_id is not None else None
    email_str = actor_email or "<system>"

    if _is_postgres(session):
        await write_audit(
            session,
            actor_user_id=actor_str,
            actor_email=email_str,
            action=action,
            target=target,
            payload=clean_payload,
            required=True,
        )
        return

    try:
        await session.execute(
            text(
                "INSERT INTO admin_audit "
                "(actor_user_id, actor_email, action, target, payload, created_at) "
                "VALUES (:actor, :email, :action, :target, :payload, :ts)"
            ),
            {
                "actor": actor_str,
                "email": email_str,
                "action": action,
                "target": target,
                "payload": json.dumps(clean_payload),
                "ts": datetime.now(UTC).isoformat(),
            },
        )
    except Exception as exc:
        if not _is_missing_table_error(exc):
            raise


async def list_operator_audit(
    session: AsyncSession,
    *,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Return recent operator audit rows (who, what, target, when)."""
    try:
        rows = (
            await session.execute(
                text(
                    "SELECT id, actor_email, action, target, payload, created_at "
                    "FROM admin_audit ORDER BY id DESC LIMIT :lim"
                ),
                {"lim": limit},
            )
        ).all()
    except Exception as exc:
        if _is_missing_table_error(exc):
            return []
        raise
    out: list[dict[str, Any]] = []
    for row_id, email, action, target, raw_payload, created_at in rows:
        parsed_payload: dict[str, Any] = {}
        if isinstance(raw_payload, dict):
            parsed_payload = _redact_audit_payload(raw_payload)
        elif isinstance(raw_payload, str) and raw_payload.strip():
            try:
                loaded = json.loads(raw_payload)
                if isinstance(loaded, dict):
                    parsed_payload = _redact_audit_payload(loaded)
            except ValueError:
                parsed_payload = {}
        out.append(
            {
                "id": int(row_id),
                "actor_email": str(email or "<unknown>"),
                "action": str(action),
                "target": str(target) if target is not None else None,
                "payload": parsed_payload,
                "created_at": str(created_at),
            }
        )
    return out


# ---------------------------------------------------------------------------
# Section 1: Operator model check
# ---------------------------------------------------------------------------


async def _get_or_init_model_config(session: AsyncSession) -> OperatorModelConfig:
    cfg = await session.get(OperatorModelConfig, 1)
    if cfg is None:
        cfg = OperatorModelConfig(
            id=1,
            provider="local",
            base_url=default_local_base_url(),
            model="",
            updated_at=datetime.now(UTC),
        )
        session.add(cfg)
        await session.flush()
    return cfg


def _serialize_model_config(cfg: OperatorModelConfig) -> dict[str, Any]:
    host = _extract_host_only(cfg.base_url or default_local_base_url())
    if cfg.last_checked_at is None:
        status = "not_checked"
        message = (
            "No operator model check has been run yet."
            if cfg.model
            else "Choose a local model or enter an operator provider key to run a check."
        )
    elif cfg.last_check_ok:
        status = "ok"
        message = cfg.last_check_message or "The configured operator model responded normally."
    else:
        status = "needs_action"
        message = cfg.last_check_message or "The last operator model check failed."
    return {
        "provider": cfg.provider,
        "model": cfg.model,
        "host": host,
        "key_set": bool(cfg.api_key and cfg.api_key.strip()),
        "status": status,
        "last_checked_at": _ensure_utc(cfg.last_checked_at),
        "last_check_ok": cfg.last_check_ok,
        "last_check_latency_ms": cfg.last_check_latency_ms,
        "last_check_reply": cfg.last_check_reply,
        "last_check_message": message,
    }


async def get_operator_model_status(session: AsyncSession) -> dict[str, Any]:
    """Return operator model check configuration (host only, key_set bool, last result)."""
    cfg = await session.get(OperatorModelConfig, 1)
    if cfg is None:
        cfg = OperatorModelConfig(
            id=1,
            provider="local",
            base_url=default_local_base_url(),
            model="",
            updated_at=datetime.now(UTC),
        )
    return _serialize_model_config(cfg)


def _extract_reply_text(data: Any) -> str:
    if not isinstance(data, dict):
        return "OK"
    msg = data.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), str):
        return (msg["content"].strip() or "OK")[:300]
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            cmsg = first.get("message")
            if isinstance(cmsg, dict) and isinstance(cmsg.get("content"), str):
                return (cmsg["content"].strip() or "OK")[:300]
    return "OK"


async def _default_operator_model_caller(
    provider: str,
    base_url: str,
    model: str,
    api_key: str | None,
    prompt: str,
) -> tuple[bool, str | None, str]:
    """Send a single harmless prompt to the operator's model server."""
    if provider != "local" and (not api_key or not api_key.strip()):
        return (
            False,
            None,
            "Enter an operator API key before checking an external provider.",
        )

    timeout = httpx.Timeout(20.0, connect=5.0)
    try:
        public_only = provider != "local" or os.environ.get(
            "HIREEX_MULTI_USER_BLOCK_LOCAL_MODELS", ""
        ).strip().lower() in {"1", "true", "yes", "on"}
        endpoint = (
            ollama_chat_url(base_url)
            if provider == "local"
            else f"{base_url.rstrip('/')}/chat/completions"
        )
        target = await pin_model_target(endpoint, public_only=public_only)
        headers: dict[str, str] = {}
        if provider == "local":
            payload = ollama_chat_body(
                model,
                [{"role": "user", "content": prompt}],
                max_tokens=64,
            )
        else:
            headers["Authorization"] = f"Bearer {(api_key or '').strip()}"
            headers["Content-Type"] = "application/json"
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 64,
            }
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, trust_env=False
        ) as client:
            resp = await target.request(
                client, "POST", timeout=timeout, headers=headers, payload=payload
            )
    except (httpx.TimeoutException, TimeoutError):
        return (
            False,
            None,
            "The model server timed out before replying. Confirm it is running or choose a smaller model.",
        )
    except httpx.ConnectError:
        return (
            False,
            None,
            "Could not reach the model host. Check that the server is running and the address is correct.",
        )
    except Exception:
        return (
            False,
            None,
            "The model check failed due to a connection error. Confirm the host address and try again.",
        )

    if 300 <= resp.status_code < 400:
        return False, None, "The model server redirected the check. Use its final address."
    if resp.status_code in (401, 403):
        return (
            False,
            None,
            "The provider rejected the operator API key. Check the key and try again.",
        )
    if resp.status_code >= 400:
        return (
            False,
            None,
            f"The model server returned status {resp.status_code}. Check the model name and server logs.",
        )
    try:
        data = resp.json()
    except ValueError:
        return (
            False,
            None,
            "The model server returned an unreadable response. Check the endpoint URL and try again.",
        )
    return True, _extract_reply_text(data), "The operator model responded normally."


async def _invoke_model_check_safely(
    invoke: OperatorModelCaller,
    *,
    provider: str,
    safe_base: str,
    clean_model: str,
    effective_key: str | None,
    check_prompt: str,
) -> tuple[bool, str | None, str, int]:
    started = time.monotonic()
    try:
        ok, reply, message = await invoke(
            provider,
            safe_base,
            clean_model,
            effective_key,
            check_prompt,
        )
    except (httpx.TimeoutException, TimeoutError):
        ok, reply, message = (
            False,
            None,
            "The model server timed out before replying. "
            "Confirm it is running or choose a smaller model.",
        )
    except PermissionError:
        ok, reply, message = (
            False,
            None,
            "The provider rejected the operator API key. Check the key and try again.",
        )
    except Exception:
        ok, reply, message = (
            False,
            None,
            "The model check could not complete. "
            "Confirm the host address and model name, then try again.",
        )
    latency_ms = max(1, int((time.monotonic() - started) * 1000))
    return ok, reply, message, latency_ms


async def run_operator_model_check(
    session: AsyncSession,
    *,
    actor: User,
    provider: str,
    model: str,
    base_url: str | None = None,
    api_key: str | None = None,
    save_config: bool = False,
    prompt: str | None = None,
    caller: OperatorModelCaller | None = None,
) -> dict[str, Any]:
    """Run an operator-only model check. Never reads or uses any user's key."""
    if provider not in ("local", "openai_compatible"):
        raise ValueError("Provider must be 'local' or 'openai_compatible'.")

    clean_model = model.strip()
    if not clean_model:
        raise ValueError("Enter a model name before running the check.")

    cfg = await _get_or_init_model_config(session)
    effective_base = (
        (base_url or "").strip()
        or cfg.base_url
        or (
            default_local_base_url()
            if provider == "local"
            else "https://openrouter.ai/api/v1"
        )
    )
    try:
        safe_base = validate_model_base_url(
            effective_base,
            allow_private_local=(provider == "local"),
        )
    except InvalidModelBaseUrlError as exc:
        raise ValueError(str(exc)) from exc

    # Resolve key strictly from operator input or operator-saved config (never user_settings).
    entered_key = (api_key or "").strip() or None
    effective_key: str | None = (
        entered_key or (cfg.api_key.strip() if cfg.api_key else None)
        if provider == "openai_compatible"
        else None
    )

    ok, reply, message, latency_ms = await _invoke_model_check_safely(
        caller or _default_operator_model_caller,
        provider=provider,
        safe_base=safe_base,
        clean_model=clean_model,
        effective_key=effective_key,
        check_prompt=(prompt or "").strip() or DEFAULT_CHECK_PROMPT,
    )
    now = datetime.now(UTC)

    cfg.provider = provider
    cfg.base_url = safe_base
    cfg.model = clean_model
    # Keep entered key ONLY if operator explicitly asks to save it.
    if save_config:
        if provider == "local":
            cfg.api_key = None
        elif entered_key is not None:
            cfg.api_key = entered_key
    cfg.last_checked_at = now
    cfg.last_check_ok = ok
    cfg.last_check_latency_ms = latency_ms
    cfg.last_check_reply = reply[:500] if reply else None
    cfg.last_check_message = _sanitize_error_reason(message)
    cfg.updated_at = now

    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.model_check",
        target=_extract_host_only(safe_base),
        payload={
            "provider": provider,
            "host": _extract_host_only(safe_base),
            "model": clean_model,
            "ok": ok,
            "latency_ms": latency_ms,
            "save_config": save_config,
        },
    )
    await session.flush()

    serialized = _serialize_model_config(cfg)
    return {
        "ok": ok,
        "reply": reply,
        "latency_ms": latency_ms,
        "message": serialized["last_check_message"],
        "checked_at": now,
        "provider": serialized["provider"],
        "model": serialized["model"],
        "host": serialized["host"],
        "key_set": serialized["key_set"],
        "status": serialized["status"],
    }


# ---------------------------------------------------------------------------
# Section 2: Background jobs
# ---------------------------------------------------------------------------


def _all_job_descriptors() -> list[dict[str, Any]]:
    """Return every scheduled maintenance and discovery job descriptor."""
    items: list[dict[str, Any]] = []
    for task_id, (
        lease_id,
        period_seconds,
        _module_path,
        _attr,
        _uses_redis,
        scope,
    ) in _SCHEDULE_TABLE.items():
        meta = TASK_METADATA.get(
            task_id,
            {
                "purpose": "Runs scheduled background maintenance.",
                "uses_user_key": False,
            },
        )
        items.append(
            {
                "task_id": task_id,
                "lease_id": lease_id,
                "period_seconds": period_seconds,
                "scope": scope,
                "purpose": meta["purpose"],
                "uses_user_key": bool(meta["uses_user_key"]),
            }
        )
    # Include the per-user scheduled discovery/scoring job (which uses users' own keys).
    user_meta = TASK_METADATA["user_scheduled_discovery"]
    items.append(
        {
            "task_id": "user_scheduled_discovery",
            "lease_id": 8_741_202_601,
            "period_seconds": 60,
            "scope": "discovery",
            "purpose": user_meta["purpose"],
            "uses_user_key": True,
        }
    )
    return items


def _find_job_descriptor(task_id: str) -> dict[str, Any] | None:
    for item in _all_job_descriptors():
        if item["task_id"] == task_id:
            return item
    return None


async def _recent_job_runs(
    session: AsyncSession,
    task_id: str,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    try:
        rows = (
            await session.execute(
                text(
                    "SELECT started_at, finished_at, ok, rows_touched, error "
                    "FROM maintenance_runs "
                    "WHERE name = :name "
                    "ORDER BY started_at DESC LIMIT :lim"
                ),
                {"name": task_id, "lim": limit},
            )
        ).all()
    except Exception as exc:
        if _is_missing_table_error(exc):
            return []
        raise

    out: list[dict[str, Any]] = []
    for started_at, finished_at, ok, rows_touched, err in rows:
        st_dt = _parse_ts(started_at)
        fin_dt = _parse_ts(finished_at)
        duration_ms: int | None = None
        if st_dt is not None and fin_dt is not None:
            duration_ms = max(0, int((fin_dt - st_dt).total_seconds() * 1000))
        ok_bool = bool(ok) if ok is not None else True
        if ok_bool:
            touched = int(rows_touched or 0)
            msg = f"Completed normally ({touched} item(s) updated)."
        else:
            msg = _sanitize_error_reason(
                str(err) if err else None,
                fallback="Run ended with an error.",
            )
        out.append(
            {
                "started_at": st_dt,
                "finished_at": fin_dt,
                "ok": ok_bool,
                "duration_ms": duration_ms,
                "message": msg,
            }
        )
    return out


def _parse_ts(val: Any) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return _ensure_utc(val)
    if isinstance(val, str):
        try:
            return _ensure_utc(datetime.fromisoformat(val))
        except ValueError:
            return None
    return None


async def list_background_jobs(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Return every scheduled job with purpose, status, last/next run, and recent log."""
    ts = _ensure_utc(now) or datetime.now(UTC)
    controls_rows = (await session.execute(select(BackgroundJobControl))).scalars().all()
    controls = {c.task_id: c for c in controls_rows}

    result: list[dict[str, Any]] = []
    for desc_item in _all_job_descriptors():
        task_id = desc_item["task_id"]
        ctrl = controls.get(task_id)
        enabled = bool(ctrl.enabled) if ctrl is not None else True
        running = bool(ctrl is not None and ctrl.running_since is not None)
        recent = await _recent_job_runs(session, task_id, limit=5)

        last_run = recent[0] if recent else None
        last_run_at = last_run["started_at"] if last_run else None
        last_duration_ms = last_run["duration_ms"] if last_run else None
        if last_run is None:
            last_result = "never"
        elif last_run["ok"]:
            last_result = "ok"
        else:
            last_result = "failed"

        if not enabled:
            next_run_at = None
            next_run_label = "not scheduled"
            status = "disabled"
            explanation = "This job is disabled and will not run on schedule."
        elif running:
            next_run_at = None
            next_run_label = "running now"
            status = "running"
            explanation = "This job is running right now."
        elif last_result == "failed":
            next_run_at = (last_run_at or ts) + timedelta(
                seconds=desc_item["period_seconds"]
            )
            next_run_label = next_run_at.isoformat()
            status = "needs_action"
            explanation = (
                f"The last run failed: {last_run['message']}"
                if last_run
                else "The last run failed and needs attention."
            )
        else:
            next_run_at = (last_run_at or ts) + timedelta(
                seconds=desc_item["period_seconds"]
            )
            next_run_label = next_run_at.isoformat()
            status = "idle"
            explanation = (
                "This job is enabled and waiting for its next scheduled run."
                if last_run is None
                else "This job completed normally on its last run."
            )

        uses_user_key = bool(desc_item["uses_user_key"])
        result.append(
            {
                "task_id": task_id,
                "scope": desc_item["scope"],
                "purpose": desc_item["purpose"],
                "period_seconds": desc_item["period_seconds"],
                "enabled": enabled,
                "running": running,
                "uses_user_key": uses_user_key,
                "run_now_allowed": not uses_user_key,
                "run_now_blocked_reason": (
                    "Follows each user's own schedule because it may use a user's key."
                    if uses_user_key
                    else None
                ),
                "status": status,
                "status_explanation": explanation,
                "last_run_at": last_run_at,
                "last_result": last_result,
                "last_duration_ms": last_duration_ms,
                "next_run_at": next_run_at,
                "next_run_label": next_run_label,
                "recent_runs": recent,
            }
        )
    return result


async def toggle_background_job(
    session: AsyncSession,
    *,
    task_id: str,
    enabled: bool,
    actor: User,
) -> dict[str, Any]:
    """Enable or disable a scheduled background job and record the audit entry."""
    if _find_job_descriptor(task_id) is None:
        raise KeyError(f"Unknown background job: {task_id}")
    now = datetime.now(UTC)
    ctrl = await session.get(BackgroundJobControl, task_id)
    if ctrl is None:
        ctrl = BackgroundJobControl(
            task_id=task_id,
            enabled=enabled,
            updated_by=actor.id,
            updated_at=now,
        )
        session.add(ctrl)
    else:
        ctrl.enabled = enabled
        ctrl.updated_by = actor.id
        ctrl.updated_at = now

    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.job_toggle",
        target=task_id,
        payload={"task_id": task_id, "enabled": enabled},
    )
    await session.flush()

    jobs = await list_background_jobs(session, now=now)
    return next(j for j in jobs if j["task_id"] == task_id)


async def _execute_job_handler(
    session_factory: SessionFactory,
    task_id: str,
    runner: JobRunner | None,
) -> tuple[bool, bool, int, str | None]:
    """Run one periodic task and return ``(ok, already_running, rows_touched, error)``."""
    try:
        if runner is not None:
            touched = await runner(session_factory, task_id)
        else:
            tasks_by_id = {
                t["task_id"]: t for t in load_periodic_tasks(include_maintenance=True)
            }
            task_obj = tasks_by_id.get(task_id)
            if task_obj is None:
                return False, False, 0, f"Task handler not found: {task_id}"
            touched = await run_periodic_task(session_factory, task_obj)
    except Exception as exc:
        return False, False, 0, _sanitize_error_reason(f"{type(exc).__name__}: {exc}")

    if touched is None:
        return True, True, 0, None
    return True, False, int(touched), None


async def run_background_job_now(
    session: AsyncSession,
    *,
    session_factory: SessionFactory,
    task_id: str,
    actor: User,
    runner: JobRunner | None = None,
) -> dict[str, Any]:
    """Trigger one immediate run of a non-user-key background job."""
    desc_item = _find_job_descriptor(task_id)
    if desc_item is None:
        raise KeyError(f"Unknown background job: {task_id}")

    if desc_item["uses_user_key"]:
        await record_operator_audit(
            session,
            actor_user_id=actor.id,
            actor_email=actor.email,
            action="operator.job_run_now_refused",
            target=task_id,
            payload={"reason": "uses_user_key"},
        )
        await session.flush()
        raise OperatorKeyPolicyError(
            "This job may make a call on a user's key and follows each user's own schedule."
        )

    now = datetime.now(UTC)
    ctrl = await session.get(BackgroundJobControl, task_id)
    if ctrl is not None and ctrl.running_since is not None:
        return {
            "task_id": task_id,
            "started": False,
            "already_running": True,
            "ok": True,
            "rows_touched": 0,
            "duration_ms": 0,
            "message": "This job is already running; no duplicate run was started.",
        }

    if ctrl is None:
        ctrl = BackgroundJobControl(
            task_id=task_id,
            enabled=True,
            running_since=now,
            updated_by=actor.id,
            updated_at=now,
        )
        session.add(ctrl)
    else:
        ctrl.running_since = now
        ctrl.updated_by = actor.id
        ctrl.updated_at = now
    await session.commit()

    started_mono = time.monotonic()
    try:
        ok, already_running, rows_touched, error_text = await _execute_job_handler(
            session_factory,
            task_id,
            runner,
        )
    finally:
        ctrl_reload = await session.get(BackgroundJobControl, task_id)
        if ctrl_reload is not None:
            ctrl_reload.running_since = None
            ctrl_reload.updated_at = datetime.now(UTC)
            await session.flush()

    duration_ms = max(1, int((time.monotonic() - started_mono) * 1000))
    if already_running:
        msg = "This job is already running on another worker; no duplicate run was started."
    elif ok:
        msg = f"Completed normally ({rows_touched} item(s) updated)."
    else:
        msg = error_text or "The job ended with an error."

    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.job_run_now",
        target=task_id,
        payload={
            "task_id": task_id,
            "started": not already_running,
            "already_running": already_running,
            "ok": ok,
            "rows_touched": rows_touched,
            "duration_ms": duration_ms,
        },
    )
    await session.flush()

    return {
        "task_id": task_id,
        "started": not already_running,
        "already_running": already_running,
        "ok": ok,
        "rows_touched": rows_touched,
        "duration_ms": duration_ms,
        "message": msg,
    }


async def get_background_job_runs(
    session: AsyncSession,
    task_id: str,
    *,
    limit: int = 20,
) -> list[dict[str, Any]]:
    if _find_job_descriptor(task_id) is None:
        raise KeyError(f"Unknown background job: {task_id}")
    return await _recent_job_runs(session, task_id, limit=limit)


# ---------------------------------------------------------------------------
# Section 3: Users, invites, deactivation, deletion with undo, last-admin guard
# ---------------------------------------------------------------------------


async def _user_activity_counts(
    session: AsyncSession,
    user_id: UUID,
) -> dict[str, int]:
    """Return aggregate counts ONLY (postings found, scored, tracked, runs)."""
    uid_val = _uid_param(session, user_id)

    async def _count_query(sql: str) -> int:
        try:
            if _is_postgres(session):
                async with session.begin_nested():
                    res = await session.execute(text(sql), {"uid": uid_val})
                    return int(res.scalar_one() or 0)
            res = await session.execute(text(sql), {"uid": uid_val})
            return int(res.scalar_one() or 0)
        except Exception as exc:
            if _is_missing_table_error(exc):
                return 0
            # Column missing in minimal SQLite schema -> return 0 gracefully.
            if "no such column" in str(exc).lower():
                return 0
            raise

    runs_count = await _count_query(
        "SELECT COUNT(*) FROM discovery_attempts WHERE user_id = :uid"
    )
    found_sum = await _count_query(
        "SELECT COALESCE(SUM(postings_found), 0) FROM discovery_attempts WHERE user_id = :uid"
    )
    scored_count = await _count_query(
        "SELECT COUNT(*) FROM job_scores WHERE user_id = :uid"
    )
    tracked_from_scores = await _count_query(
        "SELECT COUNT(*) FROM job_scores "
        "WHERE user_id = :uid AND user_action IN ('next', 'applied', 'interview', 'offer')"
    )
    tracked_from_actions = await _count_query(
        "SELECT COUNT(*) FROM user_job_actions "
        "WHERE user_id = :uid AND action IN ('next', 'applied', 'interview', 'offer')"
    )
    return {
        "postings_found": found_sum,
        "postings_scored": scored_count,
        "postings_tracked": max(tracked_from_scores, tracked_from_actions),
        "discovery_runs": runs_count,
    }


async def _active_admin_ids(session: AsyncSession) -> set[UUID]:
    """Return IDs of active (non-deactivated, non-deleted, non-pending-delete) admins."""
    admin_rows = (
        await session.execute(
            text(
                "SELECT id FROM users WHERE is_admin = TRUE"
                if _is_postgres(session)
                else "SELECT id FROM users WHERE is_admin = 1"
            )
        )
    ).all()
    admins = {
        (row[0] if isinstance(row[0], UUID) else UUID(str(row[0])))
        for row in admin_rows
        if row[0] is not None
    }
    if not admins:
        return set()

    # Exclude soft-deleted users if deleted_at column exists.
    try:
        del_rows = (
            await session.execute(
                text("SELECT id FROM users WHERE deleted_at IS NOT NULL")
            )
        ).all()
        for (raw_id,) in del_rows:
            if raw_id is not None:
                admins.discard(raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id)))
    except Exception:
        logger.debug("operator.deleted_at_column_absent")

    states = (await session.execute(select(UserAdminState))).scalars().all()
    for st in states:
        if st.deactivated_at is not None or st.pending_delete_at is not None:
            admins.discard(st.user_id)
    return admins


async def _assert_not_last_admin(session: AsyncSession, target_user_id: UUID) -> None:
    active_admins = await _active_admin_ids(session)
    if target_user_id in active_admins and len(active_admins) <= 1:
        raise LastAdminGuardError(
            "Cannot demote, deactivate, or delete the last active administrator."
        )


async def _fetch_user_basic(
    session: AsyncSession,
    user_id: UUID,
) -> dict[str, Any] | None:
    uid_val = _uid_param(session, user_id)
    try:
        row = (
            await session.execute(
                text(
                    "SELECT id, email, is_admin, last_active_at, created_at "
                    "FROM users WHERE id = :uid"
                ),
                {"uid": uid_val},
            )
        ).first()
        if row is None:
            return None
        return {
            "id": row[0] if isinstance(row[0], UUID) else UUID(str(row[0])),
            "email": str(row[1]),
            "is_admin": bool(row[2]),
            "last_seen_at": _parse_ts(row[3]),
            "created_at": _parse_ts(row[4]),
        }
    except Exception as exc:
        if "no such column" not in str(exc).lower():
            raise
        row = (
            await session.execute(
                text("SELECT id, email, is_admin FROM users WHERE id = :uid"),
                {"uid": uid_val},
            )
        ).first()
        if row is None:
            return None
        return {
            "id": row[0] if isinstance(row[0], UUID) else UUID(str(row[0])),
            "email": str(row[1]),
            "is_admin": bool(row[2]),
            "last_seen_at": None,
            "created_at": None,
        }


async def _fetch_all_users_basic(session: AsyncSession) -> list[dict[str, Any]]:
    try:
        rows = (
            await session.execute(
                text(
                    "SELECT id, email, is_admin, last_active_at, created_at "
                    "FROM users WHERE deleted_at IS NULL ORDER BY email ASC"
                )
            )
        ).all()
        return [
            {
                "id": r[0] if isinstance(r[0], UUID) else UUID(str(r[0])),
                "email": str(r[1]),
                "is_admin": bool(r[2]),
                "last_seen_at": _parse_ts(r[3]),
                "created_at": _parse_ts(r[4]),
            }
            for r in rows
        ]
    except Exception as exc:
        if "no such column" not in str(exc).lower():
            raise
        rows = (
            await session.execute(
                text("SELECT id, email, is_admin FROM users ORDER BY email ASC")
            )
        ).all()
        return [
            {
                "id": r[0] if isinstance(r[0], UUID) else UUID(str(r[0])),
                "email": str(r[1]),
                "is_admin": bool(r[2]),
                "last_seen_at": None,
                "created_at": None,
            }
            for r in rows
        ]


async def purge_expired_deleted_users(
    session: AsyncSession,
    *,
    actor: User | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Permanently delete users whose deletion undo window has expired."""
    ts = _ensure_utc(now) or datetime.now(UTC)
    states = (
        await session.execute(
            select(UserAdminState).where(
                UserAdminState.pending_delete_at.is_not(None),
                UserAdminState.delete_after_at.is_not(None),
                UserAdminState.delete_after_at <= ts,
            )
        )
    ).scalars().all()

    purged_emails: list[str] = []
    for st in states:
        user_info = await _fetch_user_basic(session, st.user_id)
        email = user_info["email"] if user_info else str(st.user_id)
        uid_val = _uid_param(session, st.user_id)

        # 1. Remove all user files on disk first (CV, profile, preferences).
        root = user_files_root(_REPO_ROOT, st.user_id)
        if root.exists():
            shutil.rmtree(root)

        # 2. Delete dependent events first (FK to discovery_attempts).
        for sql in (
            "DELETE FROM discovery_attempt_events WHERE attempt_id IN "
            "(SELECT id FROM discovery_attempts WHERE user_id = :uid)",
            "DELETE FROM discovery_source_failures WHERE user_id = :uid",
            "DELETE FROM discovery_attempts WHERE user_id = :uid",
            "DELETE FROM discovery_schedules WHERE user_id = :uid",
            "DELETE FROM posting_field_records WHERE user_id = :uid",
            "DELETE FROM user_alert_entries WHERE user_id = :uid",
            "DELETE FROM user_alert_preferences WHERE user_id = :uid",
            "DELETE FROM mail_delivery_attempts WHERE user_id = :uid",
            "DELETE FROM job_scores WHERE user_id = :uid",
            "DELETE FROM user_job_actions WHERE user_id = :uid",
            "DELETE FROM user_settings WHERE user_id = :uid",
            "DELETE FROM user_sessions WHERE user_id = :uid",
            "DELETE FROM model_calls WHERE user_id = :uid",
            "DELETE FROM score_reuse_audit WHERE user_id = :uid",
            "DELETE FROM wallet_ledger WHERE user_id = :uid",
            "DELETE FROM agent_signal_channels WHERE user_id = :uid",
            "DELETE FROM agent_health_snapshots WHERE user_id = :uid",
            "DELETE FROM agent_dead_letter WHERE user_id = :uid",
            "DELETE FROM user_admin_states WHERE user_id = :uid",
            "DELETE FROM users WHERE id = :uid",
        ):
            try:
                if _is_postgres(session):
                    async with session.begin_nested():
                        await session.execute(text(sql), {"uid": uid_val})
                else:
                    await session.execute(text(sql), {"uid": uid_val})
            except Exception as exc:
                if _is_missing_table_error(exc):
                    continue
                raise

        purged_emails.append(email)
        await record_operator_audit(
            session,
            actor_user_id=actor.id if actor else None,
            actor_email=actor.email if actor else "<system>",
            action="operator.user_purged",
            target=email,
            payload={"user_id": str(st.user_id)},
        )

    await session.flush()
    return purged_emails


async def run_expired_user_purge(session: AsyncSession) -> int:
    """Periodic maintenance task: purge accounts whose deletion undo period has ended."""
    purged = await purge_expired_deleted_users(session, actor=None)
    return len(purged)


async def list_operator_invites(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    public_origin: str | None = None,
) -> list[dict[str, Any]]:
    ts = _ensure_utc(now) or datetime.now(UTC)
    origin = _resolve_public_origin(public_origin)
    invites = (
        await session.execute(
            select(OperatorInvite).order_by(desc(OperatorInvite.created_at))
        )
    ).scalars().all()
    out: list[dict[str, Any]] = []
    for inv in invites:
        eff_status = inv.status
        exp = _ensure_utc(inv.expires_at)
        if eff_status == "pending" and exp is not None and exp <= ts:
            eff_status = "expired"
        out.append(
            {
                "id": inv.id,
                "email": inv.email,
                "status": eff_status,
                "invite_url": (
                    f"{origin}/welcome?invite={inv.token}"
                    if eff_status == "pending"
                    else None
                ),
                "sent_via_email": bool(inv.sent_via_email),
                "expires_at": exp,
                "created_at": _ensure_utc(inv.created_at),
                "withdrawn_at": _ensure_utc(inv.withdrawn_at),
            }
        )
    return out


async def create_operator_invite(
    session: AsyncSession,
    *,
    email: str,
    actor: User,
    expires_in_hours: int = 168,
    send_email: bool = False,
    public_origin: str | None = None,
    mail_config: OperatorMailConfig | None = None,
    mail_transport: MailTransport | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    clean_email = email.strip().lower()
    if not clean_email or "@" not in clean_email:
        raise ValueError("Enter a valid email address.")

    ts = _ensure_utc(now) or datetime.now(UTC)
    token = secrets.token_urlsafe(24)
    expires_at = ts + timedelta(hours=max(1, min(24 * 30, expires_in_hours)))
    origin = _resolve_public_origin(public_origin)
    invite_url = f"{origin}/welcome?invite={token}"

    sent = False
    if send_email:
        cfg = mail_config or OperatorMailConfig.from_env()
        if cfg.is_configured:
            mail_res = await send_operator_mail(
                cfg,
                to_address=clean_email,
                subject="Your Hireex invitation",
                body_text=(
                    "You have been invited to Hireex.\n\n"
                    f"Open this link before {expires_at.isoformat()} to get started:\n"
                    f"{invite_url}\n"
                ),
                stop_link=None,
                transport=mail_transport,
            )
            sent = bool(mail_res.sent)

    inv = OperatorInvite(
        email=clean_email,
        token=token,
        status="pending",
        expires_at=expires_at,
        sent_via_email=sent,
        created_by=actor.id,
        created_at=ts,
    )
    session.add(inv)
    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.invite_create",
        target=clean_email,
        payload={
            "invite_id": str(inv.id),
            "expires_at": expires_at.isoformat(),
            "sent_via_email": sent,
        },
    )
    await session.flush()

    return {
        "id": inv.id,
        "email": inv.email,
        "status": inv.status,
        "invite_url": invite_url,
        "sent_via_email": sent,
        "expires_at": expires_at,
        "created_at": ts,
        "withdrawn_at": None,
    }


async def withdraw_operator_invite(
    session: AsyncSession,
    *,
    invite_id: UUID,
    actor: User,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    inv = await session.get(OperatorInvite, invite_id)
    if inv is None:
        return None
    ts = _ensure_utc(now) or datetime.now(UTC)
    was_accepted = inv.status == "accepted"
    inv.status = "withdrawn"
    inv.withdrawn_at = ts
    if was_accepted:
        try:
            if _is_postgres(session):
                async with session.begin_nested():
                    await session.execute(
                        text("DELETE FROM approved_invitations WHERE email = :email"),
                        {"email": inv.email},
                    )
            else:
                await session.execute(
                    text("DELETE FROM approved_invitations WHERE email = :email"),
                    {"email": inv.email},
                )
        except Exception as exc:
            if not _is_missing_table_error(exc):
                raise
    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.invite_withdraw",
        target=inv.email,
        payload={"invite_id": str(inv.id)},
    )
    await session.flush()
    return {
        "id": inv.id,
        "email": inv.email,
        "status": inv.status,
        "invite_url": None,
        "sent_via_email": bool(inv.sent_via_email),
        "expires_at": _ensure_utc(inv.expires_at),
        "created_at": _ensure_utc(inv.created_at),
        "withdrawn_at": ts,
    }


async def inspect_operator_invite(
    session: AsyncSession,
    *,
    token: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read an invitation by token without exposing raw secrets (NOBYPASSRLS-safe)."""
    from core.db.rls import pg_admin_rls_scope

    clean_token = token.strip()
    if not clean_token:
        raise KeyError("Invitation not found.")
    ts = _ensure_utc(now) or datetime.now(UTC)

    async with pg_admin_rls_scope(session):
        inv = (
            await session.execute(
                select(OperatorInvite).where(OperatorInvite.token == clean_token)
            )
        ).scalar_one_or_none()
        if inv is None:
            raise KeyError("Invitation not found.")
        exp = _ensure_utc(inv.expires_at)
        eff_status = inv.status
        if eff_status == "pending" and exp is not None and exp <= ts:
            eff_status = "expired"
        return {
            "id": inv.id,
            "email": inv.email,
            "status": eff_status,
            "expires_at": exp,
            "created_at": _ensure_utc(inv.created_at),
            "withdrawn_at": _ensure_utc(inv.withdrawn_at),
        }


async def accept_operator_invite(
    session: AsyncSession,
    *,
    token: str,
    expected_email: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validate and redeem an operator invite token, granting preflight sign-in access.

    Only pending, unexpired, non-withdrawn invites (or an already-accepted
    retry) succeed. Grants access by inserting the invitee's email into
    ``approved_invitations`` so preflight sign-in admits them. Runs under
    :func:`pg_admin_rls_scope` so it works under a ``NOBYPASSRLS`` runtime role.
    """
    from core.db.rls import pg_admin_rls_scope

    clean_token = token.strip()
    if not clean_token:
        raise KeyError("Invitation not found.")
    ts = _ensure_utc(now) or datetime.now(UTC)
    expired_error: OperatorInviteError | None = None

    async with pg_admin_rls_scope(session):
        inv = (
            await session.execute(
                select(OperatorInvite).where(OperatorInvite.token == clean_token)
            )
        ).scalar_one_or_none()
        if inv is None:
            raise KeyError("Invitation not found.")

        if expected_email is not None and (
            expected_email.strip().lower() != inv.email.strip().lower()
        ):
            raise OperatorInviteError(
                "This invitation is for a different email address.",
                code="email_mismatch",
            )

        if inv.status == "withdrawn":
            raise OperatorInviteError(
                "This invitation was withdrawn by the operator.",
                code="withdrawn",
            )

        exp = _ensure_utc(inv.expires_at)
        if inv.status == "expired" or (
            inv.status == "pending" and exp is not None and exp <= ts
        ):
            if inv.status == "pending":
                inv.status = "expired"
                await session.flush()
            expired_error = OperatorInviteError(
                "This invitation has expired.",
                code="expired",
            )
        else:
            already_accepted = inv.status == "accepted"
            inv.status = "accepted"
            approved_by = (
                _uid_param(session, inv.created_by)
                if inv.created_by is not None
                else None
            )
            await session.execute(
                text(
                    "INSERT INTO approved_invitations (email, approved_at, approved_by) "
                    "VALUES (:email, :approved_at, :approved_by) "
                    "ON CONFLICT (email) DO NOTHING"
                ),
                {
                    "email": inv.email,
                    "approved_at": ts,
                    "approved_by": approved_by,
                },
            )
            if not already_accepted:
                await record_operator_audit(
                    session,
                    actor_user_id=None,
                    actor_email=inv.email,
                    action="operator.invite_accepted",
                    target=inv.email,
                    payload={"invite_id": str(inv.id)},
                )
            await session.flush()
            result = {
                "id": inv.id,
                "email": inv.email,
                "status": "accepted",
                "already_accepted": already_accepted,
                "expires_at": exp,
            }

    if expired_error is not None:
        raise expired_error
    return result


async def list_operator_users(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    public_origin: str | None = None,
) -> dict[str, Any]:
    """List users (counts/status/timestamps only) and invitations."""
    ts = _ensure_utc(now) or datetime.now(UTC)
    await purge_expired_deleted_users(session, now=ts)

    users = await _fetch_all_users_basic(session)
    states = {
        s.user_id: s
        for s in (await session.execute(select(UserAdminState))).scalars().all()
    }
    active_admins = await _active_admin_ids(session)

    items: list[dict[str, Any]] = []
    for u in users:
        uid: UUID = u["id"]
        st = states.get(uid)
        if st is not None and st.pending_delete_at is not None:
            state_label = "pending_delete"
            explanation = (
                "Scheduled for permanent removal after the undo period ends; "
                "sign-in and scheduled jobs are paused."
            )
        elif st is not None and st.deactivated_at is not None:
            state_label = "deactivated"
            explanation = (
                "Deactivated: sign-in is blocked and scheduled jobs are paused while data is kept."
            )
        else:
            state_label = "active"
            explanation = "Active account with normal sign-in access."

        counts = await _user_activity_counts(session, uid)
        is_last_admin = uid in active_admins and len(active_admins) <= 1
        items.append(
            {
                "id": uid,
                "email": u["email"],
                "role": "admin" if u["is_admin"] else "user",
                "state": state_label,
                "is_last_admin": is_last_admin,
                "last_seen_at": u["last_seen_at"],
                "created_at": u["created_at"],
                "deactivated_at": _ensure_utc(st.deactivated_at) if st else None,
                "pending_delete_at": _ensure_utc(st.pending_delete_at) if st else None,
                "delete_after_at": _ensure_utc(st.delete_after_at) if st else None,
                "counts": counts,
                "status_explanation": explanation,
            }
        )

    invites = await list_operator_invites(
        session, now=ts, public_origin=public_origin
    )
    return {"users": items, "invites": invites}


async def deactivate_user(
    session: AsyncSession,
    *,
    target_user_id: UUID,
    actor: User,
    now: datetime | None = None,
) -> dict[str, Any]:
    target = await _fetch_user_basic(session, target_user_id)
    if target is None:
        raise KeyError("User not found.")
    await _assert_not_last_admin(session, target_user_id)

    ts = _ensure_utc(now) or datetime.now(UTC)
    st = await session.get(UserAdminState, target_user_id)
    if st is None:
        st = UserAdminState(user_id=target_user_id, updated_at=ts)
        session.add(st)

    sched = await session.get(DiscoverySchedule, target_user_id)
    if sched is not None and sched.enabled:
        st.paused_schedule_was_enabled = True
        sched.enabled = False
        sched.updated_at = ts

    st.deactivated_at = ts
    st.updated_at = ts

    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.user_deactivate",
        target=target["email"],
        payload={"user_id": str(target_user_id)},
    )
    await session.flush()
    return {
        "user_id": target_user_id,
        "email": target["email"],
        "state": "deactivated",
        "deactivated_at": ts,
        "message": "User deactivated: sign-in is blocked and scheduled jobs are paused while data is kept.",
    }


async def reactivate_user(
    session: AsyncSession,
    *,
    target_user_id: UUID,
    actor: User,
    now: datetime | None = None,
) -> dict[str, Any]:
    target = await _fetch_user_basic(session, target_user_id)
    if target is None:
        raise KeyError("User not found.")

    ts = _ensure_utc(now) or datetime.now(UTC)
    st = await session.get(UserAdminState, target_user_id)
    if st is not None:
        st.deactivated_at = None
        if st.paused_schedule_was_enabled and st.pending_delete_at is None:
            sched = await session.get(DiscoverySchedule, target_user_id)
            if sched is not None:
                sched.enabled = True
                sched.updated_at = ts
            st.paused_schedule_was_enabled = False
        st.updated_at = ts

    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.user_reactivate",
        target=target["email"],
        payload={"user_id": str(target_user_id)},
    )
    await session.flush()
    return {
        "user_id": target_user_id,
        "email": target["email"],
        "state": "active",
        "message": "User reactivated: sign-in and previously enabled scheduled jobs are restored.",
    }


async def change_user_role(
    session: AsyncSession,
    *,
    target_user_id: UUID,
    role: str,
    actor: User,
) -> dict[str, Any]:
    if role not in ("user", "admin"):
        raise ValueError("Role must be 'user' or 'admin'.")
    target = await _fetch_user_basic(session, target_user_id)
    if target is None:
        raise KeyError("User not found.")
    if role == "user" and target["is_admin"]:
        await _assert_not_last_admin(session, target_user_id)

    uid_val = _uid_param(session, target_user_id)
    is_adm_val = (role == "admin") if _is_postgres(session) else (1 if role == "admin" else 0)
    await session.execute(
        text("UPDATE users SET is_admin = :adm WHERE id = :uid"),
        {"adm": is_adm_val, "uid": uid_val},
    )
    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.user_role_change",
        target=target["email"],
        payload={"user_id": str(target_user_id), "role": role},
    )
    await session.flush()
    return {
        "user_id": target_user_id,
        "email": target["email"],
        "role": role,
        "message": f"Updated role for {target['email']} to {role}.",
    }


async def schedule_user_deletion(
    session: AsyncSession,
    *,
    target_user_id: UUID,
    confirm_email: str,
    undo_seconds: int,
    actor: User,
    now: datetime | None = None,
) -> dict[str, Any]:
    target = await _fetch_user_basic(session, target_user_id)
    if target is None:
        raise KeyError("User not found.")
    if confirm_email.strip().lower() != target["email"].strip().lower():
        raise ValueError("Confirmation email must match the user's email address.")
    await _assert_not_last_admin(session, target_user_id)

    ts = _ensure_utc(now) or datetime.now(UTC)
    bounded_undo = max(1, min(30 * 24 * 3600, int(undo_seconds)))
    delete_after = ts + timedelta(seconds=bounded_undo)

    st = await session.get(UserAdminState, target_user_id)
    if st is None:
        st = UserAdminState(user_id=target_user_id, updated_at=ts)
        session.add(st)

    sched = await session.get(DiscoverySchedule, target_user_id)
    if sched is not None and sched.enabled:
        st.paused_schedule_was_enabled = True
        sched.enabled = False
        sched.updated_at = ts

    st.pending_delete_at = ts
    st.delete_after_at = delete_after
    st.delete_undo_seconds = bounded_undo
    st.updated_at = ts

    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.user_delete_scheduled",
        target=target["email"],
        payload={
            "user_id": str(target_user_id),
            "undo_seconds": bounded_undo,
            "delete_after_at": delete_after.isoformat(),
        },
    )
    await session.flush()
    return {
        "user_id": target_user_id,
        "email": target["email"],
        "state": "pending_delete",
        "pending_delete_at": ts,
        "delete_after_at": delete_after,
        "undo_seconds": bounded_undo,
        "message": (
            f"Removal scheduled for {target['email']}. All profile files, notes, scores, "
            f"alerts, and run history will be permanently deleted after {delete_after.isoformat()} "
            "unless undone."
        ),
    }


async def undo_user_deletion(
    session: AsyncSession,
    *,
    target_user_id: UUID,
    actor: User,
    now: datetime | None = None,
) -> dict[str, Any]:
    ts = _ensure_utc(now) or datetime.now(UTC)
    st = await session.get(UserAdminState, target_user_id)
    if st is None or st.pending_delete_at is None:
        raise ValueError("No pending deletion exists for this user.")

    delete_after = _ensure_utc(st.delete_after_at)
    if delete_after is not None and ts >= delete_after:
        await purge_expired_deleted_users(session, actor=actor, now=ts)
        raise ValueError("The undo period has ended and the user has been permanently removed.")

    target = await _fetch_user_basic(session, target_user_id)
    if target is None:
        raise KeyError("User not found.")

    st.pending_delete_at = None
    st.delete_after_at = None
    st.delete_undo_seconds = None
    if st.paused_schedule_was_enabled and st.deactivated_at is None:
        sched = await session.get(DiscoverySchedule, target_user_id)
        if sched is not None:
            sched.enabled = True
            sched.updated_at = ts
        st.paused_schedule_was_enabled = False
    st.updated_at = ts

    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.user_delete_undone",
        target=target["email"],
        payload={"user_id": str(target_user_id)},
    )
    await session.flush()
    return {
        "user_id": target_user_id,
        "email": target["email"],
        "state": "deactivated" if st.deactivated_at is not None else "active",
        "message": f"Pending deletion for {target['email']} was undone and all data was kept.",
    }


# ---------------------------------------------------------------------------
# Section 4: Per-user pipeline overview (zero user-key calls, zero user content)
# ---------------------------------------------------------------------------


def inspect_user_key_usage(user_id: UUID) -> tuple[bool, str | None]:
    """Determine whether an admin-started discovery run would touch any user key.

    Returns ``(can_admin_run, blocked_reason)``. Never returns any secret value.
    """
    try:
        settings = load_user_settings(user_id) or {}
    except Exception:
        settings = {}

    has_ai_key = bool(
        str(settings.get("openrouter_api_key") or "").strip()
        or str(settings.get("llm_api_key") or "").strip()
    )
    has_search_key = bool(
        str(settings.get("tavily_api_key") or "").strip()
        or str(settings.get("search_api_key") or "").strip()
    )

    if has_ai_key and has_search_key:
        return (
            False,
            "An administrator cannot start discovery for this user because they use their own AI and search keys; runs follow their own schedule.",
        )
    if has_ai_key:
        return (
            False,
            "An administrator cannot start discovery for this user because they score postings on their own AI key; runs follow their own schedule.",
        )
    if has_search_key:
        return (
            False,
            "An administrator cannot start discovery for this user because their discovery uses their own search key; runs follow their own schedule.",
        )
    return True, None


async def _recent_user_errors(
    session: AsyncSession,
    target_user_id: UUID,
) -> list[dict[str, Any]]:
    recent_errors: list[dict[str, Any]] = []
    try:
        src_fails = (
            await session.execute(
                select(DiscoverySourceFailure)
                .where(DiscoverySourceFailure.user_id == target_user_id)
                .order_by(desc(DiscoverySourceFailure.occurred_at))
                .limit(10)
            )
        ).scalars().all()
        recent_errors.extend(
            {
                "category": f.error_category,
                "occurred_at": _ensure_utc(f.occurred_at),
                "reason": _sanitize_error_reason(f.message),
            }
            for f in src_fails
        )
    except Exception as exc:
        if not _is_missing_table_error(exc):
            raise

    if len(recent_errors) < 10:
        err_events = (
            await session.execute(
                select(DiscoveryAttemptEvent)
                .join(
                    DiscoveryAttempt,
                    DiscoveryAttempt.id == DiscoveryAttemptEvent.attempt_id,
                )
                .where(
                    DiscoveryAttempt.user_id == target_user_id,
                    DiscoveryAttemptEvent.severity == EventLevel.ERROR.value,
                )
                .order_by(desc(DiscoveryAttemptEvent.occurred_at))
                .limit(10 - len(recent_errors))
            )
        ).scalars().all()
        recent_errors.extend(
            {
                "category": "discovery_error",
                "occurred_at": _ensure_utc(ev.occurred_at),
                "reason": _sanitize_error_reason(ev.message),
            }
            for ev in err_events
        )
    return recent_errors


async def get_user_pipeline_overview(
    session: AsyncSession,
    *,
    target_user_id: UUID,
) -> dict[str, Any]:
    """Return counts, last attempt metadata, sanitized recent errors, and run eligibility."""
    target = await _fetch_user_basic(session, target_user_id)
    if target is None:
        raise KeyError("User not found.")

    st = await session.get(UserAdminState, target_user_id)
    if st is not None and st.pending_delete_at is not None:
        state_label = "pending_delete"
    elif st is not None and st.deactivated_at is not None:
        state_label = "deactivated"
    else:
        state_label = "active"

    counts = await _user_activity_counts(session, target_user_id)

    last_attempt = (
        await session.execute(
            select(DiscoveryAttempt)
            .where(DiscoveryAttempt.user_id == target_user_id)
            .order_by(desc(DiscoveryAttempt.queued_at), desc(DiscoveryAttempt.id))
            .limit(1)
        )
    ).scalar_one_or_none()

    last_attempt_out: dict[str, Any] | None = None
    if last_attempt is not None:
        st_dt = _ensure_utc(last_attempt.started_at)
        fin_dt = _ensure_utc(last_attempt.finished_at)
        duration_s = last_attempt.elapsed_seconds
        if duration_s <= 0 and st_dt is not None and fin_dt is not None:
            duration_s = max(0.0, (fin_dt - st_dt).total_seconds())
        last_attempt_out = {
            "id": last_attempt.id,
            "trigger_kind": last_attempt.trigger_kind,
            "phase": last_attempt.phase,
            "queued_at": _ensure_utc(last_attempt.queued_at),
            "started_at": st_dt,
            "finished_at": fin_dt,
            "duration_seconds": round(float(duration_s), 2),
            "outcome_reason": _sanitize_error_reason(
                last_attempt.outcome_reason,
                fallback="Completed." if last_attempt.phase == AttemptPhase.COMPLETED.value else "No outcome recorded yet.",
            ),
            "sources_checked": last_attempt.sources_checked,
            "postings_found": last_attempt.postings_found,
            "postings_new": last_attempt.postings_new,
        }

    recent_errors = await _recent_user_errors(session, target_user_id)

    can_run, blocked_reason = inspect_user_key_usage(target_user_id)
    if state_label != "active":
        can_run = False
        blocked_reason = "Discovery cannot be started because this account is not active."

    if last_attempt is None:
        status_explanation = "No discovery attempts have run for this user yet."
    elif last_attempt.phase == AttemptPhase.FAILED.value:
        status_explanation = "The most recent discovery attempt ended with an error."
    elif last_attempt.phase in (AttemptPhase.QUEUED.value, AttemptPhase.ACTIVE.value):
        status_explanation = "A discovery attempt is currently queued or running for this user."
    else:
        status_explanation = "The most recent discovery attempt finished cleanly."

    return {
        "user_id": target_user_id,
        "email": target["email"],
        "state": state_label,
        "counts": counts,
        "last_attempt": last_attempt_out,
        "recent_errors": recent_errors,
        "can_admin_run_discovery": can_run,
        "admin_run_blocked_reason": blocked_reason,
        "status_explanation": status_explanation,
    }


async def start_admin_discovery_for_user(
    session: AsyncSession,
    *,
    target_user_id: UUID,
    actor: User,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Queue a collect-only discovery run for a user ONLY when no user key is used."""
    target = await _fetch_user_basic(session, target_user_id)
    if target is None:
        raise KeyError("User not found.")

    st = await session.get(UserAdminState, target_user_id)
    if st is not None and (
        st.deactivated_at is not None or st.pending_delete_at is not None
    ):
        raise ValueError("Cannot start discovery for an inactive account.")

    can_run, blocked_reason = inspect_user_key_usage(target_user_id)
    if not can_run:
        await record_operator_audit(
            session,
            actor_user_id=actor.id,
            actor_email=actor.email,
            action="operator.user_run_discovery_refused",
            target=target["email"],
            payload={"user_id": str(target_user_id), "reason": blocked_reason},
        )
        await session.flush()
        raise OperatorKeyPolicyError(
            blocked_reason or "Cannot trigger discovery on a user's key."
        )

    ts = _ensure_utc(now) or datetime.now(UTC)
    attempt, created = await enqueue_attempt(
        session,
        target_user_id,
        trigger_kind=TriggerKind.ADMIN_COLLECT,
        now=ts,
    )
    if created:
        await append_event(
            session,
            attempt.id,
            EventLevel.INFO,
            "Discovery attempt started by administrator (collecting without scoring).",
            occurred_at=ts,
        )

    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.user_run_discovery",
        target=target["email"],
        payload={
            "user_id": str(target_user_id),
            "attempt_id": str(attempt.id),
            "created": created,
        },
    )
    await session.flush()
    return {
        "attempt_id": attempt.id,
        "user_id": target_user_id,
        "phase": attempt.phase,
        "trigger_kind": attempt.trigger_kind,
        "queued_at": _ensure_utc(attempt.queued_at),
        "already_running": not created,
        "message": (
            "Queued a collect-only discovery run; postings will be scored later by the user's own action or schedule."
            if created
            else "A discovery run is already queued or running for this user."
        ),
    }


# ---------------------------------------------------------------------------
# Section 5: Discovery monitor (queue, pause/resume, source-grouped failures)
# ---------------------------------------------------------------------------


async def _get_discovery_control(session: AsyncSession) -> DiscoveryControlState:
    row = await session.get(DiscoveryControlState, 1)
    if row is None:
        return DiscoveryControlState(id=1, paused=False, updated_at=datetime.now(UTC))
    return row


async def get_discovery_monitor(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return pause status, ordered waiting queue, and source-grouped failures."""
    ts = _ensure_utc(now) or datetime.now(UTC)
    ctrl = await _get_discovery_control(session)

    active_count = int(
        (
            await session.execute(
                select(func.count())
                .select_from(DiscoveryAttempt)
                .where(DiscoveryAttempt.phase == AttemptPhase.ACTIVE.value)
            )
        ).scalar_one()
    )

    queued_rows = (
        await session.execute(
            select(DiscoveryAttempt, User.email)
            .join(User, User.id == DiscoveryAttempt.user_id, isouter=True)
            .where(DiscoveryAttempt.phase == AttemptPhase.QUEUED.value)
            .order_by(asc(DiscoveryAttempt.queued_at), asc(DiscoveryAttempt.id))
        )
    ).all()

    queue: list[dict[str, Any]] = []
    for pos, (attempt, email) in enumerate(queued_rows, start=1):
        if ctrl.paused:
            why = "Waiting because starting new discovery runs is paused."
        elif active_count > 0:
            why = f"Waiting in queue (position {pos}) while active runs finish."
        else:
            why = f"Waiting in queue (position {pos}) for the next worker poll."
        queue.append(
            {
                "attempt_id": attempt.id,
                "user_id": attempt.user_id,
                "user_email": email or str(attempt.user_id),
                "trigger_kind": attempt.trigger_kind,
                "queued_at": _ensure_utc(attempt.queued_at),
                "waiting_reason": why,
            }
        )

    # Group recent failures (last 7 days) by source across users.
    cutoff = ts - timedelta(days=7)
    grouped: dict[str, dict[str, Any]] = {}
    try:
        fail_rows = (
            await session.execute(
                select(DiscoverySourceFailure)
                .where(DiscoverySourceFailure.occurred_at >= cutoff)
                .order_by(desc(DiscoverySourceFailure.occurred_at))
                .limit(500)
            )
        ).scalars().all()
        for f in fail_rows:
            entry = grouped.get(f.source_name)
            if entry is None:
                grouped[f.source_name] = {
                    "source_name": f.source_name,
                    "source_label": f.source_label,
                    "failure_count": 1,
                    "users": {f.user_id},
                    "latest_error_category": f.error_category,
                    "latest_message": _sanitize_error_reason(f.message),
                    "last_failed_at": _ensure_utc(f.occurred_at),
                }
            else:
                entry["failure_count"] += 1
                entry["users"].add(f.user_id)
    except Exception as exc:
        if not _is_missing_table_error(exc):
            raise

    source_failures = [
        {
            "source_name": g["source_name"],
            "source_label": g["source_label"],
            "failure_count": g["failure_count"],
            "affected_users_count": len(g["users"]),
            "latest_error_category": g["latest_error_category"],
            "latest_message": g["latest_message"],
            "last_failed_at": g["last_failed_at"],
        }
        for g in sorted(
            grouped.values(),
            key=lambda x: (-len(x["users"]), -x["failure_count"]),
        )
    ]

    if ctrl.paused:
        explanation = (
            "Starting new discovery runs is paused; runs already in progress continue unless stopped."
        )
    elif queue:
        explanation = f"Discovery is active with {len(queue)} waiting run(s) in queue."
    else:
        explanation = "Discovery is accepting new runs and the queue is currently empty."

    return {
        "paused": bool(ctrl.paused),
        "paused_at": _ensure_utc(ctrl.paused_at),
        "pause_reason": ctrl.pause_reason,
        "active_count": active_count,
        "status_explanation": explanation,
        "queue": queue,
        "source_failures": source_failures,
    }


async def remove_queued_attempt(
    session: AsyncSession,
    *,
    attempt_id: UUID,
    actor: User,
) -> bool:
    """Remove a waiting (queued) attempt from the queue."""
    attempt = await session.get(DiscoveryAttempt, attempt_id)
    if attempt is None:
        return False
    if attempt.phase != AttemptPhase.QUEUED.value:
        raise ValueError(
            "Only waiting (queued) runs can be removed from the queue; stop an active run instead."
        )
    owner_id = attempt.user_id
    await session.execute(
        text("DELETE FROM discovery_attempt_events WHERE attempt_id = :aid"),
        {"aid": _uid_param(session, attempt_id)},
    )
    await session.delete(attempt)
    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.discovery_queue_remove",
        target=str(attempt_id),
        payload={"attempt_id": str(attempt_id), "owner_user_id": str(owner_id)},
    )
    await session.flush()
    return True


async def set_discovery_paused(
    session: AsyncSession,
    *,
    paused: bool,
    actor: User,
    reason: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Pause or resume starting new discovery runs service-wide."""
    ts = _ensure_utc(now) or datetime.now(UTC)
    row = await session.get(DiscoveryControlState, 1)
    clean_reason = _sanitize_error_reason(reason, fallback="") if reason else None
    if row is None:
        row = DiscoveryControlState(
            id=1,
            paused=paused,
            paused_at=ts if paused else None,
            paused_by=actor.id if paused else None,
            pause_reason=clean_reason if paused else None,
            updated_at=ts,
        )
        session.add(row)
    else:
        row.paused = paused
        row.paused_at = ts if paused else None
        row.paused_by = actor.id if paused else None
        row.pause_reason = clean_reason if paused else None
        row.updated_at = ts

    await record_operator_audit(
        session,
        actor_user_id=actor.id,
        actor_email=actor.email,
        action="operator.discovery_pause" if paused else "operator.discovery_resume",
        target="discovery_queue",
        payload={"paused": paused, "reason": clean_reason},
    )
    await session.flush()
    return await get_discovery_monitor(session, now=ts)


# ---------------------------------------------------------------------------
# User transparency disclosure (Sections 3.6 & 4.3)
# ---------------------------------------------------------------------------


async def get_user_operator_visibility(
    session: AsyncSession,
    *,
    user_id: UUID,
) -> dict[str, Any]:
    """Plain-language summary of what an operator can see + any admin-started runs."""
    admin_runs = (
        await session.execute(
            select(DiscoveryAttempt)
            .where(
                DiscoveryAttempt.user_id == user_id,
                DiscoveryAttempt.trigger_kind == TriggerKind.ADMIN_COLLECT.value,
            )
            .order_by(desc(DiscoveryAttempt.queued_at))
            .limit(20)
        )
    ).scalars().all()

    return {
        "summary": (
            "Your server operator can see only activity counts, account state, "
            "run statuses, sanitized errors, and timestamps."
        ),
        "visible_to_operator": [
            "Account role, state (active, deactivated, or pending removal), and last-seen time",
            "Counts of postings found, scored, and tracked, plus discovery run counts",
            "Discovery run status, duration, and sanitized one-line error categories",
        ],
        "never_visible_to_operator": [
            "Your CV file or profile text",
            "Your application notes or fit feedback",
            "Your individual posting scores or match reasons",
            "Your AI provider or search API keys",
        ],
        "admin_started_runs": [
            {
                "attempt_id": a.id,
                "queued_at": _ensure_utc(a.queued_at),
                "started_at": _ensure_utc(a.started_at),
                "finished_at": _ensure_utc(a.finished_at),
                "phase": a.phase,
            }
            for a in admin_runs
        ],
    }
