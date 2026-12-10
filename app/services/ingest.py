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

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert

from app.db import session_scope
from app.settings_store import SettingsStore, WorkspacePreferences
from app.tables.discovery import RunPostingRow
from app.tables.jobs import link_duplicate, upsert_posting
from domain.dedup import SemanticMatcher, SemanticOutcome, cosine_similarity
from domain.job_card import Observation, listing_observations
from domain.jobs import JobPosting, dedup_key, normalize_posting
from domain.sources.base import RawPosting, SourceFailureInfo

_WHITESPACE = re.compile(r"\s+")
_SOURCE_SAFE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_BLOCK_TAGS = frozenset(
    {"p", "div", "li", "ul", "ol", "br", "section", "article", "h1", "h2", "h3", "h4", "tr"}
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
            self._parts.append(data)

    @property
    def text(self) -> str:
        return "".join(self._parts)


def plain_description(value: str) -> str:
    """Strip markup without inventing content when the source sent plain text."""

    if "<" not in value:
        return value
    parser = _TextExtractor()
    parser.feed(value)
    parser.close()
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
            "description": plain_description(raw.description),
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
        for raw in postings:
            if not isinstance(raw, RawPosting):
                invalid += 1
                failures.append(IngestFailure("unknown", "invalid posting"))
                continue
            try:
                normalized.append(_normalize(raw, run))
            except (TypeError, ValueError):
                invalid += 1
                failures.append(IngestFailure(_safe_source(raw.source), "invalid posting"))

        vectors: list[tuple[float, ...] | None] = [None] * len(normalized)
        threshold = preferences.dedup_threshold
        if self.semantic is not None:
            threshold = max(self.semantic.threshold, preferences.dedup_threshold)
            for index, posting in enumerate(normalized):
                try:
                    vectors[index] = await self.semantic.embed(posting)
                except Exception:
                    failures.append(
                        IngestFailure(
                            _safe_source(posting.source), "semantic matcher unavailable"
                        )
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

        source_observations: dict[UUID, list[Observation]] = {}
        accepted: dict[str, IngestedPosting] = {}
        prior: list[tuple[str, UUID, tuple[float, ...]]] = []
        exact_duplicates = 0
        linked = 0

        async with session_scope(user_id=user_id) as session:
            for posting, vector in zip(normalized, vectors, strict=True):
                key = dedup_key(posting)
                snapshots: list[Observation] = []
                if run.discovery_run_id is not None:
                    try:
                        snapshots = listing_observations(posting)
                    except (ValueError, OverflowError):
                        # A non-shareable reference must not drop the vacancy itself.
                        snapshots = []
                row = await upsert_posting(session, posting)
                if snapshots:
                    collected = source_observations.setdefault(row.id, [])
                    for observation in snapshots:
                        if len(collected) < 32 and observation not in collected:
                            collected.append(observation)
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
                )
                if vector is not None and outcome.outcome != "unavailable":
                    prior.append((key, row.id, vector))

            if run.discovery_run_id is not None and accepted:
                # The membership and the canonical upserts commit or roll back together.
                # Keep the first membership timestamp and merge evidence across flushes.
                # The row lock serializes writers. Exact retries are no-ops.
                await session.execute(
                    insert(RunPostingRow).on_conflict_do_update(
                        index_elements=["user_id", "run_id", "posting_id"],
                        set_={"observations": text("""
                            (SELECT coalesce(jsonb_agg(obs ORDER BY rank), '[]'::jsonb)
                             FROM (
                               SELECT item AS obs, min(ord) AS rank
                               FROM jsonb_array_elements(
                                   discovery_run_postings.observations || excluded.observations
                               ) WITH ORDINALITY AS combined(item, ord)
                               GROUP BY item ORDER BY min(ord) LIMIT 32
                             ) AS distinct_obs)
                        """)},
                        where=text(
                            "NOT (discovery_run_postings.observations @> excluded.observations)"
                        ),
                    ),
                    [
                        dict(
                            user_id=user_id,
                            run_id=run.discovery_run_id,
                            observations=[
                                entry.model_dump(mode="json")
                                for entry in source_observations.get(item.posting_id, [])
                            ],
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
