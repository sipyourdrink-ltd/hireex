"""Three-layer dedup for ``agent_job_postings`` (A-06).

Implements blueprint §6.1:

* **Layer 1** — exact ``(source_channel, external_id)`` hash match. The
  DB UNIQUE index is the correctness guard; the SELECT here short-
  circuits the common case so batch insert paths don't rely on
  ``IntegrityError`` for performance.
* **Layer 2** — ``rapidfuzz`` title similarity (``token_set_ratio >=
  92`` AND ``token_sort_ratio >= 92`` on a normalized title) combined
  with equal ``company_id`` and equal :func:`normalize_location`.
  The double-ratio guard keeps titles where one token-set is a strict
  subset of the other ("Data Engineer" vs "Lead Data Engineer") apart
  despite their token_set_ratio of 100.
* **Layer 3** — ``pgvector`` cosine match against
  ``agent_job_postings.embedding`` (``BAAI/bge-small-en-v1.5`` via
  :mod:`core.semantic.embedder`) with a hard floor at
  :data:`COSINE_THRESHOLD_FLOOR` (``0.97``). §14.2 pins the floor; the
  entry point raises :class:`ValueError` on any lower value.

Winner rule: the row with the newer ``first_seen_ts`` wins; the loser
is updated in place with ``duplicate_of = winner.id``. ``semantic_sim``
is surfaced for Layer 3 matches via the ``metadata`` JSONB column — the
``agent_job_postings`` schema has no dedicated ``semantic_sim`` column
(A-01 scope), so the cosine is persisted at ``metadata.semantic_sim``
for operator visibility.

Zero LLM involvement in any of this. The embedding model is local.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import re
from typing import TYPE_CHECKING, Any, Literal

from pgvector.sqlalchemy import Vector
from rapidfuzz import fuzz
from sqlalchemy import bindparam, text

from core.semantic.embedder import Embedder, get_embedder

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from core.agents.schemas import JobPostingDTO

logger = logging.getLogger(__name__)

# ---- §14.2 invariant: cosine floor is pinned at 0.97. -----------------------
COSINE_THRESHOLD_FLOOR: float = 0.97

# Layer-2 fuzz ratios (see module docstring).
_TITLE_SET_RATIO_MIN: float = 92.0
_TITLE_SORT_RATIO_MIN: float = 92.0

# Known country suffixes stripped by :func:`normalize_location`.
_COUNTRY_SUFFIXES: tuple[str, ...] = (
    ", usa",
    ", us",
    ", united states",
    ", uk",
    ", united kingdom",
    ", canada",
    ", germany",
    ", france",
)

# Seniority abbreviations expanded before computing token ratios. Kept
# intentionally small — only forms we've seen collide in practice.
_TITLE_ABBREVS: tuple[tuple[str, str], ...] = (
    (r"\bsr\b", "senior"),
    (r"\bsnr\b", "senior"),
    (r"\bjr\b", "junior"),
    (r"\bjnr\b", "junior"),
    (r"\beng\b", "engineer"),
    (r"\bmgr\b", "manager"),
)

LayerHit = Literal[1, 2, 3, None]


@dataclass(frozen=True, slots=True)
class DedupResult:
    """Outcome of a dedup decision for a single incoming posting.

    Attributes:
        is_new: ``True`` when no duplicate was found across L1-L3.
        duplicate_of_id: Integer ``id`` of the canonical (winning) row
            when a match was found, else ``None``.
        sim: Cosine similarity for a Layer-3 hit. ``None`` for L1/L2
            hits and when ``is_new``.
        layer_hit: Which layer fired (``1 | 2 | 3``) or ``None`` when
            the row is new.
    """

    is_new: bool
    duplicate_of_id: int | None
    sim: float | None
    layer_hit: LayerHit


# ---------------------------------------------------------------------------
# Normalization helpers — pure functions, unit-tested in isolation.
# ---------------------------------------------------------------------------


def normalize_location(loc: str | None) -> str:
    """Lowercase + strip known country suffixes + collapse whitespace.

    ``None`` / empty inputs return ``""`` so the Layer-2 predicate can
    treat "location missing on both sides" as equal.
    """
    if not loc:
        return ""
    # Collapse whitespace first so "  Paris,   France  " reaches the
    # suffix check as "paris, france" — otherwise "   france" never
    # matches the ", france" suffix.
    s = re.sub(r"\s+", " ", loc.strip().lower())
    for suffix in _COUNTRY_SUFFIXES:
        if s.endswith(suffix):
            s = s[: -len(suffix)].rstrip(", ").strip()
            break
    return s


def _normalize_title(title: str) -> str:
    """Lowercase + strip punctuation + expand seniority abbreviations."""
    s = title.lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    for pattern, replacement in _TITLE_ABBREVS:
        s = re.sub(pattern, replacement, s)
    return re.sub(r"\s+", " ", s).strip()


def _title_similarity_hits(a: str, b: str) -> tuple[bool, float, float]:
    """Return ``(is_match, set_ratio, sort_ratio)`` for two raw titles.

    Uses *both* ``token_set_ratio`` (insensitive to duplicates and
    order) and ``token_sort_ratio`` (sensitive to missing/extra
    tokens). The conjunction rejects "Data Engineer" vs "Lead Data
    Engineer" where one set is a strict subset of the other — that
    pair clocks 100 on set_ratio but ~84 on sort_ratio.
    """
    na = _normalize_title(a)
    nb = _normalize_title(b)
    set_ratio = float(fuzz.token_set_ratio(na, nb))
    sort_ratio = float(fuzz.token_sort_ratio(na, nb))
    is_match = set_ratio >= _TITLE_SET_RATIO_MIN and sort_ratio >= _TITLE_SORT_RATIO_MIN
    return is_match, set_ratio, sort_ratio


# ---------------------------------------------------------------------------
# Layer implementations. Private helpers return the match row id or None.
# ---------------------------------------------------------------------------


async def _layer1_exact_match(
    job: JobPostingDTO,
    session: AsyncSession,
) -> int | None:
    """Return the canonical ``id`` for an exact ``(channel, ext_id)`` hit."""
    stmt = text(
        """
        SELECT id
          FROM agent_job_postings
         WHERE source_channel = :source_channel
           AND external_id    = :external_id
         ORDER BY first_seen_ts ASC
         LIMIT 1
        """,
    )
    result = await session.execute(
        stmt,
        {
            "source_channel": job.source_channel,
            "external_id": job.external_id,
        },
    )
    row = result.first()
    return None if row is None else int(row.id)


async def _resolve_company_id(
    job: JobPostingDTO,
    session: AsyncSession,
) -> int | None:
    """Look up the ``agent_companies.id`` for the DTO's domain."""
    stmt = text("SELECT id FROM agent_companies WHERE domain = :domain LIMIT 1")
    result = await session.execute(stmt, {"domain": job.company.domain})
    row = result.first()
    return None if row is None else int(row.id)


