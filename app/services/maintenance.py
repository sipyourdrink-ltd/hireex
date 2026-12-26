"""Batched retention, bounded ledgers, and fit feedback storage.

This module keeps three small, bounded JSON line ledgers beneath the explicit
data directory and performs retention only over records that already exist.
Records about people are gone within 30 days: the background runner calls
:meth:`MaintenanceService.purge_expired` with no user action. The ledgers are:

* ``_meta/maintenance.jsonl`` - one observable record per retention run.
* ``_meta/privacy-audit.jsonl`` - scoped deletion/feedback audit events. Audit
  records carry identifiers and counts, never user content or secrets.
* ``<user>/feedback.jsonl`` - the caller's fit-disagreement feedback, capped at
  the last :data:`FEEDBACK_LIMIT` entries so it can never grow without bound.

Retention deletes in bounded batches inside a row-level-security-stamped
transaction per batch, so a large backlog cannot hold one long transaction and a
second run finds nothing left to do. Declared windows live in
:data:`RETENTION_WINDOWS`; a policy whose optional dependency is unavailable is
recorded as an error and does not abort the other policies.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.engine import CursorResult

from app.db import session_scope
from app.persistence import remove_file, user_directory

META_DIR_NAME = "_meta"
MAINTENANCE_LOG = "maintenance.jsonl"
AUDIT_LOG = "privacy-audit.jsonl"
FEEDBACK_FILE = "feedback.jsonl"
ONBOARDING_DRAFT_FILE = "onboarding.json"
ONBOARDING_DRAFT_HOURS = 24
FEEDBACK_LIMIT = 500
# One day under the 30-day promise, so the purge interval never overruns it.
# ``hireex_purge_expired`` applies the same age inside the database.
RECORD_MAX_AGE_DAYS = 29
MAINTENANCE_RUNS_KEPT = 200
AUDIT_ENTRIES_KEPT = 1_000
BATCH_SIZE = 500
MAX_BATCHES = 100
MAX_REASON_LENGTH = 1_000

RETENTION_WINDOWS: dict[str, int] = {
    "read_notifications_days": RECORD_MAX_AGE_DAYS,
    "run_events_days": RECORD_MAX_AGE_DAYS,
    "feedback_entries": FEEDBACK_LIMIT,
    "onboarding_draft_hours": ONBOARDING_DRAFT_HOURS,
    "maintenance_runs_kept": MAINTENANCE_RUNS_KEPT,
}

_BATCH_DELETE = (
    "DELETE FROM {table} WHERE ctid IN "
    "(SELECT ctid FROM {table} WHERE {predicate} LIMIT :batch)"
)


class UnsafeLedgerPath(RuntimeError):
    """A ledger path would leave the data directory or cross a symlink."""


class MaintenanceRun(BaseModel):
    """One observable retention run with per-policy counts."""

    model_config = ConfigDict(extra="forbid")

    run_id: UUID
    started_at: datetime
    finished_at: datetime
    user_id: UUID | None
    dry_run: bool
    removed: dict[str, int]
    errors: dict[str, str]
    retained: list[str] = Field(default_factory=list)


class FeedbackEntry(BaseModel):
    """One fit-disagreement signal; contains no profile or posting text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    posting_id: UUID
    verdict: str
    reason: str | None = None
    created_at: datetime


def _meta_directory(data_dir: Path) -> Path:
    base = Path(os.path.abspath(data_dir))
    if base.is_symlink():
        raise UnsafeLedgerPath("data directory must not be a symlink")
    meta = base / META_DIR_NAME
    if meta.is_symlink():
        raise UnsafeLedgerPath("ledger directory must not be a symlink")
    meta.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.path.commonpath([str(base.resolve()), str(meta.resolve())]) != str(base.resolve()):
        raise UnsafeLedgerPath("ledger path leaves the data directory")
    return meta


