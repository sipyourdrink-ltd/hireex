"""User data privacy, export, full deletion, preferences, and fit-feedback routes.

All endpoints are auth-gated (``CurrentUser``) and strictly scoped to the
authenticated user's own data:
- ``GET  /me/data/export`` — complete archive (profile, CV/files, settings with
  redacted secrets, preferences, all discovery attempts + events, job actions,
  alerts, posting fields, sessions, and usage/agent records).
- ``DELETE /me/data`` — requires explicit typed confirmation (``confirm="DELETE"``)
  and removes all user-owned server data across files and database tables.
- ``GET/PUT /me/data/preferences`` — persists followed companies, keywords, and
  source selections server-side for the discovery worker.
- ``POST /me/data/feedback`` — persists fit-explanation disagreements server-side.
"""

from __future__ import annotations

from contextlib import suppress
from datetime import UTC, datetime
import json
import logging
from pathlib import Path
import shutil
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import DBDep
from api.deps.auth import CurrentUser
from core.settings.personalization import user_files_root

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/me", tags=["user-data"])

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PREFS_FILENAME = "workspace_preferences.json"
_SECRET_COLUMNS = frozenset({"openrouter_api_key", "tavily_api_key"})


class UserPreferencesPayload(BaseModel):
    followed_companies: list[str] = Field(default_factory=list, max_length=200)
    keywords: list[str] = Field(default_factory=list, max_length=200)
    enabled_sources: dict[str, bool] = Field(default_factory=dict)


class FitFeedbackIn(BaseModel):
    posting_id: int = Field(ge=1)
    role_title: str = Field(default="", max_length=300)
    note: str = Field(default="", max_length=2000)


class DeleteDataIn(BaseModel):
    confirm: str = Field(min_length=1, max_length=32)


def _user_root(user_id: UUID) -> Path:
    return user_files_root(_REPO_ROOT, user_id)


def _prefs_path(user_id: UUID) -> Path:
    return _user_root(user_id) / _PREFS_FILENAME