async def _layer2_fuzzy_match(
    job: JobPostingDTO,
    session: AsyncSession,
    company_id: int,
) -> int | None:
    """Return the canonical ``id`` for a fuzzy title + company + loc hit."""
    # Narrow the candidate set at the DB first — same company, any status.
    stmt = text(
        """
        SELECT id, role_title, role_location
          FROM agent_job_postings
         WHERE company_id = :company_id
           AND status    <> '404'
         ORDER BY first_seen_ts ASC
        """,
    )
    result = await session.execute(stmt, {"company_id": company_id})
    rows = result.all()
    target_loc = normalize_location(job.role_location)
    for row in rows:
        if normalize_location(row.role_location) != target_loc:
            continue
        is_match, _set_r, _sort_r = _title_similarity_hits(
            job.role_title,
            row.role_title,
        )
        if is_match:
            return int(row.id)
    return None


async def _layer3_semantic_match(
    job: JobPostingDTO,
    session: AsyncSession,
    *,
    cosine_threshold: float,
    embedder: Embedder,
) -> tuple[int, float] | None:
    """Return ``(id, cosine)`` for a pgvector nearest-neighbour hit."""
    text_ = _compose_embedding_text(job)
    if not text_:
        return None
    try:
        vec = await embedder.embed(text_)
    except Exception:
        # An embedding failure must never drop a row silently — log and
        # return "no hit" so the caller treats it as new.
        logger.exception("agent dedup: embedding call failed")
        return None

    stmt = text(
        """
        SELECT id, 1 - (embedding <=> :vec) AS cosine
          FROM agent_job_postings
         WHERE embedding IS NOT NULL
           AND status <> '404'
           AND 1 - (embedding <=> :vec) >= :min_cosine
         ORDER BY embedding <=> :vec
         LIMIT 1
        """,
    ).bindparams(bindparam("vec", type_=Vector(len(vec))))
    try:
        result = await session.execute(
            stmt,
            {"vec": vec, "min_cosine": cosine_threshold},
        )
    except Exception:
        logger.exception("agent dedup: pgvector NN query failed")
        return None
    row = result.first()
    if row is None:
        return None
    return int(row.id), float(row.cosine)