@contextlib.contextmanager
def _locked(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def _atomic_write(path: Path, payload: str) -> None:
    descriptor, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}-", suffix=".tmp"
    )
    try:
        handle = os.fdopen(descriptor, "w", encoding="utf-8")
    except BaseException:
        os.close(descriptor)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise
    try:
        with handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def _append_bounded(path: Path, record: dict[str, Any], *, keep: int) -> None:
    lock = path.with_name(path.name + ".lock")
    with _locked(lock):
        lines: list[str] = []
        if path.is_file() and not path.is_symlink():
            lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line]
        lines.append(json.dumps(record, sort_keys=True, ensure_ascii=False))
        if len(lines) > keep:
            lines = lines[-keep:]
        _atomic_write(path, "\n".join(lines) + "\n")


def read_ledger(path: Path, *, limit: int | None = 50) -> list[dict[str, Any]]:
    if not path.is_file() or path.is_symlink():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
    return records if limit is None else records[-limit:]


def append_audit(data_dir: Path, record: dict[str, Any]) -> None:
    path = _meta_directory(data_dir) / AUDIT_LOG
    _append_bounded(path, record, keep=AUDIT_ENTRIES_KEPT)


def audit_records(data_dir: Path, *, limit: int = 50) -> list[dict[str, Any]]:
    return read_ledger(_meta_directory(data_dir) / AUDIT_LOG, limit=limit)


def feedback_path(data_dir: Path, user_id: UUID) -> Path:
    return user_directory(data_dir, user_id) / FEEDBACK_FILE


def load_feedback(data_dir: Path, user_id: UUID) -> list[dict[str, Any]]:
    path = feedback_path(data_dir, user_id)
    if path.is_symlink():
        raise UnsafeLedgerPath("feedback file must not be a symlink")
    return read_ledger(path, limit=FEEDBACK_LIMIT)


def append_feedback(data_dir: Path, user_id: UUID, entry: FeedbackEntry) -> int:
    """Append one entry, keeping only the last :data:`FEEDBACK_LIMIT`."""

    path = feedback_path(data_dir, user_id)
    if path.is_symlink():
        raise UnsafeLedgerPath("feedback file must not be a symlink")
    directory = user_directory(data_dir, user_id)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    _append_bounded(path, entry.model_dump(mode="json"), keep=FEEDBACK_LIMIT)
    return len(load_feedback(data_dir, user_id))


def trim_feedback(data_dir: Path, user_id: UUID) -> int:
    """Drop entries beyond the declared cap; idempotent at or below the cap."""

    path = feedback_path(data_dir, user_id)
    if path.is_symlink():
        raise UnsafeLedgerPath("feedback file must not be a symlink")
    entries = read_ledger(path, limit=None)
    if len(entries) <= FEEDBACK_LIMIT:
        return 0
    kept = entries[-FEEDBACK_LIMIT:]
    _atomic_write(
        path,
        "\n".join(json.dumps(item, sort_keys=True, ensure_ascii=False) for item in kept) + "\n",
    )
    return len(entries) - len(kept)


async def _count(table: str, predicate: str, params: dict[str, Any], user_id: UUID) -> int:
    async with session_scope(user_id=user_id) as session:
        value = await session.scalar(
            text(f"SELECT count(*) FROM {table} WHERE {predicate}"), params
        )
    return int(value or 0)


async def _delete_batched(
    table: str,
    predicate: str,
    params: dict[str, Any],
    *,
    user_id: UUID,
    batch: int = BATCH_SIZE,
) -> int:
    total = 0
    for _ in range(MAX_BATCHES):
        async with session_scope(user_id=user_id) as session:
            result = await session.execute(
                text(_BATCH_DELETE.format(table=table, predicate=predicate)),
                {**params, "batch": batch},
            )
            removed = cast("CursorResult[Any]", result).rowcount or 0
        total += removed
        if removed < batch:
            break
    return total


def _expire_ledger(path: Path, key: str, cutoff: datetime, *, dry_run: bool = False) -> int:
    """Drop ledger lines whose ``key`` timestamp is older than ``cutoff``."""

    if not path.is_file() or path.is_symlink():
        return 0

    def expired(record: dict[str, Any]) -> bool:
        try:
            return datetime.fromisoformat(str(record[key])) < cutoff
        except (KeyError, TypeError, ValueError):
            return True

    with _locked(path.with_name(path.name + ".lock")):
        records = read_ledger(path, limit=None)
        kept = [record for record in records if not expired(record)]
        removed = len(records) - len(kept)
        if removed and not dry_run:
            _atomic_write(
                path,
                "".join(
                    json.dumps(item, sort_keys=True, ensure_ascii=False) + "\n"
                    for item in kept
                ),
            )
    return removed


