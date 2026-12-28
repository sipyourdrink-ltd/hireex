"""Project public board pointers from settings and merge confirmed imports."""

from __future__ import annotations

import re
from argparse import Namespace
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from app.auth import stamp_identity
from app.db import session_scope
from app.settings_store import MAX_BOARD_TOKENS, SettingsStore, SourceBoards, UserSettings
from app.tables.identity import User
from domain.packs.format import Pack, PackError, SourceEntry
from domain.sources.registry import get_adapter
from domain.sources.removed import removal_list


@dataclass
class Selection:
    adapters: set[str] = field(default_factory=set)
    boards: set[tuple[str, str]] = field(default_factory=set)

    @classmethod
    def from_args(cls, args: Namespace) -> Selection:
        boards: set[tuple[str, str]] = set()
        for choice in args.select:
            adapter, separator, slug = choice.partition(":")
            if not separator or not adapter or not slug:
                raise PackError("Select a board with --select adapter:slug.")
            boards.add((adapter, slug))
        return cls(set(args.adapter), boards)

    def includes(self, adapter: str, slug: str) -> bool:
        return (not self.adapters or adapter in self.adapters) and (
            not self.boards or (adapter, slug) in self.boards
        )


@dataclass
class ImportCounts:
    added: int = 0
    already_present: int = 0
    over_limit: int = 0


async def resolve_user(identifier: UUID | None) -> UUID:
    if identifier is not None:
        async with session_scope(user_id=identifier) as session:
            if await session.scalar(select(User.id).where(User.id == identifier)) is None:
                raise PackError("No user has that ID.")
        return identifier
    try:
        async with session_scope() as session:
            owner = await session.scalar(select(User).where(User.is_owner.is_(True)))
            if owner is not None:
                # Reuse the shipped identity policy so the Lite role can see any other users.
                await stamp_identity(session, owner)
            else:
                # Fail rather than inferring uniqueness from an RLS-filtered table.
                await session.execute(text("SET LOCAL row_security = off"))
            users = (await session.scalars(select(User.id).limit(2))).all()
    except SQLAlchemyError:
        raise PackError("Cannot establish a single database user. Supply --user UUID.") from None
    if len(users) != 1:
        raise PackError("Supply --user UUID unless the database has exactly one user.")
    return users[0]


def _valid_board(adapter: str, slug: str) -> bool:
    entry = get_adapter(adapter)
    if entry is None or not entry.available or entry.slug_pattern is None:
        return False
    if removal_list().board(adapter, slug):
        return False
    if re.fullmatch(entry.slug_pattern, slug) is None:
        return False
    try:
        SourceBoards.model_validate({adapter: [slug]})
    except ValidationError:
        return False
    return True


def export_entries(settings: UserSettings, selection: Selection) -> list[dict[str, str]]:
    flags = settings.sources.model_dump()
    return [
        {"kind": "source", "adapter": adapter, "slug": slug}
        for adapter, slugs in sorted(settings.source_boards.model_dump().items())
        if flags.get(adapter)
        for slug in sorted(slugs)
        if selection.includes(adapter, slug) and _valid_board(adapter, slug)
    ]


class UnsupportedBoardRegion(PackError):
    """Saving the board as a bare slug could change its host."""


def _check_board_regions(entries: list[SourceEntry]) -> None:
    # Settings store bare slugs. Only Lever explicitly accepts a region equivalent
    # to its default route. The pack's scope never determines the board host.
    for entry in entries:
        if entry.region is not None and (entry.adapter, entry.region) != ("lever", "global"):
            raise UnsupportedBoardRegion(
                "Unsupported board hosting region. Ask the publisher to exclude affected boards."
            )


def inspect_sources(pack: Pack, selection: Selection) -> tuple[dict[str, Any], list[SourceEntry]]:
    sources = [entry for entry in pack.entries if isinstance(entry, SourceEntry)]
    valid = [entry for entry in sources if _valid_board(entry.adapter, entry.slug)]
    # Skipping an unsupported route could remove managed boards on refresh.
    _check_board_regions(valid)
    chosen = [entry for entry in valid if selection.includes(entry.adapter, entry.slug)]
    return {
        "key_id": pack.publisher.key_id,
        "scope": pack.scope.model_dump(),
        "valid": len(valid),
        "skipped": len(sources) - len(valid),
        "selected": len(chosen),
    }, chosen


async def import_sources(
    store: SettingsStore,
    user: UUID,
    entries: list[SourceEntry],
    *,
    before_merge: Callable[[UserSettings], None] | None = None,
) -> ImportCounts:
    _check_board_regions(entries)
    counts = ImportCounts()

    def merge(current: UserSettings) -> UserSettings:
        # Interactive previews must still match the committed row under the user lock.
        if before_merge is not None:
            before_merge(current)
        document = current.model_dump()
        boards = document["source_boards"]
        flags = document["sources"]
        for entry in entries:
            tokens = boards[entry.adapter]
            if entry.slug in tokens:
                counts.already_present += 1
            elif len(tokens) >= MAX_BOARD_TOKENS:
                counts.over_limit += 1
            else:
                tokens.append(entry.slug)
                flags[entry.adapter] = True
                counts.added += 1
        return UserSettings.model_validate(document) if counts.added else current

    if entries:
        await store.mutate(user, merge, skip_unchanged=True)
    return counts
