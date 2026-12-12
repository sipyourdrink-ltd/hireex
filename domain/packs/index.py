"""Verify an explicitly configured publisher's signed pack snapshot."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AfterValidator, Field, ValidationError

from domain.packs.format import (
    MAX_BYTES,
    CalendarDay,
    Pack,
    PackError,
    Publisher,
    Scope,
    ScopeLabel,
    WireModel,
    read_document,
    read_pack_bytes,
    verify_document,
)

MAX_INDEX_PACKS = 128
MAX_SELECTED_PACKS = 32
MAX_SNAPSHOT_BYTES = 8 * MAX_BYTES

Download = Callable[[str, int], Awaitable[bytes]]


def validate_https_url(value: str) -> str:
    if not value.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError("Enter an HTTPS URL without spaces or control characters.")
    if "\\" in value:
        raise ValueError("Enter an HTTPS URL with forward slashes.")
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.port not in {None, 443}
        or "#" in value
    ):
        raise ValueError("Enter an HTTPS URL without credentials, a custom port, or a fragment.")
    return value


HttpsUrl = Annotated[str, Field(max_length=2048), AfterValidator(validate_https_url)]
Fingerprint = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class ScopeSelection(WireModel):
    regions: Annotated[list[ScopeLabel], Field(min_length=1, max_length=32)]
    role_families: Annotated[list[ScopeLabel], Field(min_length=1, max_length=32)]

    def includes(self, scope: Scope) -> bool:
        return scope.region.casefold() in {label.casefold() for label in self.regions} and (
            scope.role_family.casefold() in {label.casefold() for label in self.role_families}
        )


class IndexPack(WireModel):
    scope: Scope
    created: CalendarDay
    url: HttpsUrl
    size: Annotated[int, Field(gt=0, le=MAX_BYTES)]
    sha256: Fingerprint


class PackIndex(WireModel):
    format: Literal["hireex-pack-index/0"]
    publisher: Publisher
    packs: Annotated[list[IndexPack], Field(max_length=MAX_INDEX_PACKS)]
    signature: Annotated[str, Field(pattern=r"^[a-f0-9]{128}$")]


@dataclass(frozen=True)
class Snapshot:
    publisher: Publisher
    packs: tuple[Pack, ...]


class PublisherKeyChanged(PackError):
    pass


async def fetch_index(
    url: str, scope: ScopeSelection, pinned_key: str | None, download: Download
) -> tuple[Publisher, list[IndexPack]]:
    """Verify the signed index and scope without fetching the selected packs."""
    raw = read_document(await download(url, MAX_BYTES))
    try:
        index = PackIndex.model_validate(raw)
    except ValidationError:
        raise PackError("Index has an unknown field or an invalid field value.") from None
    verify_document(raw, index.publisher, index.signature)
    if pinned_key is not None and index.publisher.public_key != pinned_key:
        raise PublisherKeyChanged("The publisher key changed.")
    if len({entry.url for entry in index.packs}) != len(index.packs):
        raise PackError("Index contains a repeated pack URL.")
    selected = [entry for entry in index.packs if scope.includes(entry.scope)]
    if (
        len(selected) > MAX_SELECTED_PACKS
        or sum(entry.size for entry in selected) > MAX_SNAPSHOT_BYTES
    ):
        raise PackError("Selected packs exceed the update limit.")
    return index.publisher, selected


async def fetch_snapshot(
    url: str, scope: ScopeSelection, pinned_key: str | None, download: Download
) -> Snapshot:
    publisher, selected = await fetch_index(url, scope, pinned_key, download)
    packs = []
    for entry in selected:
        data = await download(entry.url, entry.size)
        if len(data) != entry.size or sha256(data).hexdigest() != entry.sha256:
            raise PackError("A pack does not match the signed index size or hash.")
        pack = read_pack_bytes(data)
        if pack.publisher != publisher:
            raise PackError("A pack does not match the signed index publisher.")
        if pack.scope != entry.scope or pack.created != entry.created:
            raise PackError("A pack does not match the signed index scope or date.")
        packs.append(pack)
    return Snapshot(publisher, tuple(packs))