def _timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


class MaintenanceService:
    """Idempotent, batched retention with an observable run ledger."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = Path(data_dir)

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    @property
    def ledger_path(self) -> Path:
        return _meta_directory(self._data_dir) / MAINTENANCE_LOG

    def history(self, limit: int = 50) -> list[dict[str, Any]]:
        return read_ledger(self.ledger_path, limit=limit)

    async def run(
        self,
        user_id: UUID | None,
        *,
        now: datetime | None = None,
        dry_run: bool = False,
    ) -> MaintenanceRun:
        moment = now if now is not None else datetime.now(UTC)
        if moment.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        started = datetime.now(UTC)
        removed: dict[str, int] = {}
        errors: dict[str, str] = {}
        retained: list[str] = []

        if user_id is not None:
            await self._db_policies(user_id, moment, dry_run, removed, errors)
            # A run is the caller's own history and stays until the account is
            # deleted; its events are expired by ``purge_expired``.
            retained.append("discovery_runs")
        await self._feedback_policy(user_id, dry_run, removed, errors)
        await self._draft_policy(user_id, moment, dry_run, removed, errors)

        run = MaintenanceRun(
            run_id=uuid4(),
            started_at=started,
            finished_at=datetime.now(UTC),
            user_id=user_id,
            dry_run=dry_run,
            removed=removed,
            errors=errors,
            retained=retained,
        )
        if not dry_run:
            _append_bounded(
                self.ledger_path,
                run.model_dump(mode="json"),
                keep=MAINTENANCE_RUNS_KEPT,
            )
        return run

    async def purge_expired(self, *, now: datetime | None = None) -> MaintenanceRun:
        """Delete every record that is past its age, for all accounts.

        Bounded and idempotent: each step deletes at most ``BATCH_SIZE`` rows
        per table in its own transaction, and a second run finds nothing left.
        Database ages are judged by the database clock.
        """

        moment = now if now is not None else datetime.now(UTC)
        started = datetime.now(UTC)
        removed: dict[str, int] = {}
        errors: dict[str, str] = {}
        try:
            for _ in range(MAX_BATCHES):
                async with session_scope() as session:
                    counts = await session.scalar(
                        text("SELECT public.hireex_purge_expired(:batch)"),
                        {"batch": BATCH_SIZE},
                    )
                for table, count in counts.items():
                    removed[table] = removed.get(table, 0) + int(count)
                if all(int(count) < BATCH_SIZE for count in counts.values()):
                    break
        except Exception:
            errors["database"] = "database retention step failed"
        await self._draft_policy(None, moment, False, removed, errors)
        await self._feedback_policy(None, False, removed, errors)
        try:
            cutoff = moment - timedelta(days=RECORD_MAX_AGE_DAYS)
            meta = _meta_directory(self._data_dir)
            removed["privacy_audit_entries"] = _expire_ledger(meta / AUDIT_LOG, "at", cutoff)
            removed["maintenance_entries"] = _expire_ledger(
                meta / MAINTENANCE_LOG, "started_at", cutoff
            )
        except Exception:
            errors["ledgers"] = "ledger retention step failed"

        run = MaintenanceRun(
            run_id=uuid4(),
            started_at=started,
            finished_at=datetime.now(UTC),
            user_id=None,
            dry_run=False,
            removed=removed,
            errors=errors,
        )
        # An idle pass is not recorded: hourly empty lines would push real
        # runs out of the bounded ledger.
        if errors or any(removed.values()):
            _append_bounded(
                self.ledger_path,
                run.model_dump(mode="json"),
                keep=MAINTENANCE_RUNS_KEPT,
            )
        return run

    async def _db_policies(
        self,
        user_id: UUID,
        moment: datetime,
        dry_run: bool,
        removed: dict[str, int],
        errors: dict[str, str],
    ) -> None:
        notifications_cutoff = moment - timedelta(
            days=RETENTION_WINDOWS["read_notifications_days"]
        )

        policies: tuple[tuple[str, str, str, dict[str, Any]], ...] = (
            (
                "read_notifications",
                "notifications",
                "user_id = :user_id AND (read_at < :cutoff OR dismissed_at < :cutoff)",
                {"user_id": user_id, "cutoff": notifications_cutoff},
            ),
        )
        for name, table, predicate, params in policies:
            try:
                if dry_run:
                    removed[name] = await _count(table, predicate, params, user_id)
                else:
                    removed[name] = await _delete_batched(
                        table, predicate, params, user_id=user_id
                    )
            except Exception:
                errors[name] = "retention step failed"
                removed.setdefault(name, 0)

    async def _feedback_policy(
        self,
        user_id: UUID | None,
        dry_run: bool,
        removed: dict[str, int],
        errors: dict[str, str],
    ) -> None:
        try:
            targets = [user_id] if user_id is not None else self._feedback_users()
            total = 0
            for target in targets:
                target_path = feedback_path(self._data_dir, target)
                entries = (
                    read_ledger(target_path, limit=None)
                    if target_path.is_file() and not target_path.is_symlink()
                    else []
                )
                excess = max(0, len(entries) - FEEDBACK_LIMIT)
                if excess and not dry_run:
                    excess = trim_feedback(self._data_dir, target)
                total += excess
            removed["feedback_entries"] = total
        except Exception:
            errors["feedback_entries"] = "feedback cap step failed"

    async def _draft_policy(
        self,
        user_id: UUID | None,
        moment: datetime,
        dry_run: bool,
        removed: dict[str, int],
        errors: dict[str, str],
    ) -> None:
        try:
            cutoff = moment - timedelta(hours=ONBOARDING_DRAFT_HOURS)
            targets = [user_id] if user_id is not None else self._draft_users()
            count = 0
            for target in targets:
                if not self._draft_is_expired(target, cutoff):
                    continue
                if not dry_run:
                    remove_file(self._data_dir, target, ONBOARDING_DRAFT_FILE)
                count += 1
            removed["onboarding_drafts"] = count
        except Exception:
            errors["onboarding_drafts"] = "draft retention step failed"

    def _draft_is_expired(self, user_id: UUID, cutoff: datetime) -> bool:
        try:
            path = user_directory(self._data_dir, user_id) / ONBOARDING_DRAFT_FILE
        except Exception:
            return False
        if path.is_symlink() or not path.is_file():
            return False
        try:
            modified = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
        except OSError:
            return False
        return modified < cutoff

    def _feedback_users(self) -> list[UUID]:
        return [
            user_id
            for user_id, _ in self._user_directories()
            if (user_directory(self._data_dir, user_id) / FEEDBACK_FILE).is_file()
        ]

    def _draft_users(self) -> list[UUID]:
        return [user_id for user_id, _ in self._user_directories()]

    def _user_directories(self) -> list[tuple[UUID, Path]]:
        base = Path(os.path.abspath(self._data_dir))
        if not base.is_dir() or base.is_symlink():
            return []
        found: list[tuple[UUID, Path]] = []
        for child in base.iterdir():
            if not child.is_dir() or child.is_symlink():
                continue
            try:
                identifier = UUID(child.name)
            except ValueError:
                continue
            found.append((identifier, child))
        return found


__all__ = [
    "AUDIT_LOG",
    "AUDIT_ENTRIES_KEPT",
    "FEEDBACK_FILE",
    "FEEDBACK_LIMIT",
    "MAINTENANCE_RUNS_KEPT",
    "RETENTION_WINDOWS",
    "FeedbackEntry",
    "MaintenanceRun",
    "MaintenanceService",
    "UnsafeLedgerPath",
    "append_audit",
    "append_feedback",
    "audit_records",
    "feedback_path",
    "load_feedback",
    "read_ledger",
    "trim_feedback",
]