def load_user_preferences_doc(user_id: UUID) -> dict[str, Any]:
    """Read the user's persisted preferences JSON (companies, keywords, feedback)."""
    path = _prefs_path(user_id)
    if not path.is_file():
        return {
            "followed_companies": [],
            "keywords": [],
            "enabled_sources": {},
            "fit_feedback": [],
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {
                "followed_companies": [],
                "keywords": [],
                "enabled_sources": {},
                "fit_feedback": [],
            }
        return {
            "followed_companies": [str(x) for x in data.get("followed_companies", [])],
            "keywords": [str(x) for x in data.get("keywords", [])],
            "enabled_sources": dict(data.get("enabled_sources", {})),
            "fit_feedback": list(data.get("fit_feedback", [])),
        }
    except Exception:
        return {
            "followed_companies": [],
            "keywords": [],
            "enabled_sources": {},
            "fit_feedback": [],
        }


def save_user_preferences_doc(user_id: UUID, doc: dict[str, Any]) -> None:
    path = _prefs_path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")


def _serialize_value(val: Any) -> Any:
    if isinstance(val, (UUID, datetime)):
        return str(val)
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8", errors="replace")
    return val


def _row_to_dict(mapping: Any, *, redact_secrets: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in dict(mapping).items():
        if redact_secrets and key in _SECRET_COLUMNS:
            out[f"{key}_set"] = bool(val and str(val).strip())
            continue
        out[key] = _serialize_value(val)
    return out


def _is_missing_table_error(exc: Exception) -> bool:
    """Return True ONLY when the error indicates an optional table does not exist."""
    if not isinstance(exc, (OperationalError, ProgrammingError)):
        return False
    orig = getattr(exc, "orig", exc)
    pgcode = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if pgcode == "42P01":
        return True
    msg = f"{exc} {orig}".lower()
    return (
        "no such table" in msg
        or "does not exist" in msg
        or "undefinedtable" in msg
    )


async def _select_if_table_exists(
    session: AsyncSession,
    sql: str,
    params: dict[str, Any],
    *,
    redact_secrets: bool = False,
) -> list[dict[str, Any]]:
    """Run a user-scoped SELECT inside a savepoint; skip only if the table is absent."""
    try:
        async with session.begin_nested():
            res = await session.execute(text(sql), params)
            return [
                _row_to_dict(row, redact_secrets=redact_secrets)
                for row in res.mappings().all()
            ]
    except Exception as exc:
        if _is_missing_table_error(exc):
            return []
        raise


async def _delete_if_table_exists(
    session: AsyncSession,
    sql: str,
    params: dict[str, Any],
) -> int:
    """Run a user-scoped DELETE inside a savepoint; skip only if the table is absent."""
    try:
        async with session.begin_nested():
            res = await session.execute(text(sql), params)
            return int(res.rowcount or 0)
    except Exception as exc:
        if _is_missing_table_error(exc):
            return 0
        raise


def _collect_user_files(user_id: UUID) -> dict[str, str]:
    root = _user_root(user_id)
    if not root.exists():
        return {}
    files: dict[str, str] = {}
    for file_path in sorted(root.rglob("*")):
        if not file_path.is_file():
            continue
        rel = file_path.relative_to(root).as_posix()
        try:
            files[rel] = file_path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            files[rel] = "<unreadable binary file>"
    return files


@router.get("/data/preferences", response_model=UserPreferencesPayload)
async def get_preferences(current_user: CurrentUser) -> UserPreferencesPayload:
    """Return the user's saved followed companies, keywords, and board choices."""
    doc = load_user_preferences_doc(current_user.id)
    return UserPreferencesPayload(
        followed_companies=doc["followed_companies"],
        keywords=doc["keywords"],
        enabled_sources=doc["enabled_sources"],
    )


@router.put("/data/preferences", response_model=UserPreferencesPayload)
async def put_preferences(
    payload: UserPreferencesPayload,
    current_user: CurrentUser,
) -> UserPreferencesPayload:
    """Persist followed companies, keywords, and enabled sources server-side."""
    doc = load_user_preferences_doc(current_user.id)
    doc["followed_companies"] = [
        c.strip() for c in payload.followed_companies if c.strip()
    ]
    doc["keywords"] = [k.strip() for k in payload.keywords if k.strip()]
    doc["enabled_sources"] = dict(payload.enabled_sources)
    save_user_preferences_doc(current_user.id, doc)
    return UserPreferencesPayload(
        followed_companies=doc["followed_companies"],
        keywords=doc["keywords"],
        enabled_sources=doc["enabled_sources"],
    )


@router.post("/data/feedback")
async def record_fit_feedback(
    payload: FitFeedbackIn,
    current_user: CurrentUser,
) -> dict[str, Any]:
    """Persist a user's fit-explanation disagreement server-side."""
    doc = load_user_preferences_doc(current_user.id)
    entry = {
        "posting_id": payload.posting_id,
        "role_title": payload.role_title.strip(),
        "note": payload.note.strip() or "Marked as not a fit.",
        "recorded_at": datetime.now(UTC).isoformat(),
    }
    feedback_list = list(doc.get("fit_feedback", []))
    feedback_list.append(entry)
    doc["fit_feedback"] = feedback_list[-500:]
    save_user_preferences_doc(current_user.id, doc)
    return {"saved": True, "entry": entry, "total_feedback": len(doc["fit_feedback"])}


def _uid_bind(session: AsyncSession, uid: UUID) -> UUID | str:
    """Bind ``uid`` matching the dialect's UUID storage (UUID on PG, hex on SQLite)."""
    with suppress(Exception):
        bind = session.get_bind()
        if getattr(getattr(bind, "dialect", None), "name", "") == "sqlite":
            return uid.hex
    return uid


@router.get("/data/export")
async def export_all_user_data(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Export all server-side data owned by the authenticated user (no raw API keys)."""
    uid = current_user.id
    uid_param = {"uid": _uid_bind(session, uid)}
    uid_str_param = {"uid": str(uid)}

    files = _collect_user_files(uid)
    prefs = load_user_preferences_doc(uid)

    settings_rows = await _select_if_table_exists(
        session,
        "SELECT * FROM user_settings WHERE user_id = :uid",
        uid_param,
        redact_secrets=True,
    )
    schedules = await _select_if_table_exists(
        session,
        "SELECT * FROM discovery_schedules WHERE user_id = :uid",
        uid_param,
    )
    attempts = await _select_if_table_exists(
        session,
        "SELECT * FROM discovery_attempts WHERE user_id = :uid ORDER BY queued_at DESC",
        uid_param,
    )
    events = await _select_if_table_exists(
        session,
        "SELECT e.* FROM discovery_attempt_events e "
        "JOIN discovery_attempts a ON a.id = e.attempt_id "
        "WHERE a.user_id = :uid ORDER BY e.attempt_id, e.seq ASC",
        uid_param,
    )
    job_scores = await _select_if_table_exists(
        session,
        "SELECT * FROM job_scores WHERE user_id = :uid",
        uid_param,
    )
    user_job_actions = await _select_if_table_exists(
        session,
        "SELECT * FROM user_job_actions WHERE user_id = :uid",
        uid_param,
    )
    if not user_job_actions:
        user_job_actions = await _select_if_table_exists(
            session,
            "SELECT * FROM job_user_actions WHERE user_id = :uid",
            uid_str_param,
        )
    alert_prefs = await _select_if_table_exists(
        session,
        "SELECT * FROM user_alert_preferences WHERE user_id = :uid",
        uid_param,
    )
    alerts = await _select_if_table_exists(
        session,
        "SELECT * FROM user_alert_entries WHERE user_id = :uid ORDER BY created_at DESC",
        uid_param,
    )
    posting_fields = await _select_if_table_exists(
        session,
        "SELECT * FROM posting_field_records WHERE user_id = :uid ORDER BY updated_at DESC",
        uid_param,
    )
    user_sessions = await _select_if_table_exists(
        session,
        "SELECT * FROM user_sessions WHERE user_id = :uid",
        uid_param,
    )
    model_calls = await _select_if_table_exists(
        session,
        "SELECT * FROM model_calls WHERE user_id = :uid",
        uid_param,
    )
    score_reuse_audit = await _select_if_table_exists(
        session,
        "SELECT * FROM score_reuse_audit WHERE user_id = :uid",
        uid_param,
    )
    wallet_ledger = await _select_if_table_exists(
        session,
        "SELECT * FROM wallet_ledger WHERE user_id = :uid",
        uid_param,
    )
    agent_signal_channels = await _select_if_table_exists(
        session,
        "SELECT * FROM agent_signal_channels WHERE user_id = :uid",
        uid_param,
    )
    agent_health_snapshots = await _select_if_table_exists(
        session,
        "SELECT * FROM agent_health_snapshots WHERE user_id = :uid",
        uid_param,
    )
    agent_dead_letter = await _select_if_table_exists(
        session,
        "SELECT * FROM agent_dead_letter WHERE user_id = :uid",
        uid_param,
    )

    return {
        "exported_at": datetime.now(UTC).isoformat(),
        "product": "Hireex",
        "user": {
            "id": str(uid),
            "email": getattr(current_user, "email", ""),
            "display_name": getattr(current_user, "display_name", None),
            "plan": getattr(current_user, "plan", "free"),
        },
        "profile_text": (
            files.get("config/candidate_profile.toml")
            or files.get("candidate_profile.toml")
        ),
        "cv_and_files": files,
        "settings": settings_rows[0] if settings_rows else None,
        "preferences": prefs,
        "discovery_schedule": schedules[0] if schedules else None,
        "discovery_attempts": attempts,
        "discovery_attempt_events": events,
        "job_scores": job_scores,
        "job_actions": user_job_actions,
        "alert_preferences": alert_prefs[0] if alert_prefs else None,
        "alerts": alerts,
        "posting_fields": posting_fields,
        "user_sessions": user_sessions,
        "model_calls": model_calls,
        "score_reuse_audit": score_reuse_audit,
        "wallet_ledger": wallet_ledger,
        "agent_signal_channels": agent_signal_channels,
        "agent_health_snapshots": agent_health_snapshots,
        "agent_dead_letter": agent_dead_letter,
    }


@router.delete("/data")
async def delete_all_user_data(
    payload: DeleteDataIn,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Delete all user-owned server data after verifying typed confirmation."""
    if payload.confirm.strip() != "DELETE":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Type "DELETE" to confirm permanent deletion of your data.',
        )

    uid = current_user.id
    uid_param = {"uid": _uid_bind(session, uid)}
    uid_str_param = {"uid": str(uid)}

    deleted_counts: dict[str, int] = {}
    deleted_counts["discovery_attempt_events"] = await _delete_if_table_exists(
        session,
        "DELETE FROM discovery_attempt_events WHERE attempt_id IN "
        "(SELECT id FROM discovery_attempts WHERE user_id = :uid)",
        uid_param,
    )
    deleted_counts["discovery_attempts"] = await _delete_if_table_exists(
        session,
        "DELETE FROM discovery_attempts WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["discovery_schedules"] = await _delete_if_table_exists(
        session,
        "DELETE FROM discovery_schedules WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["posting_field_records"] = await _delete_if_table_exists(
        session,
        "DELETE FROM posting_field_records WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["user_alert_entries"] = await _delete_if_table_exists(
        session,
        "DELETE FROM user_alert_entries WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["user_alert_preferences"] = await _delete_if_table_exists(
        session,
        "DELETE FROM user_alert_preferences WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["mail_delivery_attempts"] = await _delete_if_table_exists(
        session,
        "DELETE FROM mail_delivery_attempts WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["job_scores"] = await _delete_if_table_exists(
        session,
        "DELETE FROM job_scores WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["user_job_actions"] = await _delete_if_table_exists(
        session,
        "DELETE FROM user_job_actions WHERE user_id = :uid",
        uid_param,
    ) + await _delete_if_table_exists(
        session,
        "DELETE FROM job_user_actions WHERE user_id = :uid",
        uid_str_param,
    )
    deleted_counts["score_reuse_audit"] = await _delete_if_table_exists(
        session,
        "DELETE FROM score_reuse_audit WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["model_calls"] = await _delete_if_table_exists(
        session,
        "DELETE FROM model_calls WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["wallet_ledger"] = await _delete_if_table_exists(
        session,
        "DELETE FROM wallet_ledger WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["user_sessions"] = await _delete_if_table_exists(
        session,
        "DELETE FROM user_sessions WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["agent_signal_channels"] = await _delete_if_table_exists(
        session,
        "DELETE FROM agent_signal_channels WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["agent_health_snapshots"] = await _delete_if_table_exists(
        session,
        "DELETE FROM agent_health_snapshots WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["agent_dead_letter"] = await _delete_if_table_exists(
        session,
        "DELETE FROM agent_dead_letter WHERE user_id = :uid",
        uid_param,
    )
    deleted_counts["user_settings"] = await _delete_if_table_exists(
        session,
        "DELETE FROM user_settings WHERE user_id = :uid",
        uid_param,
    )

    # Remove per-user files (profile, CV, overrides, preferences) before commit so
    # any unexpected filesystem error aborts cleanly instead of reporting deleted=True.
    files_removed = 0
    root = _user_root(uid)
    if root.exists():
        files_removed = sum(1 for p in root.rglob("*") if p.is_file())
        shutil.rmtree(root)

    await session.commit()

    logger.info(
        "user_data.deleted user_id=%s files=%d counts=%s",
        uid,
        files_removed,
        deleted_counts,
    )
    return {
        "deleted": True,
        "deleted_counts": deleted_counts,
        "files_removed": files_removed,
    }


@router.get("/operator-visibility")
async def read_operator_visibility(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Plain-language disclosure of what operators can see plus any admin-started runs."""
    from core.admin.operator_service import get_user_operator_visibility

    return await get_user_operator_visibility(session, user_id=current_user.id)


__all__ = ["load_user_preferences_doc", "router", "save_user_preferences_doc"]
