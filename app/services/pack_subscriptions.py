"""Apply a verified pack snapshot to one user's workspace."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.pack_subscription import PackSubscription, PackSubscriptionConfig
from app.services.ingest import IngestRun, IngestService
from app.services.pack_downloads import PackUnavailable, download_pack_document
from app.services.pack_jobs import JobImportCounts, fetch_job_postings, switched_on
from app.settings_store import MAX_BOARD_TOKENS, SettingsStore, UserSettings
from domain.packs.format import JobEntry, PackError
from domain.packs.index import Download, PublisherKeyChanged, fetch_index, fetch_snapshot
from domain.packs.sources import Selection, inspect_sources
from domain.sources.base import RawPosting

JobReader = Callable[[list[JobEntry]], Awaitable[tuple[list[RawPosting], JobImportCounts]]]
logger = logging.getLogger("hireex.pack_subscriptions")
_CLEAR_PREVIEW = {"pending_publisher_key": None, "pending_preview_id": None}


class PackSubscriptionConflict(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def _due(subscription: PackSubscription, now: datetime) -> bool:
    interval = subscription.config.interval_hours
    last_attempt = subscription.last_attempt_at
    return (
        subscription.pinned_publisher_key is not None
        and interval is not None
        and (last_attempt is None or now >= last_attempt + timedelta(hours=interval))
    )


def _boards(
    document: dict[str, Any],
    subscription: PackSubscription,
    desired: dict[str, set[str]],
) -> tuple[dict[str, list[str]], list[str]]:
    source_boards = document["source_boards"]
    flags = document["sources"]
    managed = subscription.managed_boards
    owned_flags = set(subscription.managed_source_flags)
    updated: dict[str, list[str]] = {}
    for adapter in sorted(managed.keys() | desired.keys() | owned_flags):
        old = set(managed.get(adapter, []))
        wanted = desired.get(adapter, set())
        tokens = [slug for slug in source_boards.get(adapter, []) if slug not in old - wanted]
        owned = old.intersection(tokens)
        capacity = max(0, MAX_BOARD_TOKENS - len(tokens))
        additions = sorted(wanted.difference(tokens))[:capacity]
        # Publisher confirmation authorizes importing boards. Source switches
        # stay under the user's control, including when a provider retains boards.
        tokens.extend(additions)
        owned.update(additions)
        source_boards[adapter] = tokens
        if owned:
            updated[adapter] = sorted(owned)
        elif adapter in owned_flags:
            # Restore flags owned by subscriptions saved before this behavior changed.
            flags[adapter] = False
            owned_flags.remove(adapter)
    return updated, sorted(owned_flags)


async def _remove_jobs(session: AsyncSession, user: UUID, ids: list[UUID]) -> None:
    if not ids:
        return
    # The corpus is shared. Archive only in this workspace, and skip jobs with
    # a personal state or independent discovery membership.
    await session.execute(
        text("""
            INSERT INTO user_job_states (user_id, posting_id, action, archived)
            SELECT :user_id, posting.id, 'open', true FROM job_postings AS posting
            WHERE posting.id = ANY(CAST(:posting_ids AS uuid[]))
              AND NOT EXISTS (
                SELECT 1 FROM discovery_run_postings AS observed
                WHERE observed.user_id = :user_id AND observed.posting_id = posting.id
              )
            ON CONFLICT (user_id, posting_id) DO NOTHING
        """),
        {"user_id": user, "posting_ids": ids},
    )


def _job_note(counts: JobImportCounts) -> str | None:
    if counts.failed_jobs:
        return "Some job postings could not be verified."
    if counts.source_off_jobs:
        return "Some job postings were not read because their source is off."
    return None


@dataclass(frozen=True)
class PackSubscriptions:
    store: SettingsStore
    download: Download = download_pack_document
    read_jobs: JobReader = fetch_job_postings
    clock: Callable[[], datetime] = _now

    async def get(self, user: UUID) -> PackSubscription | None:
        return (await self.store.get(user)).pack_subscription

    async def configure(self, user: UUID, config: PackSubscriptionConfig) -> PackSubscription:
        def change(settings: UserSettings) -> UserSettings:
            previous = settings.pack_subscription
            if previous is None:
                subscription = PackSubscription(config=config, last_attempt_at=self.clock())
            elif previous.config == config:
                return settings
            else:
                subscription = previous.model_copy(update={"config": config, **_CLEAR_PREVIEW})
            return settings.model_copy(update={"pack_subscription": subscription})

        result = await self.store.mutate(user, change, skip_unchanged=True)
        assert result.pack_subscription is not None
        return result.pack_subscription

    async def cancel_preview(self, user: UUID) -> PackSubscription | None:
        def change(settings: UserSettings) -> UserSettings:
            current = settings.pack_subscription
            if current is None:
                return settings
            return settings.model_copy(
                update={"pack_subscription": current.model_copy(update=_CLEAR_PREVIEW)}
            )

        return (await self.store.mutate(user, change, skip_unchanged=True)).pack_subscription

    async def refresh(
        self,
        user: UUID,
        *,
        scheduled: bool = False,
        confirm_publisher_key: str | None = None,
        preview_id: UUID | None = None,
    ) -> PackSubscription | None:
        confirming = confirm_publisher_key is not None or preview_id is not None
        if not confirming:
            previous = await self.get(user)
            if (
                previous is None
                or previous.paused
                or (scheduled and not _due(previous, self.clock()))
            ):
                return previous

        conflict: PackSubscriptionConflict | None = None

        async def change(session: AsyncSession, settings: UserSettings) -> UserSettings:
            nonlocal conflict
            current = settings.pack_subscription
            attempt = self.clock()
            if confirming and (
                scheduled
                or current is None
                or current.paused
                or current.pinned_publisher_key is not None
                or confirm_publisher_key is None
                or preview_id is None
                or current.pending_publisher_key != confirm_publisher_key
                or current.pending_preview_id != preview_id
            ):
                conflict = PackSubscriptionConflict("The publisher preview is no longer current.")
                return settings
            if current is None or current.paused or (scheduled and not _due(current, attempt)):
                return settings
            previewing = current.pinned_publisher_key is None and not confirming
            try:
                async with asyncio.timeout(60):
                    if previewing:
                        publisher, _ = await fetch_index(
                            current.config.index_url, current.config, None, self.download
                        )
                        preview = current.model_copy(
                            update={
                                "pending_publisher_key": publisher.public_key,
                                "pending_preview_id": uuid4(),
                                "last_attempt_at": attempt,
                                "last_error": None,
                            }
                        )
                        return settings.model_copy(update={"pack_subscription": preview})
                    snapshot = await fetch_snapshot(
                        current.config.index_url,
                        current.config,
                        current.pinned_publisher_key or confirm_publisher_key,
                        self.download,
                    )
                    desired: dict[str, set[str]] = defaultdict(set)
                    jobs: dict[str, JobEntry] = {}
                    for pack in snapshot.packs:
                        _, entries = inspect_sources(pack, Selection())
                        for entry in entries:
                            desired[entry.adapter].add(entry.slug)
                        for pointer in pack.entries:
                            if isinstance(pointer, JobEntry):
                                jobs[pointer.url] = pointer
                    allowed, source_off = switched_on(list(jobs.values()), settings.sources)
                    postings, job_counts = await self.read_jobs(allowed)
                    job_counts.source_off_jobs = source_off
            except (PackError, TimeoutError) as error:
                temporary = isinstance(error, (PackUnavailable, TimeoutError))
                if confirming and isinstance(error, PublisherKeyChanged):
                    conflict = PackSubscriptionConflict(str(error))
                failure = current.model_copy(
                    update={
                        "last_attempt_at": attempt,
                        "last_error": "The pack update could not finish."
                        if temporary
                        else str(error),
                        "paused": not temporary and current.pinned_publisher_key is not None,
                        **(_CLEAR_PREVIEW if previewing or not temporary else {}),
                    }
                )
                return settings.model_copy(update={"pack_subscription": failure})

            document = settings.model_dump()
            managed, managed_flags = _boards(document, current, desired)
            managed_jobs = set(current.managed_job_ids)
            if postings:
                result = await IngestService(self.store).ingest(
                    user, postings, IngestRun(attempt), transaction=session
                )
                job_counts.failed_jobs += result.invalid
                managed_jobs.update(
                    item.posting_id for item in result.postings if item.newly_collected
                )
            document["pack_subscription"] = current.model_copy(
                update={
                    "pinned_publisher_key": snapshot.publisher.public_key,
                    **_CLEAR_PREVIEW,
                    "last_attempt_at": attempt,
                    "last_success_at": self.clock(),
                    "last_error": _job_note(job_counts),
                    "managed_boards": managed,
                    "managed_source_flags": managed_flags,
                    "managed_job_ids": sorted(managed_jobs),
                }
            )
            return UserSettings.model_validate(document)

        result = await self.store.mutate_in_transaction(user, change, skip_unchanged=True)
        if conflict is not None:
            raise conflict
        return result.pack_subscription

    async def remove(self, user: UUID, *, keep_imported: bool) -> None:
        async def change(session: AsyncSession, settings: UserSettings) -> UserSettings:
            current = settings.pack_subscription
            if current is None:
                return settings
            document = settings.model_dump()
            if not keep_imported:
                _boards(document, current, {})
                await _remove_jobs(session, user, current.managed_job_ids)
            document["pack_subscription"] = None
            return UserSettings.model_validate(document)

        await self.store.mutate_in_transaction(user, change, skip_unchanged=True)

    async def run_scheduled(self) -> None:
        """Read durable per-user schedules and refresh only those due."""
        while True:
            try:
                for mirror_dir in self.store.data_dir.iterdir():
                    if not mirror_dir.is_dir() or mirror_dir.is_symlink():
                        continue
                    try:
                        user = UUID(mirror_dir.name)
                    except ValueError:
                        continue
                    try:
                        await self.refresh(user, scheduled=True)
                    except Exception:
                        logger.warning("Scheduled pack update failed.")
            except FileNotFoundError:
                pass  # No persisted settings yet.
            except OSError:
                logger.warning("Pack subscription schedules could not be read.")
            await asyncio.sleep(60)
