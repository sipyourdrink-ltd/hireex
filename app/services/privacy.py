"""Per-user privacy: redacted export, typed deletion, feedback, retention.

Everything a caller can read or remove is selected by the identity stamped on
the transaction, never by a client-supplied user id. The export is built from
the caller's own profile, settings, scores, job actions/events, notifications,
discovery and agent data, session metadata and feedback. Two kinds of secret are
excluded by construction:

* the model settings file (``llm.json``) that holds an own-key API key is never
  read; the export additionally drops any key whose name looks secret-bearing,
* CV bytes are never stored; the onboarding draft (which may hold pasted CV
  text) is not exported, and deletion removes it with the rest of the user's
  directory.

Deletion removes the user's files, then erases the account in one database
transaction (``hireex_erase_account``): every user-owned row, the sign-in
tokens, sessions and invitations, and the address wherever it was written.
What remains is named in ``retained`` with the reason. The installation owner
keeps an empty identity row, because local single-user mode is that row. Every
deletion writes a scoped audit record containing the user id and counts only.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import select, text

from app.db import session_scope
from app.profile_store import ProfileStore
from app.requirement_evidence import export_user_evidence
from app.services.maintenance import (
    FEEDBACK_LIMIT,
    FeedbackEntry,
    MaintenanceRun,
    MaintenanceService,
    UnsafeLedgerPath,
    append_audit,
    append_feedback,
    load_feedback,
)
from app.services.notifications import withheld_notices
from app.settings_store import SettingsStore
from app.tables.agent_data import (
    AgentProbeRow,
    AgentQueryRow,
    AgentSignalRow,
    HuntResultRow,
    WatchedCompanyRow,
)
from app.tables.discovery import DiscoveryRunRow, RunEventRow
from app.tables.identity import User, UserSession
from app.tables.jobs import JobPostingRow
from app.tables.notifications import NotificationPreferencesRow, NotificationRow
from app.tables.profile import UserProfileRow
from app.tables.scoring import JobScoreRow
from app.tables.settings import UserSettingsRow
from domain.job_query import listed_conditions
from domain.profile import sanitize_profile
from domain.sources.removed import REMOVED_REASON

EXPORT_FORMAT_VERSION = 1
DELETE_CONFIRMATION = "DELETE MY DATA"
MAX_EXPORT_ROWS = 50_000

_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "cookie",
        "credential",
        "credentials",
        "password",
        "private_key",
        "secret",
        "session_token",
        "token",
        "token_hash",
    }
)

RETAINED_OWNER = (
    "The installation owner record stays, without an email address, so the "
    "installation keeps working."
)
RETAINED_AUDIT = (
    "Administration log entries name the account by a random id only. They are "
    "removed within 30 days."
)
RETAINED_DELETION_RECORD = (
    "A record of this deletion holds the account id and counts, no email. It is "
    "removed within 30 days."
)

_REASON_CONTROL = frozenset(chr(code) for code in range(32)) | {chr(127)}


class UnknownFeedbackJob(LookupError):
    """The feedback names a posting that is not visible to the caller."""

    def __init__(self, posting_id: UUID) -> None:
        super().__init__(f"job posting {posting_id} does not exist")
        self.posting_id = posting_id


class FeedbackRequest(BaseModel):
    """Fit disagreement on one posting; no posting or profile text is stored."""

    model_config = ConfigDict(extra="forbid")

    posting_id: UUID
    verdict: str
    reason: str | None = None

    @field_validator("verdict")
    @classmethod
    def _verdict(cls, value: str) -> str:
        if value not in ("fit", "not_fit"):
            raise ValueError("verdict must be fit or not_fit")
        return value

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        if len(cleaned) > 1_000:
            raise ValueError("reason must be at most 1000 characters")
        if any(character in _REASON_CONTROL for character in cleaned):
            raise ValueError("reason must not contain control characters")
        return cleaned


class FeedbackResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stored: bool
    total: int
    limit: int = FEEDBACK_LIMIT


class DeletionResult(BaseModel):
    """What was actually removed, and what stays and why."""

    model_config = ConfigDict(extra="forbid")

    user_id: UUID
    deleted: dict[str, int]
    retained: dict[str, str]
    files_removed: bool
    audit_id: UUID
    deleted_at: datetime


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _redact(item)
            for key, item in value.items()
            if not (isinstance(key, str) and key.lower() in _SENSITIVE_KEYS)
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _model_row(row: Any) -> dict[str, Any]:
    return {
        column.name: getattr(row, column.name)
        for column in row.__table__.columns
        if column.name not in {"token_hash", "model_config_fingerprint"}
    }


def _session_row(row: UserSession) -> dict[str, Any]:
    return {
        "id": row.id,
        "created_at": row.created_at,
        "expires_at": row.expires_at,
        "revoked_at": row.revoked_at,
        "active": row.is_active(),
    }


def remove_user_files(data_dir: Path, user_id: UUID) -> bool:
    """Remove the caller's whole per-user directory, or report it absent."""

    base = Path(os.path.abspath(data_dir))
    if base.is_symlink():
        raise UnsafeLedgerPath("data directory must not be a symlink")
    target = base / str(user_id)
    if target.is_symlink():
        raise UnsafeLedgerPath("user directory must not be a symlink")
    if not target.exists():
        return False
    if os.path.commonpath([str(base.resolve()), str(target.resolve())]) != str(base.resolve()):
        raise UnsafeLedgerPath("user directory leaves the data directory")
    shutil.rmtree(target)
    return True