def _compose_embedding_text(job: JobPostingDTO) -> str:
    """Compose the string fed to the embedder for Layer 3.

    Mirrors :func:`core.semantic.dedup._text_for_embedding`: title +
    company + location + first 2000 chars of the description. Empty
    when we'd be embedding near-nothing — the cosine of two such
    vectors is meaningless (B#4 in the ingest-dedup report).
    """
    title = (job.role_title or "").strip()
    company = (job.company.name_canonical or "").strip()
    location = (job.role_location or "").strip()
    desc = (job.description_text or "")[:2000].strip()
    if len(title) + len(company) + len(location) + len(desc) < 40:
        return ""
    return "\n".join([title, company, location, desc])


# ---------------------------------------------------------------------------
# Persistence — mark the loser as a duplicate of the winner.
# ---------------------------------------------------------------------------


async def _persist_duplicate_link(
    session: AsyncSession,
    *,
    candidate_id: int,
    match_id: int,
    sim: float | None,
) -> tuple[int, int]:
    """Apply the winner rule and persist the ``duplicate_of`` pointer.

    The row with the newer ``first_seen_ts`` wins; the loser gets
    ``duplicate_of = winner.id``. For a Layer-3 hit ``sim`` is stored in
    ``metadata.semantic_sim`` (the ``agent_job_postings`` schema has no
    dedicated column — A-01 scope).

    Returns ``(winner_id, loser_id)`` so the caller can synthesise a
    :class:`DedupResult` pointing at the canonical row.
    """
    fetch_stmt = text(
        """
        SELECT id, first_seen_ts
          FROM agent_job_postings
         WHERE id IN (:candidate_id, :match_id)
        """,
    )
    result = await session.execute(
        fetch_stmt,
        {"candidate_id": candidate_id, "match_id": match_id},
    )
    by_id: dict[int, datetime] = {
        int(row.id): _as_utc(row.first_seen_ts) for row in result.all()
    }
    if candidate_id not in by_id or match_id not in by_id:
        # One side already gone — nothing to link. Treat as miss.
        return match_id, candidate_id

    cand_ts = by_id[candidate_id]
    match_ts = by_id[match_id]
    if cand_ts > match_ts:
        winner_id, loser_id = candidate_id, match_id
    else:
        winner_id, loser_id = match_id, candidate_id

    update_sql = """
        UPDATE agent_job_postings
           SET duplicate_of = :winner_id,
               metadata     = CASE
                   WHEN :sim IS NULL THEN metadata
                   ELSE jsonb_set(metadata, '{semantic_sim}', to_jsonb(CAST(:sim AS float)))
               END
         WHERE id = :loser_id
    """
    await session.execute(
        text(update_sql),
        {"winner_id": winner_id, "loser_id": loser_id, "sim": sim},
    )
    return winner_id, loser_id


