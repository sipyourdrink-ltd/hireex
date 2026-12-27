"""Discovery ingestion boundary: normalize, persist, and optionally link.

Persistence never requires a model. Exact identity comes from
:func:`domain.jobs.dedup_key` and every accepted row is written through the
canonical ``upsert_job_posting`` definer function. A caller may inject an
embedding matcher; when it is absent, postings still persist and the semantic
outcome is honestly ``not_configured``. A source or matcher failure is
contained: valid postings from other sources still commit, and only a sanitized
per-source reason is reported.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.settings_store import SettingsStore, WorkspacePreferences
from app.tables.discovery import RunPostingRow
from app.tables.jobs import (
    AmbiguousAshbyPosting,
    JobPostingRow,
    PostingClosureRow,
    ashby_history,
    link_duplicate,
    upsert_posting,
)
from domain.dedup import SemanticMatcher, SemanticOutcome, cosine_similarity
from domain.job_card import Observation, approved_original_url, listing_observations, public_link
from domain.jobs import JobPosting, dedup_key, normalize_posting
from domain.remoteok import posting_url
from domain.sources.base import RawPosting, SourceFailureInfo
from domain.sources.removed import REMOVED_REASON, feed_key, removal_list

_WHITESPACE = re.compile(r"\s+")
_SOURCE_SAFE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_BLOCK_TAGS = frozenset(
    {"p", "div", "li", "ul", "ol", "br", "section", "article", "h1", "h2", "h3", "h4", "tr"}
)
_ENCODED_OPEN = re.compile(
    r"&lt;(p|div|ul|ol|li|section|article|h[1-4]|table|strong|b|em|span|a)(?:\s|&gt;)",
    re.IGNORECASE,
)
_SKIP_TAGS = frozenset({"script", "style"})
_MAX_REASON_LENGTH = 120


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(_WHITESPACE.sub(" ", data))

    @property
    def text(self) -> str:
        return "".join(self._parts)


def plain_description(value: str, *, source: str = "") -> str:
    """Strip markup without inventing content when the source sent plain text."""

    # Greenhouse can wrap the entire HTML document in one layer of entities.
    # Decode only that envelope. Native HTML may itself quote literal markup.
    opening = _ENCODED_OPEN.match(value.lstrip()) if source == "greenhouse" else None
    encoded = (
        opening is not None
        and "<" not in value
        and f"&lt;/{opening[1].lower()}&gt;" in value.lower()
    )
    if encoded:
        value = unescape(value)
    if "<" not in value:
        return value
    parser = _TextExtractor()
    parser.feed(value)
    parser.close()
    if encoded:
        # Keep list items distinct for requirement quotes and evidence offsets.
        lines = (" ".join(line.split()) for line in parser.text.splitlines())
        return "\n".join(line for line in lines if line)
    return _WHITESPACE.sub(" ", parser.text).strip()


def _safe_reason(reason: object) -> str:
    text = _WHITESPACE.sub(" ", str(reason))
    text = "".join(character for character in text if character.isprintable())
    return text[:_MAX_REASON_LENGTH] or "source failed"


def _safe_source(source: object) -> str:
    if not isinstance(source, str):
        return "unknown"
    text = unicodedata.normalize("NFKC", source).strip().casefold()
    return text if _SOURCE_SAFE.fullmatch(text) else "unknown"


@dataclass(frozen=True, slots=True)
class IngestRun:
    """Explicit run context: when this observation happened and what failed."""

    observed_at: datetime
    failures: tuple[SourceFailureInfo, ...] = ()
    discovery_run_id: UUID | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.observed_at, datetime):
            raise ValueError("observed_at must be a datetime")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("observed_at must include a timezone")
        if not isinstance(self.failures, tuple) or not all(
            isinstance(entry, SourceFailureInfo) for entry in self.failures
        ):
            raise ValueError("failures must be a tuple of SourceFailureInfo")


@dataclass(frozen=True, slots=True)
class IngestFailure:
    source: str
    reason: str


@dataclass(frozen=True, slots=True)
class IngestedPosting:
    dedup_key: str
    posting_id: UUID
    visible: bool
    semantic: SemanticOutcome
    newly_collected: bool = False


@dataclass(frozen=True, slots=True)
class IngestResult:
    postings: tuple[IngestedPosting, ...] = ()
    failures: tuple[IngestFailure, ...] = ()
    invalid: int = 0
    exact_duplicates: int = 0
    linked: int = 0

    @property
    def accepted(self) -> int:
        return len(self.postings)


def _normalize(raw: RawPosting, run: IngestRun) -> JobPosting:
    collected_at = raw.collected_at
    first_seen_at = min(collected_at, run.observed_at)
    last_seen_at = max(collected_at, run.observed_at)
    return normalize_posting(
        {
            "source": raw.source,
            "source_job_id": raw.source_job_id,
            "url": raw.url,
            "title": raw.title,
            "company": raw.company,
            "location": raw.location,
            "work_type": raw.work_type,
            "salary_min": raw.salary_min,
            "salary_max": raw.salary_max,
            "salary_currency": raw.salary_currency,
            "salary_period": raw.salary_period,
            "keywords": list(raw.keywords),
            "description": plain_description(raw.description, source=raw.source),
            "attribution": raw.attribution,
            "posted_at": raw.posted_at,
            "collected_at": collected_at,
            "first_seen_at": first_seen_at,
            "last_seen_at": last_seen_at,
        }
    )


@dataclass
class IngestService:
    """Persist a run's source postings in one user-scoped transaction."""

    settings: SettingsStore
    semantic: SemanticMatcher | None = None

    async def ingest(
        self,
        user_id: UUID,
        postings: Sequence[RawPosting],
        run: IngestRun,
        *,
        transaction: AsyncSession | None = None,
    ) -> IngestResult:
        if not isinstance(user_id, UUID):
            raise ValueError("user id must be a UUID")
        if not isinstance(run, IngestRun):
            raise ValueError("run must be an IngestRun")
        if isinstance(postings, (str, bytes)) or not isinstance(postings, Sequence):
            raise ValueError("postings must be a sequence of RawPosting")

        preferences = WorkspacePreferences.from_settings(await self.settings.get(user_id))
        failures = [
            IngestFailure(_safe_source(entry.source), _safe_reason(entry.reason))
            for entry in run.failures
        ]
        invalid = 0

        normalized: list[JobPosting] = []
        origins: list[tuple[str | None, str | None, str | None, datetime | None]] = []
        removed = removal_list()
        skipped: set[str] = set()
        for raw in postings:
            if not isinstance(raw, RawPosting):
                invalid += 1
                failures.append(IngestFailure("unknown", "invalid posting"))
                continue
            source = _safe_source(raw.source)
            if removed.posting(source, raw.company, raw.url, raw.original_url):
                skipped.add(source)
                continue
            try:
                if source == "remoteok" and posting_url(raw.url) is None:
                    raise ValueError("invalid Remote OK posting URL")
                normalized.append(_normalize(raw, run))
                try:
                    lineage = public_link(raw.source_lineage) if raw.source_lineage else None
                except ValueError:
                    lineage = None
                origins.append(
                    (
                        approved_original_url(raw.original_url),
                        feed_key(raw.original_url),
                        lineage,
                        raw.closes_at,
                    )
                )
            except (TypeError, ValueError):
                invalid += 1
                failures.append(IngestFailure(_safe_source(raw.source), "invalid posting"))

        failures.extend(IngestFailure(source, REMOVED_REASON) for source in sorted(skipped))

        vectors: list[tuple[float, ...] | None] = [None] * len(normalized)
        threshold = preferences.dedup_threshold
        if self.semantic is not None:
            threshold = max(self.semantic.threshold, preferences.dedup_threshold)
            for index, posting in enumerate(normalized):
                try:
                    vectors[index] = await self.semantic.embed(posting)
                except Exception:
                    failures.append(
                        IngestFailure(_safe_source(posting.source), "semantic matcher unavailable")
                    )

        dimension = next(
            (len(valid_vector) for valid_vector in vectors if valid_vector is not None),
            None,
        )
        if dimension is not None:
            for index, valid_vector in enumerate(vectors):
                if valid_vector is not None and len(valid_vector) != dimension:
                    vectors[index] = None
                    failures.append(
                        IngestFailure(
                            _safe_source(normalized[index].source),
                            "semantic match unavailable",
                        )
                    )

        accepted: dict[str, IngestedPosting] = {}
        prior: list[tuple[str, UUID, tuple[float, ...]]] = []
        exact_duplicates = 0
        linked = 0

        scope = (
            nullcontext(transaction) if transaction is not None else session_scope(user_id=user_id)
        )
        async with scope as session:
            history = await ashby_history(session, normalized)
            known_keys: set[str] = set()
            if transaction is not None and normalized:
                known_keys = set(
                    await session.scalars(
                        select(JobPostingRow.dedup_key).where(
                            JobPostingRow.dedup_key.in_(
                                {dedup_key(posting) for posting in normalized}
                            )
                        )
                    )
                )
                known_keys.update(k for k in history.values() if k is not None)
            for posting, vector, origin in zip(normalized, vectors, origins, strict=True):
                original, feed, lineage, closes_at = origin
                snapshots: list[Observation] = []
                try:
                    snapshots = listing_observations(posting, from_adapter=True, lineage=lineage)
                except (ValueError, OverflowError):
                    # A non-shareable reference must not drop the vacancy itself.
                    snapshots = []
                try:
                    row = await upsert_posting(session, posting, history=history)
                except AmbiguousAshbyPosting:
                    invalid += 1
                    failures.append(IngestFailure(posting.source, "ambiguous posting history"))
                    continue
                key = row.dedup_key
                if closes_at is not None:
                    await session.execute(
                        insert(PostingClosureRow)
                        .values(posting_id=row.id, closes_at=closes_at)
                        .on_conflict_do_update(
                            index_elements=["posting_id"], set_={"closes_at": closes_at}
                        )
                    )
                if original is not None or feed is not None:
                    await session.execute(
                        text("""
                            INSERT INTO posting_boards (posting_id, board)
                            SELECT :job, coalesce(:feed, public.posting_board(:original))
                            WHERE :feed IS NOT NULL OR public.posting_board(:original) IS NOT NULL
                            ON CONFLICT DO NOTHING
                        """),
                        {"job": row.id, "original": original, "feed": feed},
                    )
                if snapshots:
                    await session.execute(
                        text("""
                            INSERT INTO posting_observations
                                (user_id, posting_id, digest, canonical_url,
                                 observed_at, observation)
                            SELECT :owner, :job,
                                   encode(sha256(convert_to(obs::text,'UTF8')), 'hex'),
                                   :canonical, (obs->>'observed_at')::timestamptz, obs
                            FROM jsonb_array_elements(CAST(:batch AS jsonb)) AS obs
                            ON CONFLICT DO NOTHING
                        """),
                        {
                            "owner": user_id,
                            "job": row.id,
                            "canonical": original or snapshots[0].source,
                            "batch": json.dumps([obs.model_dump(mode="json") for obs in snapshots]),
                        },
                    )
                if key in accepted:
                    exact_duplicates += 1

                outcome = SemanticOutcome("not_configured")
                if self.semantic is not None:
                    if vector is None:
                        outcome = SemanticOutcome("unavailable")
                    else:
                        await session.execute(text("SAVEPOINT semantic_match"))
                        linked_this = False
                        try:
                            best: tuple[float, UUID] | None = None
                            for prior_key, prior_id, prior_vector in prior:
                                if prior_key == key:
                                    continue
                                similarity = cosine_similarity(vector, prior_vector)
                                if best is None or similarity > best[0]:
                                    best = (similarity, prior_id)
                            if best is None:
                                outcome = SemanticOutcome("not_linked")
                            elif best[0] >= threshold:
                                await link_duplicate(session, row.id, best[1], best[0])
                                linked_this = True
                                outcome = SemanticOutcome("duplicate", best[0], best[1])
                            else:
                                outcome = SemanticOutcome("below_threshold", best[0])
                        except Exception:
                            await session.execute(text("ROLLBACK TO SAVEPOINT semantic_match"))
                            failures.append(
                                IngestFailure(
                                    _safe_source(posting.source),
                                    "semantic match unavailable",
                                )
                            )
                            outcome = SemanticOutcome("unavailable")
                        finally:
                            await session.execute(text("RELEASE SAVEPOINT semantic_match"))
                        if linked_this:
                            linked += 1

                accepted[key] = IngestedPosting(
                    dedup_key=key,
                    posting_id=row.id,
                    visible=not preferences.blocks(posting.company),
                    semantic=outcome,
                    newly_collected=transaction is not None and key not in known_keys,
                )
                if vector is not None and outcome.outcome != "unavailable":
                    prior.append((key, row.id, vector))

            if run.discovery_run_id is not None and accepted:
                # The membership and the canonical upserts commit or roll back together.
                await session.execute(
                    insert(RunPostingRow).on_conflict_do_nothing(),
                    [
                        dict(
                            user_id=user_id,
                            run_id=run.discovery_run_id,
                            posting_id=item.posting_id,
                            observed_at=run.observed_at,
                        )
                        for item in accepted.values()
                    ],
                )

        return IngestResult(
            postings=tuple(accepted.values()),
            failures=tuple(failures),
            invalid=invalid,
            exact_duplicates=exact_duplicates,
            linked=linked,
        )