class PrivacyService:
    """The caller's own export, deletion, feedback, and retention entrypoint."""

    def __init__(
        self,
        data_dir: Path,
        settings_store: SettingsStore,
        profile_store: ProfileStore,
    ) -> None:
        self._data_dir = Path(data_dir)
        self._settings = settings_store
        self._profile = profile_store

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    async def export(self, user_id: UUID) -> dict[str, Any]:
        feedback = await asyncio.to_thread(load_feedback, self._data_dir, user_id)
        async with session_scope(user_id=user_id) as session:
            email = await session.scalar(select(User.email).where(User.id == user_id))
            observation_rows = (
                await session.execute(
                    text(
                        "SELECT posting_id, canonical_url, observed_at, observation "
                        "FROM posting_observations WHERE user_id = :user_id "
                        "ORDER BY observed_at, posting_id, digest LIMIT :limit"
                    ),
                    {"user_id": user_id, "limit": MAX_EXPORT_ROWS},
                )
            ).mappings().all()
            profile_row = await session.get(UserProfileRow, user_id)
            settings_row = await session.get(UserSettingsRow, user_id)
            score_rows = (
                await session.scalars(
                    select(JobScoreRow)
                    .where(JobScoreRow.user_id == user_id)
                    .limit(MAX_EXPORT_ROWS)
                )
            ).all()
            state_rows = (
                await session.execute(
                    text(
                        "SELECT posting_id, action, archived, note, reason, updated_at "
                        "FROM user_job_states WHERE user_id = :user_id "
                        "ORDER BY updated_at LIMIT :limit"
                    ),
                    {"user_id": user_id, "limit": MAX_EXPORT_ROWS},
                )
            ).mappings().all()
            event_rows = (
                await session.execute(
                    text(
                        "SELECT id, posting_id, previous_action, action, "
                        "previous_archived, archived, reason, note, created_at "
                        "FROM user_job_events WHERE user_id = :user_id "
                        "ORDER BY id LIMIT :limit"
                    ),
                    {"user_id": user_id, "limit": MAX_EXPORT_ROWS},
                )
            ).mappings().all()
            preferences = await session.get(NotificationPreferencesRow, user_id)
            notification_rows = (
                await session.scalars(
                    select(NotificationRow)
                    .where(NotificationRow.user_id == user_id)
                    .order_by(NotificationRow.created_at)
                    .limit(MAX_EXPORT_ROWS)
                )
            ).all()
            run_rows = (
                await session.scalars(
                    select(DiscoveryRunRow)
                    .where(DiscoveryRunRow.user_id == user_id)
                    .order_by(DiscoveryRunRow.created_at)
                    .limit(MAX_EXPORT_ROWS)
                )
            ).all()
            run_event_rows = (
                await session.scalars(
                    select(RunEventRow)
                    .where(RunEventRow.user_id == user_id)
                    .order_by(RunEventRow.run_id, RunEventRow.sequence)
                    .limit(MAX_EXPORT_ROWS)
                )
            ).all()
            company_rows = (
                await session.scalars(
                    select(WatchedCompanyRow).where(WatchedCompanyRow.user_id == user_id)
                )
            ).all()
            query_rows = (
                await session.scalars(
                    select(AgentQueryRow).where(AgentQueryRow.user_id == user_id)
                )
            ).all()
            probe_rows = (
                await session.scalars(
                    select(AgentProbeRow).where(AgentProbeRow.user_id == user_id)
                )
            ).all()
            result_rows = (
                await session.scalars(
                    select(HuntResultRow).where(HuntResultRow.user_id == user_id)
                )
            ).all()
            signal_rows = (
                await session.scalars(
                    select(AgentSignalRow).where(AgentSignalRow.user_id == user_id)
                )
            ).all()
            session_rows = (
                await session.scalars(
                    select(UserSession)
                    .where(UserSession.user_id == user_id)
                    .order_by(UserSession.created_at)
                )
            ).all()
            posting_ids = sorted(
                {row["posting_id"] for row in state_rows}
                | {row.posting_id for row in event_rows}
                | {row.posting_id for row in score_rows}
                | {row.posting_id for row in result_rows}
                | {row["posting_id"] for row in observation_rows}
                | {UUID(str(entry["posting_id"])) for entry in feedback}
            )
            # A removed employer's listing is not handed out again: its link, credit
            # and claims go. The title and name stay, because the records of what
            # this person did mean nothing without them.
            withheld: set[UUID] = set()
            listed = listed_conditions(JobPostingRow)
            if posting_ids and listed:
                withheld = set(posting_ids) - set(
                    await session.scalars(
                        select(JobPostingRow.id).where(JobPostingRow.id.in_(posting_ids), *listed)
                    )
                )
            hidden_notices: set[UUID] = set()
            for notice in withheld_notices():
                hidden_notices |= set(
                    await session.scalars(
                        select(NotificationRow.id).where(
                            NotificationRow.user_id == user_id, notice
                        )
                    )
                )
            postings: dict[str, dict[str, Any]] = {}
            if posting_ids:
                for posting in (
                    await session.scalars(
                        select(JobPostingRow).where(JobPostingRow.id.in_(posting_ids))
                    )
                ).all():
                    postings[str(posting.id)] = {
                        "id": posting.id,
                        "title": posting.title,
                        "company": posting.company,
                        "source": posting.source,
                        "attribution": posting.attribution,
                        "url": posting.url,
                    }
                    if posting.id in withheld:
                        postings[str(posting.id)].update(
                            attribution=None, url=None, withheld=REMOVED_REASON
                        )

        observations: list[dict[str, Any]] = []
        for row in observation_rows:
            if row["posting_id"] in withheld:
                continue
            posting_credit = postings[str(row["posting_id"])]
            observations.append(
                {
                    **dict(row),
                    "source": posting_credit["source"],
                    "attribution": posting_credit["attribution"],
                    "url": row["canonical_url"],
                }
            )
        evidence = await asyncio.to_thread(export_user_evidence, self._data_dir, user_id)
        states = [
            {**dict(row), "posting": postings.get(str(row["posting_id"]))}
            for row in state_rows
        ]
        profile_document: dict[str, Any] | None = None
        if profile_row is not None:
            profile_document = sanitize_profile(profile_row.document).model_dump(mode="json")

        document: dict[str, Any] = {
            "format_version": EXPORT_FORMAT_VERSION,
            "exported_at": datetime.now(UTC),
            "account": {"user_id": user_id, "email": email},
            "postings": list(postings.values()),
            "posting_observations": observations,
            "profile": {
                "version": int(profile_row.version) if profile_row is not None else 0,
                "document": profile_document,
            },
            "settings": (
                settings_row.document if settings_row is not None else None
            ),
            "scores": [_model_row(row) for row in score_rows],
            "job_actions": {
                "states": states,
                "events": [dict(row) for row in event_rows],
            },
            "notifications": {
                "preferences": (
                    _model_row(preferences) if preferences is not None else None
                ),
                "items": [
                    _model_row(row)
                    | (
                        {"title": f"Withheld: {REMOVED_REASON}", "body": "", "link": None}
                        if row.id in hidden_notices
                        else {}
                    )
                    for row in notification_rows
                ],
            },
            "discovery": {
                "runs": [_model_row(row) for row in run_rows],
                "events": [_model_row(row) for row in run_event_rows],
            },
            "agent_data": {
                "watched_companies": [_model_row(row) for row in company_rows],
                "queries": [_model_row(row) for row in query_rows],
                "probes": [_model_row(row) for row in probe_rows],
                "results": [
                    _model_row(row) | ({"url": None} if row.posting_id in withheld else {})
                    for row in result_rows
                ],
                "signals": [_model_row(row) for row in signal_rows],
            },
            "sessions": [_session_row(row) for row in session_rows],
            "feedback": feedback,
            "requirement_evidence": evidence,
        }
        document["meta"] = {
            "sections": {
                "profile": 1 if profile_document is not None else 0,
                "settings": 1 if settings_row is not None else 0,
                "scores": len(score_rows),
                "job_states": len(state_rows),
                "job_events": len(event_rows),
                "notifications": len(notification_rows),
                "discovery_runs": len(run_rows),
                "discovery_events": len(run_event_rows),
                "postings": len(postings),
                "posting_observations": len(observations),
                "feedback": len(feedback),
                "requirement_evidence": len(evidence),
                "sessions": len(session_rows),
            },
            "secrets_included": False,
        }
        return cast(dict[str, Any], _redact(jsonable_encoder(document)))

    async def delete(self, user_id: UUID, *, confirm: str) -> DeletionResult:
        confirmation_error = _confirmation_error(confirm)
        if confirmation_error is not None:
            raise ValueError(confirmation_error)

        files_removed = await asyncio.to_thread(remove_user_files, self._data_dir, user_id)
        async with session_scope(user_id=user_id) as session:
            outcome = await session.scalar(text("SELECT public.hireex_erase_account()"))
        deleted = {str(table): int(count) for table, count in outcome["deleted"].items()}
        retained = {"privacy-audit.jsonl": RETAINED_DELETION_RECORD}
        if outcome["owner_kept"]:
            retained["users"] = RETAINED_OWNER
        if outcome["audit_events"]:
            retained["audit_events"] = RETAINED_AUDIT

        audit_id = uuid4()
        record = {
            "audit_id": str(audit_id),
            "action": "account_deleted",
            "user_id": str(user_id),
            "at": datetime.now(UTC).isoformat(),
            "deleted": deleted,
            "retained": sorted(retained),
            "files_removed": files_removed,
        }
        await asyncio.to_thread(append_audit, self._data_dir, record)
        return DeletionResult(
            user_id=user_id,
            deleted=deleted,
            retained=retained,
            files_removed=files_removed,
            audit_id=audit_id,
            deleted_at=datetime.now(UTC),
        )

    async def add_feedback(self, user_id: UUID, request: FeedbackRequest) -> FeedbackResult:
        async with session_scope(user_id=user_id) as session:
            posting = await session.get(JobPostingRow, request.posting_id)
        if posting is None:
            raise UnknownFeedbackJob(request.posting_id)
        entry = FeedbackEntry(
            posting_id=request.posting_id,
            verdict=request.verdict,
            reason=request.reason,
            created_at=datetime.now(UTC),
        )
        total = await asyncio.to_thread(
            append_feedback, self._data_dir, user_id, entry
        )
        return FeedbackResult(stored=True, total=total)

    async def feedback(self, user_id: UUID) -> list[dict[str, Any]]:
        return await asyncio.to_thread(load_feedback, self._data_dir, user_id)

    async def run_retention(
        self, user_id: UUID, *, now: datetime | None = None
    ) -> MaintenanceRun:
        service = MaintenanceService(self._data_dir)
        return await service.run(user_id, now=now)


def _confirmation_error(confirm: object) -> str | None:
    if confirm != DELETE_CONFIRMATION:
        return f"type {DELETE_CONFIRMATION!r} to confirm deletion"
    return None


def validate_confirmation(confirm: object) -> None:
    error = _confirmation_error(confirm)
    if error is not None:
        raise ValueError(error)


__all__ = [
    "DELETE_CONFIRMATION",
    "DeletionResult",
    "EXPORT_FORMAT_VERSION",
    "FeedbackRequest",
    "FeedbackResult",
    "PrivacyService",
    "UnknownFeedbackJob",
    "remove_user_files",
    "validate_confirmation",
]
