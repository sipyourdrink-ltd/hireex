"""Database-backed per-user candidate profile with an atomic TOML mirror.

The database row is the source of truth and every read starts from it. Updates
validate the merged typed profile, then take the same per-user advisory lock used
by settings, read the committed version, check the caller's expected version,
upsert the sanitized document, atomically rewrite the per-user TOML mirror, and
only then commit. Any failure rolls the transaction back and rebuilds the mirror
from the currently committed row while holding that lock, so the file never
claims a version the database rejected.

Before each non-first committed write, the previously committed sanitized
profile is preserved as ``profile.bak.toml`` with the same atomic ``0600``
primitive; first writes and dry runs never create a backup, and conflict paths
never touch an existing one.

The stored document, the mirror, and the backup are always produced from
:class:`~domain.profile.CandidateProfile`, so health, psychological, and
personality material can never be persisted, backed up, or returned even if it
arrived in an imported TOML document. File paths contain only the validated UUID
and fixed file names; no private value becomes a path component.
"""

from __future__ import annotations

import logging
import tomllib
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.persistence import (
    UnsafeDataPath,
    atomic_write_bytes,
    remove_file,
    user_directory,
    validate_user_id,
)
from app.tables.profile import UserProfileRow
from domain.profile import (
    CandidateProfile,
    ProfilePatch,
    apply_profile_patch,
    profile_diff,
    profile_to_toml,
    sanitize_profile,
)

MAX_PROFILE_BYTES = 64 * 1024
MIRROR_FILE_NAME = "profile.toml"
BACKUP_FILE_NAME = "profile.bak.toml"

logger = logging.getLogger("hireex.profile")


UnsafeProfilePath = UnsafeDataPath
"""The TOML mirror path would leave the data directory or cross a symlink."""


class ProfileLimitError(ValueError):
    """A serialized profile or TOML document exceeds the 64 KiB cap."""


class ProfileTomlError(ValueError):
    """The supplied raw TOML document could not be parsed."""


class ProfileVersionConflict(RuntimeError):
    """The caller's expected version is older than the committed version."""

    def __init__(self, expected: int, current: int) -> None:
        super().__init__("profile version conflict")
        self.expected = expected
        self.current = current


class ProfileSnapshot(BaseModel):
    """The caller's sanitized profile and its current version."""

    model_config = ConfigDict(extra="forbid")

    profile: CandidateProfile
    version: int


class ProfileImportResult(BaseModel):
    """Dry-run diff or committed result of a raw TOML import."""

    model_config = ConfigDict(extra="forbid")

    dry_run: bool
    applied: bool
    changed: list[str]
    diff: dict[str, dict[str, Any]]
    version_before: int
    version: int
    profile: CandidateProfile


def _atomic_write_toml(data_dir: Path, user_id: UUID, payload: str) -> None:
    atomic_write_bytes(data_dir, user_id, MIRROR_FILE_NAME, payload.encode("utf-8"))


def _atomic_write_backup(data_dir: Path, user_id: UUID, payload: str) -> None:
    atomic_write_bytes(data_dir, user_id, BACKUP_FILE_NAME, payload.encode("utf-8"))