def _as_utc(value: Any) -> datetime:
    """Coerce a DB timestamp to a tz-aware UTC ``datetime``."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    # Fallback for drivers returning strings.
    return datetime.fromisoformat(str(value)).astimezone(UTC)


# ---------------------------------------------------------------------------
# Public entry point.
# ---------------------------------------------------------------------------


async def dedup(
    job: JobPostingDTO,
    session: AsyncSession,
    *,
    cosine_threshold: float = COSINE_THRESHOLD_FLOOR,
    embedder: Embedder | None = None,
) -> DedupResult:
    """Run the three-layer dedup pipeline for one incoming posting.

    Args:
        job: DTO for the posting being deduplicated. The caller is
            responsible for having upserted ``job.company`` so the
            domain lookup succeeds.
        session: Async SQLAlchemy session bound to the same transaction
            the caller will commit.
        cosine_threshold: Minimum cosine similarity for a Layer-3 hit.
            Floored at :data:`COSINE_THRESHOLD_FLOOR` (``0.97``) — any
            lower value raises :class:`ValueError`. Raising above the
            floor is allowed for tuning.
        embedder: Optional injected embedder — tests use a fake to
            avoid loading the ~100MB fastembed weights.

    Returns:
        :class:`DedupResult` describing the decision.

    Raises:
        ValueError: When ``cosine_threshold < COSINE_THRESHOLD_FLOOR``.
    """
    if cosine_threshold < COSINE_THRESHOLD_FLOOR:
        raise ValueError(
            f"cosine_threshold {cosine_threshold} is below floor "
            f"{COSINE_THRESHOLD_FLOOR} — blueprint §14.2 forbids lowering it.",
        )

    # Layer 1 — exact (source_channel, external_id) short-circuit.
    l1_hit = await _layer1_exact_match(job, session)
    if l1_hit is not None:
        return DedupResult(
            is_new=False,
            duplicate_of_id=l1_hit,
            sim=None,
            layer_hit=1,
        )

    # Layer 2 — fuzzy title + same company + same normalized location.
    company_id = await _resolve_company_id(job, session)
    if company_id is not None:
        l2_hit = await _layer2_fuzzy_match(job, session, company_id)
        if l2_hit is not None:
            return DedupResult(
                is_new=False,
                duplicate_of_id=l2_hit,
                sim=None,
                layer_hit=2,
            )

    # Layer 3 — pgvector cosine against agent_job_postings.embedding.
    l3_hit = await _layer3_semantic_match(
        job,
        session,
        cosine_threshold=cosine_threshold,
        embedder=embedder or get_embedder(),
    )
    if l3_hit is not None:
        match_id, sim = l3_hit
        return DedupResult(
            is_new=False,
            duplicate_of_id=match_id,
            sim=sim,
            layer_hit=3,
        )

    return DedupResult(
        is_new=True,
        duplicate_of_id=None,
        sim=None,
        layer_hit=None,
    )


# ---------------------------------------------------------------------------
# Back-compat shim for the A-03 scaffold signature.
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class DedupOutcome:
    """Legacy outcome shape kept for ``core.agents.__init__`` re-exports.

    The A-03 scaffold imported :class:`DedupOutcome` and
    :func:`dedup_and_link` from here; ``core/agents/__init__.py`` is
    out of scope for A-06 so we preserve the symbols.
    """

    canonical_id: Any
    duplicate_of: Any
    layer_hit: str


async def dedup_and_link(
    posting: Any,
    state: Any,
) -> DedupOutcome:
    """Legacy entry point. A-11 wires this to the new :func:`dedup` flow.

    Raises:
        NotImplementedError: Coordinator-level hook is scheduled in
            A-11. Use :func:`dedup` directly from the ingest loop until
            the coordinator lands.
    """
    raise NotImplementedError("A-11")


__all__ = (
    "COSINE_THRESHOLD_FLOOR",
    "DedupOutcome",
    "DedupResult",
    "LayerHit",
    "dedup",
    "dedup_and_link",
    "normalize_location",
)
