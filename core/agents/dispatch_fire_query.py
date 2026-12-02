"""Fire-query dispatch for the autonomous-discovery agent (A-15).

Split from :mod:`core.agents.dispatch` because the LinkedIn / Tavily
fan-out, per-row :class:`JobPostingDTO` build, :class:`AgentCompany`
upsert, 3-layer dedup, and :class:`AgentJobPosting` INSERT path together
push :func:`_fire_query` well past the 120 LOC cohesion budget.

Invariants (per blueprint §14.2):

* **No LLM traffic.** The LinkedIn guest endpoint returns structured
  JSON-in-HTML; :class:`ExtractionCascade` Path D (the LLM probe) is
  never hit from this path. Tavily is a retrieval tool, not an LLM.
* **Failure never re-raises.** Every external hop is wrapped; on
  LinkedIn 429 / timeout / 5xx or any unexpected exception, this
  function returns ``{"outcome": "error", ...}`` after a structlog
  event. The tick loop must keep running.
* **One fresh session per call.** The caller's coordinator holds no
  DB session across the LinkedIn fetch; :func:`_fire_query` opens its
  own :class:`AsyncSession` via ``coord.session_factory`` and commits
  at the end.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse
from uuid import UUID, uuid4

from sqlalchemy import text
import structlog
import tomli

from core.agents.adapters.web_search import SupportsExtract
from core.agents.canonical_name import canonical_name_from_domain
from core.agents.dedup import dedup
from core.agents.metrics import agent_queries_fired_total
from core.agents.models import (
    AgentCompany,
    AgentJobPosting,
    AgentQuery,
    CompanyStatus,
    JobPostingStatus,
    JobWorkType,
)
from core.agents.schemas import (
    CompanyDTO,
    JobPostingDTO,
    JobPostingProvenanceDTO,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from core.agents.coordinator import Coordinator
    from core.agents.tasks import Task


log = structlog.get_logger("agent.dispatch.fire_query")

# Per-query LinkedIn result cap. Keeps the guest endpoint's QPS headroom
# intact when dozens of seed queries fan out on the first tick.
_LINKEDIN_RESULT_LIMIT: int = 10
_LINKEDIN_LOCATIONS_FALLBACK: tuple[str, ...] = (
    "European Union",
    "United Kingdom",
    "Germany",
)
# Tavily default — the retrieval tool returns link results, not job rows;
# we treat each URL as a candidate posting only when it looks like a
# careers-page URL.
_WEB_RESULT_LIMIT: int = 10
_CAREERS_HINT_RE = re.compile(
    r"(jobs?|careers?|hiring|apply|greenhouse|lever|workable|ashby)",
    re.IGNORECASE,
)
# Cap on concurrent /extract calls per fire_query tick. Tavily's per-
# domain rate limit sits at 1 qps; three concurrent extracts keep the
# fan-out useful without tripping the bucket, and the 24 h response
# cache makes subsequent ticks effectively free.
_EXTRACT_CONCURRENCY: int = 3


_ALLOWED_QUERY_CHANNELS: frozenset[str] = frozenset(
    {
        "google",
        "linkedin",
        "duckduckgo",
        "hn",
        "twitter",
        "greenhouse",
        "lever",
    }
)


async def _record_query_row(
    coord: Coordinator,
    *,
    text_: str,
    channel: str,
    intent: str,
    yield_count: int,
    fired_ts: datetime,
) -> None:
    """Persist one ``AgentQuery`` row so the dashboard's Queries tab reflects
    every fire_query tick. The ``agent_queries`` CHECK constraints restrict
    the channel to a fixed set; map ``web`` onto ``google`` since both ride
    the same retrieval path. Failures are logged and swallowed — the
    activity-log is best-effort and must never break the tick. The row's
    ``cost_decay`` starts at 1.0 and decays on the scheduler side.
    """
    safe_channel = "google" if channel == "web" else channel
    if safe_channel not in _ALLOWED_QUERY_CHANNELS:
        return
    try:
        async with coord.session_factory() as session:
            row = AgentQuery(
                text=text_[:500],
                intent=intent,  # type: ignore[arg-type]
                channel=safe_channel,  # type: ignore[arg-type]
                fired_ts=fired_ts,
                yield_count=max(0, yield_count),
                cost_decay=1.0,
                session_id=coord.run_id,
                meta_={"source": "fire_query"},
            )
            session.add(row)
            await session.commit()
    except Exception as exc:
        log.warning(
            "fire_query.record_query_failed",
            channel=channel,
            error=str(exc),
        )


async def fire_query(coord: Coordinator, task: Task) -> dict[str, Any]:
    """Fire one seed / expansion query; branch on ``channel``.

    Contract:
        * ``task.metadata["text"]`` — required; the keyword string.
        * ``task.metadata["channel"]`` — required; ``linkedin`` /
          ``google`` / ``duckduckgo`` / ``web`` / ``hn`` / ``greenhouse``
          / ``lever`` / ``twitter``.

    Returns:
        ``{"outcome": "ok", "kind": "fire_query", "new": int,
        "dup": int, "channel": channel}`` on success;
        ``{"outcome": "skipped", "reason": ...}`` when the channel is
        not wired or the query is empty;
        ``{"outcome": "error", "kind": "fire_query", ...}`` on any
        transport failure.
    """
    text_ = (task.metadata.get("text") or "").strip()
    channel = (task.metadata.get("channel") or "").strip().lower()
    if not text_:
        return {"outcome": "skipped", "reason": "no_text"}
    if not channel:
        return {"outcome": "skipped", "reason": "no_channel"}

    if channel == "linkedin":
        raw_rows = await _fetch_linkedin(text_)
        # T-507 step D — optionally fan out to Tavily for seed queries
        # whose historical yield_count is low. Default-off; respects the
        # per-tick Tavily cap on the coordinator. LinkedIn rows stay
        # authoritative — the augment adds more candidate URLs for the
        # downstream scorer without changing the primary-channel yield.
        await _augment_with_tavily(coord, task=task, query_text=text_)
    elif channel in {"google", "duckduckgo", "web"}:
        raw_rows = await _fetch_web(coord, text_)
        if raw_rows is None:
            return {"outcome": "skipped", "reason": "no_web_search_tool"}
    else:
        return {"outcome": "skipped", "reason": "channel_not_wired"}

    # Tolerate the retrieval tool raising at call time — _fetch_* helpers
    # catch their own exceptions, so a ``None`` here means "operator did
    # not configure the tool". Any unexpected ``Exception`` lands below.
    intent = (task.metadata.get("intent") or "seed").strip().lower()
    if intent not in {"seed", "expansion_probe", "recovery"}:
        intent = "seed"
    fired_ts = datetime.now(UTC)
    if not raw_rows:
        _inc_fired(channel)
        await _record_query_row(
            coord,
            text_=text_,
            channel=channel,
            intent=intent,
            yield_count=0,
            fired_ts=fired_ts,
        )
        return {
            "outcome": "ok",
            "kind": "fire_query",
            "new": 0,
            "dup": 0,
            "channel": channel,
        }

    try:
        new_count, dup_count = await _persist_rows(
            coord=coord,
            task=task,
            channel=channel,
            raw_rows=raw_rows,
        )
    except Exception:
        log.exception("fire_query.persist_failed", channel=channel)
        _inc_fired(channel)
        return {"outcome": "error", "kind": "fire_query", "channel": channel}

    _inc_fired(channel)
    await _record_query_row(
        coord,
        text_=text_,
        channel=channel,
        intent=intent,
        yield_count=int(new_count) + int(dup_count),
        fired_ts=fired_ts,
    )
    # Coordinator._tally_outcome folds ``new`` into the tick-level
    # ``new_postings`` counter from the returned outcome dict; no need
    # to poke a private attribute on the coordinator here.
    return {
        "outcome": "ok",
        "kind": "fire_query",
        "new": int(new_count),
        "dup": int(dup_count),
        "channel": channel,
    }


# --------------------------------------------------------------------------- #
# Channel fetchers.
# --------------------------------------------------------------------------- #


async def _augment_with_tavily(
    coord: Coordinator,
    *,
    task: Task,
    query_text: str,
) -> None:
    """Augment a seed query with a Tavily result set when gated on.

    Called from :func:`fire_query` right after the primary channel
    returns but before any persistence. Gating + audit emission live
    inside :func:`core.agents.tavily_augment.fire_query_augment_seed`;
    this helper only supplies the task-level inputs (intent, yield
    count, coordinator-local budget).

    No-op when the feature flag is off, the task is not a seed, the
    yield count is already high, or any Tavily adapter failure — the
    augment is strictly additive and never load-bearing.
    """
    from core.agents.tavily_augment import (
        fire_query_augment_seed,
    )

    intent = (task.metadata.get("intent") or "seed").strip().lower()
    if intent != "seed":
        return
    # ``yield_count`` metadata is populated by the scheduler when the
    # task is promoted from an :class:`AgentQuery` row; seed-path tasks
    # with no DB row yet use the 0 default so the augmentor always
    # considers them under-performing.
    yield_count = int(task.metadata.get("yield_count") or 0)
    try:
        await fire_query_augment_seed(
            query_text=query_text,
            query_yield_count=yield_count,
            config=coord.config,
            budget=getattr(coord, "tavily_budget", None),
            audit=getattr(coord, "audit", None),
            # MT-254: forward the owning user so the global Tavily
            # wallet can apply per-user fairness on top of the
            # process-wide ceiling.
            user_id=getattr(coord, "user_id", None),
        )
    except Exception as exc:
        log.warning(
            "fire_query.augment.failed",
            query=query_text[:120],
            error=str(exc),
        )


_LINKEDIN_FIRE_FETCH_TTL_SECONDS: int = 30 * 60


def _fire_linkedin_cache_key(query_text: str, location: str) -> str:
    """Return the shared-fetch Redis key for one fire_query LinkedIn slice.

    Mirrors :func:`flows.ingest._shared_fetch_cache_key` but lives next
    to the agent path because dispatch_fire_query must not depend on
    ``flows.ingest`` (the dependency runs the other way through
    ``promote_agent_postings_to_ingest``).
    """
    from hashlib import sha256

    payload = (
        f"q={query_text.strip().lower()}|loc={location.strip().lower()}"
        f"|lim={_LINKEDIN_RESULT_LIMIT}"
    )
    digest = sha256(payload.encode("utf-8")).hexdigest()[:32]
    return f"ingest:fetch:linkedin:fire:{digest}"


async def _fetch_linkedin(query_text: str) -> list[dict[str, Any]]:
    """Call the A-00 LinkedIn guest adapter across the primary locations.

    Silently swallows any exception (429 / timeout / parser fault) and
    returns the rows collected so far. An empty list is a perfectly
    valid outcome — the tick continues.

    MT-235: per-location fetches are cached via Redis ``single_flight``
    so two tenants firing the same ``(query, location)`` slice within
    30 minutes share the same upstream HTTP fetch. Each tenant still
    runs the loop and applies the same downstream parse / dedup, but
    the wire-cost layer collapses to one. Cache misses fall through to
    the original adapter path — Redis-down or empty results never
    block the tick.
    """
    # Lazy import keeps the dispatch module import-graph minimal — the
    # adapter transitively imports httpx + bs4 + redis.
    from core.cache.redis_helper import cache as _redis_cache
    from core.sources.linkedin.api import (
        LinkedInAdapter,
    )

    locations = _load_linkedin_locations() or list(_LINKEDIN_LOCATIONS_FALLBACK)
    adapter = LinkedInAdapter(credentials={}, rate_limit_qps=1.0)
    collected: list[dict[str, Any]] = []
    initialized = False
    try:
        for loc in locations:
            cache_key = _fire_linkedin_cache_key(query_text, loc)

            async def _compute(loc=loc) -> list[dict[str, Any]]:
                """Fetch one ``(query, loc)`` slice via the guest adapter."""
                # Defer ``initialize()`` until we actually need to hit
                # the wire — a tick whose every location is cached now
                # avoids opening the adapter HTTP client at all.
                nonlocal initialized
                if not initialized:
                    await adapter.initialize()
                    initialized = True
                return await adapter.search_jobs(
                    query=query_text,
                    location=loc,
                    limit=_LINKEDIN_RESULT_LIMIT,
                )

            try:
                batch = await _redis_cache.single_flight(
                    cache_key,
                    ttl=_LINKEDIN_FIRE_FETCH_TTL_SECONDS,
                    compute_fn=_compute,
                    cache_predicate=bool,
                )
            except Exception as exc:
                log.warning(
                    "fire_query.linkedin.location_failed",
                    location=loc,
                    error=str(exc),
                )
                continue
            collected.extend(batch or [])
    finally:
        try:
            await adapter.aclose()
        except Exception as exc:  # best-effort close, never raise
            log.debug("fire_query.adapter.aclose_failed", error=str(exc))
    return collected


async def _fetch_web(
    coord: Coordinator,
    query_text: str,
) -> list[dict[str, Any]] | None:
    """Resolve the gated web-search tool and run ``query_text``.

    When the resolved tool satisfies :class:`SupportsExtract` the helper
    concurrently enriches every careers-shaped result with Tavily
    ``/extract`` (capped at :data:`_EXTRACT_CONCURRENCY` inflight,
    24 h-cached downstream) so the scorer sees real posting markdown
    instead of a 200-char snippet. Extract failures downgrade the row
    back to the snippet cleanly — the enrichment is never load-bearing.

    Returns ``None`` when no tool is enabled (Tavily off / no API key) so
    the caller can surface ``reason=no_web_search_tool``. Returns a
    possibly-empty list of raw-row dicts otherwise.
    """
    from core.agents.adapters.web_search import (
        get_enabled_web_search,
    )
    from core.agents.config import TavilySkipReason
    from core.agents.tavily_gate import emit_called, emit_skipped

    audit = getattr(coord, "audit", None)
    # MT-593: forward coordinator's user_id so the Tavily adapter
    # namespaces its per-domain bucket per tenant.
    tool = get_enabled_web_search(
        coord.config,
        user_id=getattr(coord, "user_id", None),
    )
    if tool is None:
        await emit_skipped(
            audit,
            reason=TavilySkipReason.NO_KEY,
            site="fire_query_web",
        )
        return None
    await emit_called(audit, site="fire_query_web")
    try:
        hits = await tool.search(query_text, max_results=_WEB_RESULT_LIMIT)
    except Exception as exc:
        log.warning("fire_query.web.search_failed", error=str(exc))
        await emit_skipped(
            audit,
            reason=TavilySkipReason.RATE_LIMIT,
            site="fire_query_web",
            extra={"error": type(exc).__name__},
        )
        return []
    rows: list[dict[str, Any]] = []
    for hit in hits:
        url = getattr(hit, "url", "") or ""
        if not url:
            continue
        # Filter to careers-page-looking URLs so we do not mint a row for
        # every blog post the tool ranks alongside the real jobs.
        if not _CAREERS_HINT_RE.search(url):
            continue
        rows.append(
            {
                "title": getattr(hit, "title", "") or "",
                "company": _company_from_url(url),
                "location": "",
                "url": url,
                "description": getattr(hit, "snippet", "") or "",
                "external_id": f"web:{url}",
            },
        )
    if rows and isinstance(tool, SupportsExtract):
        await _enrich_with_extract(rows, tool=tool)
    return rows


async def _enrich_with_extract(
    rows: list[dict[str, Any]],
    *,
    tool: SupportsExtract,
) -> None:
    """Splice Tavily ``/extract`` markdown into each row's description.

    Mutates ``rows`` in place; capped at :data:`_EXTRACT_CONCURRENCY`
    concurrent HTTP calls. Any per-URL extract failure is swallowed and
    the original snippet is left untouched.
    """
    sem = asyncio.Semaphore(_EXTRACT_CONCURRENCY)

    async def _run_one(row: dict[str, Any]) -> None:
        async with sem:
            try:
                payload = await tool.extract(str(row["url"]))
            except Exception as exc:  # adapter itself already logs
                log.debug(
                    "fire_query.web.extract_failed",
                    url=row.get("url"),
                    error=str(exc),
                )
                return
        if not payload:
            return
        markdown = payload.get("markdown") or payload.get("raw_content")
        if isinstance(markdown, str) and markdown.strip():
            row["description"] = markdown

    await asyncio.gather(
        *(_run_one(row) for row in rows),
        return_exceptions=False,
    )


def _load_linkedin_locations() -> list[str]:
    """Read ``config/search_queries.toml`` for the LinkedIn primary list.

    Returns an empty list when the file is missing or the TOML shape is
    unexpected — the caller falls back to a built-in triple.
    """
    try:
        path = Path("config") / "search_queries.toml"
        if not path.exists():
            return []
        with path.open("rb") as fp:
            cfg = tomli.load(fp)
        entry = (
            cfg.get("search", {})
            .get("linkedin", {})
            .get("locations", {})
            .get("primary", [])
        )
        return [s for s in entry if isinstance(s, str) and s.strip()]
    except Exception:
        log.debug("fire_query.locations.toml_load_failed", exc_info=True)
        return []


# --------------------------------------------------------------------------- #
# Persistence — dedup + AgentCompany upsert + AgentJobPosting INSERT.
# --------------------------------------------------------------------------- #


async def _persist_rows(
    *,
    coord: Coordinator,
    task: Task,
    channel: str,
    raw_rows: list[dict[str, Any]],
) -> tuple[int, int]:
    """Commit every ``raw_row`` through dedup + AgentJobPosting INSERT.

    Returns ``(new_count, dup_count)`` for the caller to roll up.
    """
    now = datetime.now(UTC)
    # A-15's promote_agent_postings_to_ingest prepends ``agent_`` when
    # mirroring into job_listings, so agent_job_postings.source_channel
    # stores the RAW channel name (``linkedin``, ``greenhouse``, ...).
    # Prefixing here would land as ``agent_agent_linkedin`` downstream.
    source_channel = channel
    new_count = 0
    dup_count = 0

    async with coord.session_factory() as session:
        for raw in raw_rows:
            # SAVEPOINT per row: a per-row SQLAlchemy failure (unique-
            # constraint race on agent_companies, pgvector column-length
            # mismatch, dedup embedder timeout after a partial write)
            # otherwise poisons the outer txn and every subsequent row
            # + the final ``session.commit()`` raise. Nested begin rolls
            # back only the failing sub-txn so the next row lands on a
            # clean cursor — mirrors the pattern in
            # ``flows/agent_ingest.py:223``.
            savepoint = await session.begin_nested()
            try:
                dto = await _raw_to_dto(
                    raw=raw,
                    source_channel=source_channel,
                    session=session,
                    task=task,
                    now=now,
                )
                if dto is None:
                    await savepoint.rollback()
                    continue
                result = await dedup(dto, session)
                if result.is_new:
                    await _insert_posting(session, dto=dto, now=now)
                    new_count += 1
                else:
                    # The incoming DTO was never INSERTed; for L2/L3
                    # matches we intentionally drop the row to preserve
                    # the blueprint §6.1 one-row-per-posting invariant.
                    dup_count += 1
                await savepoint.commit()
            except Exception:
                await savepoint.rollback()
                log.exception(
                    "fire_query.row_failed",
                    channel=channel,
                    external_id=raw.get("external_id") or raw.get("entityUrn"),
                )
        # yield_count bump — best-effort, keyed by target_id. Wrapped in
        # a savepoint too so a bad UPDATE (e.g., stale enum) never burns
        # the whole batch's successful inserts.
        try:
            savepoint = await session.begin_nested()
            await _bump_yield_count(
                session,
                target_id=task.target_id,
                delta=new_count,
            )
            await savepoint.commit()
        except Exception:
            await savepoint.rollback()
            log.debug("fire_query.yield_count.outer_rollback", exc_info=True)
        await session.commit()
    return new_count, dup_count


async def _raw_to_dto(
    *,
    raw: dict[str, Any],
    source_channel: str,
    session: AsyncSession,
    task: Task,
    now: datetime,
) -> JobPostingDTO | None:
    """Build a :class:`JobPostingDTO` from one raw adapter row.

    Also upserts the backing :class:`AgentCompany` so dedup Layer 2's
    domain lookup succeeds on future rows from the same company.
    """
    external_id = _derive_external_id(raw)
    if not external_id:
        return None
    role_title = str(
        raw.get("title") or raw.get("role_title") or raw.get("name") or "",
    ).strip()
    if not role_title:
        return None
    role_location = _coalesce_str(
        raw.get("formattedLocation"),
        raw.get("location"),
        raw.get("role_location"),
    )
    apply_url = _coalesce_str(
        raw.get("jobUrl"),
        raw.get("apply_url"),
        raw.get("url"),
        raw.get("jobPostingUrl"),
    )
    if not apply_url:
        # The DTO pins ``apply_url`` as required; fabricate a canonical
        # LinkedIn view link when the card had no explicit URL.
        apply_url = f"https://www.linkedin.com/jobs/view/{external_id}/"

    company_name = _coalesce_str(
        raw.get("companyName"),
        raw.get("company"),
        raw.get("company_title"),
    )
    description_text = _coalesce_description(raw.get("description"))

    company_dto = await _upsert_company(
        session,
        name=company_name or "Unknown",
        apply_url=apply_url,
        source_channel=source_channel,
    )
    posted_date = _parse_listed_at(raw.get("listedAt"))

    return JobPostingDTO(
        uuid=uuid4(),
        company=company_dto,
        external_id=external_id,
        source_channel=source_channel,
        role_title=role_title[:500],
        role_location=(role_location or None),
        work_type=JobWorkType.UNKNOWN,
        description_text=description_text or None,
        apply_url=apply_url[:2000],
        posted_date=posted_date,
        first_seen_ts=now,
        provenance=JobPostingProvenanceDTO(
            query_id=task.target_id,
            signal_ids=[],
            probe_ids=[],
        ),
    )


async def _upsert_company(
    session: AsyncSession,
    *,
    name: str,
    apply_url: str,
    source_channel: str,
) -> CompanyDTO:
    """Return a :class:`CompanyDTO` whose row exists in ``agent_companies``.

    Domain is derived from ``apply_url`` (e.g.
    ``https://example.com/careers`` → ``example.com``). For LinkedIn
    guest rows every apply_url is ``www.linkedin.com`` so we fall back
    to a slug of the company name to keep the domain-per-company
    invariant intact.
    """
    domain = _derive_domain(name=name, apply_url=apply_url)
    row = await session.execute(
        text("SELECT id, uuid FROM agent_companies WHERE domain = :d LIMIT 1"),
        {"d": domain},
    )
    existing = row.first()
    now = datetime.now(UTC)
    if existing is not None:
        return CompanyDTO(
            uuid=UUID(str(existing.uuid)),
            name_canonical=name[:300] or domain,
            domain=domain,
            aliases=[],
            ats={},
            careers_url=None,
            discovered_via=None,
            hiring_probability=0.3,
            status=CompanyStatus.DORMANT,
            first_seen_ts=now,
            metadata={},
        )
    # Prefer the adapter-supplied name; fall back to the domain
    # canonicaliser (strips www/careers/ats, Title-Cases slugs) so
    # LinkedIn rows with placeholder company names still land with a
    # readable row.
    canonical = (
        (name.strip() if isinstance(name, str) and name.strip() else None)
        or canonical_name_from_domain(domain)
        or domain.split(".", 1)[0].capitalize()
    )
    company = AgentCompany(
        name_canonical=canonical[:300],
        domain=domain,
        hiring_probability=0.3,
        status=CompanyStatus.DORMANT,
        discovered_via=source_channel,
    )
    session.add(company)
    await session.flush()
    return CompanyDTO(
        uuid=company.uuid,
        name_canonical=company.name_canonical,
        domain=company.domain,
        aliases=[],
        ats={},
        careers_url=None,
        discovered_via=company.discovered_via,
        hiring_probability=company.hiring_probability,
        status=company.status,
        first_seen_ts=now,
        metadata={},
    )


async def _insert_posting(
    session: AsyncSession,
    *,
    dto: JobPostingDTO,
    now: datetime,
) -> None:
    """INSERT an ``agent_job_postings`` row from ``dto``."""
    # Resolve company_id — we just upserted the company row in this
    # same transaction so the row is guaranteed to exist.
    row = await session.execute(
        text("SELECT id FROM agent_companies WHERE domain = :d LIMIT 1"),
        {"d": dto.company.domain},
    )
    comp = row.first()
    if comp is None:
        log.warning(
            "fire_query.insert.company_missing",
            domain=dto.company.domain,
            external_id=dto.external_id,
        )
        return
    posting = AgentJobPosting(
        uuid=dto.uuid,
        company_id=int(comp.id),
        external_id=dto.external_id,
        source_channel=dto.source_channel,
        role_title=dto.role_title,
        role_location=dto.role_location,
        work_type=dto.work_type,
        description_text=dto.description_text,
        apply_url=dto.apply_url,
        posted_date=dto.posted_date,
        first_seen_ts=dto.first_seen_ts or now,
        status=JobPostingStatus.LIVE,
        provenance={
            "query_id": str(dto.provenance.query_id)
            if dto.provenance.query_id
            else None,
            "signal_ids": [str(s) for s in dto.provenance.signal_ids],
            "probe_ids": [str(p) for p in dto.provenance.probe_ids],
        },
    )
    session.add(posting)
    await session.flush()


async def _bump_yield_count(
    session: AsyncSession,
    *,
    target_id: UUID,
    delta: int,
) -> None:
    """Increment ``agent_queries.yield_count`` by ``delta`` for ``target_id``.

    No-op when the row is absent (seed-path tasks mint a random
    ``target_id`` that has no matching row) or when ``delta`` is zero.
    """
    if delta <= 0:
        return
    try:
        await session.execute(
            text(
                "UPDATE agent_queries SET yield_count = yield_count + :d, "
                "fired_ts = COALESCE(fired_ts, now()) WHERE uuid = :u",
            ),
            {"d": int(delta), "u": str(target_id)},
        )
    except Exception:
        log.debug(
            "fire_query.yield_count.bump_failed",
            target_id=str(target_id),
            exc_info=True,
        )


# --------------------------------------------------------------------------- #
# Pure helpers — no I/O.
# --------------------------------------------------------------------------- #


def _coalesce_str(*values: Any) -> str:
    """Return the first non-empty string; lowercased falsy inputs skipped."""
    for v in values:
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    return ""


def _coalesce_description(value: Any) -> str:
    """Unwrap the LinkedIn ``description`` shape (str or ``{text: ...}``)."""
    if value is None:
        return ""
    if isinstance(value, dict):
        return str(
            value.get("text") or value.get("plainText") or "",
        ).strip()
    if isinstance(value, list):
        return "\n".join(str(x) for x in value).strip()
    return str(value).strip()


def _derive_external_id(raw: dict[str, Any]) -> str:
    """Pluck a stable id from a raw row; prefers explicit fields.

    LinkedIn reshapes its cards to ``entityUrn = urn:li:jobPosting:<id>``
    — the numeric tail is the external id. Web-search rows carry
    ``external_id = "web:<url>"`` built upstream.
    """
    ext = raw.get("external_id")
    if ext:
        return str(ext)[:200]
    urn = raw.get("entityUrn")
    if urn:
        tail = str(urn).rsplit(":", 1)[-1]
        if tail:
            return tail[:200]
    url = _coalesce_str(raw.get("jobUrl"), raw.get("url"))
    if url:
        return url[:200]
    return ""


def _company_from_url(url: str) -> str:
    """Best-effort company name extracted from a URL hostname.

    Routes through :func:`canonical_name_from_domain` so noise
    sub-domains (``www``, ``careers``, ``ats``) are stripped and ATS
    tenant slugs (``acme.greenhouse.io``) are unwrapped uniformly.
    """
    try:
        host = urlparse(url).hostname or ""
    except Exception:
        return ""
    if not host:
        return ""
    return canonical_name_from_domain(host) or ""


def _derive_domain(*, name: str, apply_url: str) -> str:
    """Return a lowercased domain for the ``agent_companies`` upsert.

    Rules:

    * ``apply_url`` host is used when it is not one of the known
      aggregator domains (``www.linkedin.com``, ``linkedin.com``).
    * Otherwise a slug of ``name`` + ``.linkedin.local`` is used so two
      different companies on LinkedIn never collide on the same pseudo-
      domain while still remaining scoped to the agent's own namespace.
    """
    host = ""
    try:
        host = (urlparse(apply_url).hostname or "").lower()
    except Exception:
        host = ""
    host = host.removeprefix("www.")
    if host and host not in {"linkedin.com", "lnkd.in"}:
        return host
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "unknown").strip().lower()).strip("-")
    if not slug:
        slug = "unknown"
    return f"{slug}.linkedin.local"


def _parse_listed_at(value: Any) -> datetime | None:
    """Convert a LinkedIn millisecond epoch to an aware UTC ``datetime``."""
    if value is None:
        return None
    try:
        ms = float(value)
        if ms <= 0:
            return None
        return datetime.fromtimestamp(ms / 1000.0, tz=UTC)
    except (TypeError, ValueError, OSError):
        return None


def _inc_fired(channel: str) -> None:
    """Increment the ``agent_queries_fired_total{channel}`` counter."""
    counter = agent_queries_fired_total
    if counter is None:
        return
    try:
        counter.labels(channel=channel).inc()
    except Exception:
        log.debug("fire_query.metric.inc_failed", channel=channel)


__all__ = ("fire_query",)