class ProfileStore:
    """Database truth plus an atomic, sanitized TOML mirror per user."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = Path(data_dir)
        if self._data_dir.is_symlink():
            raise UnsafeProfilePath("data directory must not be a symlink")

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    def mirror_path(self, user_id: UUID) -> Path:
        return user_directory(self._data_dir, user_id) / MIRROR_FILE_NAME

    async def get(self, user_id: UUID) -> ProfileSnapshot:
        identifier = validate_user_id(user_id)
        row = await self._read_committed(identifier)
        if row is None:
            return ProfileSnapshot(profile=CandidateProfile(), version=0)
        profile, version = row
        return ProfileSnapshot(profile=profile, version=version)

    async def update(
        self,
        user_id: UUID,
        patch: ProfilePatch,
        expected_version: int | None = None,
    ) -> ProfileSnapshot:
        identifier = validate_user_id(user_id)
        expected = expected_version if expected_version is not None else patch.expected_version
        try:
            async with session_scope(user_id=identifier) as session:
                current_profile, current_version, existed = await self._locked_current(
                    session, identifier
                )
                self._check_version(expected, current_version)
                updated = apply_profile_patch(current_profile, patch)
                return await self._write(
                    session,
                    identifier,
                    updated,
                    current_version,
                    previous_profile=current_profile if existed else None,
                )
        except BaseException:
            await self._restore_from_database(identifier)
            raise

    async def replace(
        self,
        user_id: UUID,
        profile: CandidateProfile,
        expected_version: int | None = None,
    ) -> ProfileSnapshot:
        identifier = validate_user_id(user_id)
        try:
            async with session_scope(user_id=identifier) as session:
                current_profile, current_version, existed = await self._locked_current(
                    session, identifier
                )
                self._check_version(expected_version, current_version)
                return await self._write(
                    session,
                    identifier,
                    profile,
                    current_version,
                    previous_profile=current_profile if existed else None,
                )
        except BaseException:
            await self._restore_from_database(identifier)
            raise

    async def export_toml(self, user_id: UUID) -> tuple[str, int]:
        snapshot = await self.get(user_id)
        rendered = profile_to_toml(snapshot.profile, version=snapshot.version)
        if len(rendered.encode("utf-8")) > MAX_PROFILE_BYTES:
            raise ProfileLimitError("serialized profile exceeds 64 KiB")
        return rendered, snapshot.version

    async def import_toml(
        self,
        user_id: UUID,
        toml_text: str,
        *,
        dry_run: bool = True,
        expected_version: int | None = None,
    ) -> ProfileImportResult:
        identifier = validate_user_id(user_id)
        if len(toml_text.encode("utf-8")) > MAX_PROFILE_BYTES:
            raise ProfileLimitError("TOML document exceeds 64 KiB")
        try:
            parsed = tomllib.loads(toml_text)
        except tomllib.TOMLDecodeError:
            raise ProfileTomlError("TOML document is invalid") from None
        candidate = sanitize_profile(parsed)

        if dry_run:
            current = await self.get(identifier)
            diff = profile_diff(current.profile, candidate)
            return ProfileImportResult(
                dry_run=True,
                applied=False,
                changed=sorted(diff),
                diff=diff,
                version_before=current.version,
                version=current.version,
                profile=current.profile,
            )

        try:
            async with session_scope(user_id=identifier) as session:
                current_profile, current_version, existed = await self._locked_current(
                    session, identifier
                )
                self._check_version(expected_version, current_version)
                diff = profile_diff(current_profile, candidate)
                snapshot = await self._write(
                    session,
                    identifier,
                    candidate,
                    current_version,
                    previous_profile=current_profile if existed else None,
                )
                return ProfileImportResult(
                    dry_run=False,
                    applied=True,
                    changed=sorted(diff),
                    diff=diff,
                    version_before=current_version,
                    version=snapshot.version,
                    profile=snapshot.profile,
                )
        except BaseException:
            await self._restore_from_database(identifier)
            raise

    @staticmethod
    def _check_version(expected: int | None, current: int) -> None:
        if expected is not None and expected != current:
            raise ProfileVersionConflict(expected, current)

    async def _locked_current(
        self, session: AsyncSession, user_id: UUID
    ) -> tuple[CandidateProfile, int, bool]:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:user_id))"),
            {"user_id": str(user_id)},
        )
        row = await session.get(UserProfileRow, user_id)
        if row is None:
            return CandidateProfile(), 0, False
        return sanitize_profile(row.document), int(row.version), True

    async def _write(
        self,
        session: AsyncSession,
        user_id: UUID,
        profile: CandidateProfile,
        current_version: int,
        *,
        previous_profile: CandidateProfile | None,
    ) -> ProfileSnapshot:
        new_version = current_version + 1
        document = profile.model_dump(mode="json")
        statement = pg_insert(UserProfileRow).values(
            user_id=user_id, document=document, version=new_version
        )
        statement = statement.on_conflict_do_update(
            index_elements=["user_id"],
            set_={
                "document": document,
                "version": new_version,
                "updated_at": func.now(),
            },
        )
        await session.execute(statement)
        if previous_profile is not None:
            backup = profile_to_toml(previous_profile, version=current_version)
            if len(backup.encode("utf-8")) > MAX_PROFILE_BYTES:
                raise ProfileLimitError("serialized profile exceeds 64 KiB")
            _atomic_write_backup(self._data_dir, user_id, backup)
        rendered = profile_to_toml(profile, version=new_version)
        if len(rendered.encode("utf-8")) > MAX_PROFILE_BYTES:
            raise ProfileLimitError("serialized profile exceeds 64 KiB")
        _atomic_write_toml(self._data_dir, user_id, rendered)
        return ProfileSnapshot(profile=profile, version=new_version)

    async def _read_committed(self, user_id: UUID) -> tuple[CandidateProfile, int] | None:
        async with session_scope(user_id=user_id) as session:
            row = await session.get(UserProfileRow, user_id)
            if row is None:
                return None
            return sanitize_profile(row.document), int(row.version)

    async def _restore_from_database(self, user_id: UUID) -> None:
        """Make the TOML mirror match the currently committed row."""

        try:
            async with session_scope(user_id=user_id) as session:
                await session.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:user_id))"),
                    {"user_id": str(user_id)},
                )
                row = await session.get(UserProfileRow, user_id)
                if row is None:
                    remove_file(self._data_dir, user_id, MIRROR_FILE_NAME)
                else:
                    profile = sanitize_profile(row.document)
                    rendered = profile_to_toml(profile, version=int(row.version))
                    _atomic_write_toml(self._data_dir, user_id, rendered)
        except BaseException:
            logger.warning("profile mirror restore failed; the database remains authoritative")
