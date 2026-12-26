"""The bounded pack wire format and its Ed25519 envelope."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from contextlib import suppress
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn, Self

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    ValidationError,
    model_serializer,
    model_validator,
)

from domain.proof_export.store import publish_local

MAX_BYTES = 1_000_000
MAX_ENTRIES = 500


class PackError(ValueError):
    """A public error that omits data from the pack."""


def _printable(value: str) -> str:
    if not value.isprintable() or value != value.strip():
        raise ValueError("expected printable text without surrounding whitespace")
    return value


def _iso_day(value: str) -> str:
    if date.fromisoformat(value).isoformat() != value:
        raise ValueError("expected a calendar date")
    return value


Label = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(_printable)]
ScopeLabel = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_. -]{0,63}$")]
CalendarDay = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$"), AfterValidator(_iso_day)]


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Scope(WireModel):
    region: ScopeLabel
    role_family: ScopeLabel
    language: ScopeLabel


class Publisher(WireModel):
    key_id: Annotated[str, Field(pattern=r"^[a-f0-9]{16}$")]
    public_key: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class SourceEntry(WireModel):
    kind: Literal["source"]
    adapter: Annotated[str, Field(min_length=1, max_length=32), AfterValidator(_printable)]
    slug: Annotated[str, Field(max_length=512, pattern=r"^[^\x00-\x1f\x7f]*$")]
    company: Label | None = None
    region: ScopeLabel | None = None


_PHONE = re.compile(r"\+?\d(?:[\s().\-‐-―]*\d){6,}")


def _without_contacts(value: str) -> str:
    if "@" in value or _PHONE.search(value):
        raise ValueError("job metadata cannot contain contact details")
    return _printable(value)


JobLabel = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_without_contacts)]


class JobEntry(WireModel):
    kind: Literal["job"]
    url: Annotated[str, Field(min_length=1, max_length=2048), AfterValidator(_printable)]
    adapter: Annotated[str, Field(min_length=1, max_length=32), AfterValidator(_printable)]
    company: JobLabel
    title: JobLabel
    location: JobLabel | None = None
    remote: bool
    first_seen: CalendarDay
    last_seen: CalendarDay
    content_hash: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    # Source credit for readers of the file. Packs made before 0.8 have none,
    # and an import takes the credit from the origin, never from here.
    attribution: (
        Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_printable)] | None
    ) = None

    @model_serializer(mode="wrap")
    def _omit_missing_credit(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        document: dict[str, Any] = handler(self)
        if document.get("attribution") is None:
            document.pop("attribution", None)
        return document

    @model_validator(mode="after")
    def _ordered_dates(self) -> Self:
        if self.first_seen > self.last_seen:
            raise ValueError("job observation dates are out of order")
        return self


PackEntry = Annotated[SourceEntry | JobEntry, Field(discriminator="kind")]


class PackHeader(WireModel):
    format: Literal["hireex-pack/0"]
    created: CalendarDay
    scope: Scope
    publisher: Publisher
    entries: Annotated[list[PackEntry], Field(max_length=MAX_ENTRIES)]


class Pack(PackHeader):
    signature: Annotated[str, Field(pattern=r"^[a-f0-9]{128}$")]


def canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _key_id(public_key: bytes) -> str:
    return hashlib.sha256(public_key).hexdigest()[:16]


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise PackError("Pack contains a repeated field.")
        result[key] = value
    return result


def _invalid_constant(_: str) -> NoReturn:
    raise PackError("Pack is not valid JSON.")


def build_pack(
    key: Ed25519PrivateKey, scope: dict[str, str], entries: list[dict[str, Any]]
) -> dict[str, Any]:
    public = key.public_key().public_bytes_raw()
    try:
        header = PackHeader.model_validate(
            {
                "format": "hireex-pack/0",
                "created": datetime.now(UTC).date().isoformat(),
                "scope": scope,
                "publisher": {"key_id": _key_id(public), "public_key": public.hex()},
                "entries": entries,
            }
        )
    except ValidationError:
        raise PackError("Scope or selected entries do not fit the pack format.") from None
    payload = header.model_dump(exclude_none=True)
    return {**payload, "signature": key.sign(canonical(payload)).hex()}


def read_pack(path: Path) -> Pack:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise PackError("Choose a regular pack file.")
        data = handle.read(MAX_BYTES + 1)
    return read_pack_bytes(data)


def read_document(data: bytes) -> dict[str, Any]:
    if len(data) > MAX_BYTES:
        raise PackError("Pack exceeds 1 MB.")
    try:
        raw = json.loads(
            data.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_constant
        )
    except PackError:
        raise
    except (ValueError, RecursionError):
        raise PackError("Pack is not valid UTF-8 JSON.") from None
    if not isinstance(raw, dict):
        raise PackError("Pack has an unknown field or an invalid field value.") from None
    return raw


def verify_document(raw: dict[str, Any], publisher: Publisher, signature: str) -> None:
    public = bytes.fromhex(publisher.public_key)
    if _key_id(public) != publisher.key_id:
        raise PackError("Publisher key ID does not match its public key.")
    unsigned = {name: value for name, value in raw.items() if name != "signature"}
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(
            bytes.fromhex(signature), canonical(unsigned)
        )
    except (InvalidSignature, UnicodeError, RecursionError):
        raise PackError("Pack signature does not match the publisher key.") from None


def read_pack_bytes(data: bytes) -> Pack:
    raw = read_document(data)
    try:
        pack = Pack.model_validate(raw)
    except ValidationError:
        raise PackError("Pack has an unknown field or an invalid field value.") from None
    verify_document(raw, pack.publisher, pack.signature)
    return pack


def publisher_key(directory: Path) -> Ed25519PrivateKey:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PackError("Choose an owner-only state directory (0700).")
    path = directory / "ed25519.key"
    if not path.exists():
        key = Ed25519PrivateKey.generate()
        with suppress(FileExistsError):
            publish_local(path, key.private_bytes_raw())

    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PackError("Publisher key must be an owner-only regular file (0600).")
        raw = handle.read(33)
    if len(raw) != 32:
        raise PackError("Publisher key has an invalid size.")
    return Ed25519PrivateKey.from_private_bytes(raw)
