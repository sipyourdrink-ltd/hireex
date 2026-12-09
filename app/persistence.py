"""Safe per-user atomic file persistence.

Every path is derived from a validated UUID beneath an explicit data directory.
Directory and file symlinks are refused, resolved paths must stay under the data
directory, and writes create a sibling temporary file with mode ``0600``,
``fsync`` it, replace the target atomically, and ``fsync`` the directory. The
same primitives support both the settings JSON mirror and the profile TOML
mirror without sharing one file name.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from uuid import UUID


class UnsafeDataPath(RuntimeError):
    """A persistent path would leave the data directory or cross a symlink."""


def validate_user_id(user_id: object) -> UUID:
    if not isinstance(user_id, UUID):
        raise UnsafeDataPath("user id must be a UUID")
    return user_id


def user_directory(data_dir: Path, user_id: object) -> Path:
    base = Path(os.path.abspath(data_dir))
    if base.is_symlink():
        raise UnsafeDataPath("data directory must not be a symlink")
    identifier = validate_user_id(user_id)
    directory = base / str(identifier)
    if directory.is_symlink():
        raise UnsafeDataPath("user directory must not be a symlink")
    return directory


def ensure_user_directory(data_dir: Path, user_id: object) -> Path:
    base = Path(os.path.abspath(data_dir))
    if base.is_symlink():
        raise UnsafeDataPath("data directory must not be a symlink")
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = user_directory(base, user_id)
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink():
        raise UnsafeDataPath("user directory must not be a symlink")
    if os.path.commonpath([str(base.resolve()), str(directory.resolve())]) != str(base.resolve()):
        raise UnsafeDataPath("user path leaves the data directory")
    return directory


def _validate_file_name(file_name: str) -> str:
    if (
        not file_name
        or file_name in {".", ".."}
        or "/" in file_name
        or "\\" in file_name
        or "\x00" in file_name
    ):
        raise UnsafeDataPath("file name must be a plain name")
    return file_name


def atomic_write_bytes(
    data_dir: Path,
    user_id: object,
    file_name: str,
    payload: bytes,
) -> None:
    name = _validate_file_name(file_name)
    directory = ensure_user_directory(data_dir, user_id)
    target = directory / name
    if target.is_symlink():
        raise UnsafeDataPath("persistent file must not be a symlink")
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=f".{name}-", suffix=".tmp")
    try:
        handle = os.fdopen(descriptor, "wb")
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
        os.replace(temporary, target)
        directory_descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(directory_descriptor)
        finally:
            os.close(directory_descriptor)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def remove_file(data_dir: Path, user_id: object, file_name: str) -> None:
    name = _validate_file_name(file_name)
    directory = user_directory(data_dir, user_id)
    if not directory.exists():
        return
    target = directory / name
    if target.is_symlink():
        raise UnsafeDataPath("persistent file must not be a symlink")
    target.unlink(missing_ok=True)
    directory_descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(directory_descriptor)
    finally:
        os.close(directory_descriptor)
