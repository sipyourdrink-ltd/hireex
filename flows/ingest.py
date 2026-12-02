"""Research-agent ingest flow.

Prefect flow that orchestrates the research agent's reads against
cited third-party sources (Greenhouse, Lever, Ashby, Workable,
LinkedIn, Indeed, Glassdoor, RemoteOK, We Work Remotely, etc.) and
lands canonical opportunity records in the per-tenant table. Records
become entries in the customer's daily Briefing per the artefact set
in brand-reframe-master.md §5; the third-party hyperlinks are
presented to the customer as bibliographic provenance, not
deliverables.
"""

import asyncio
from asyncio import Semaphore
import contextlib
from datetime import UTC, datetime
from hashlib import sha256
import inspect
import json
import logging
import os
import pathlib
import random
import sys
import time
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from tenacity import retry, stop_after_attempt, wait_fixed

from core.cache.redis_helper import cache as _redis_cache
from core.checkpoint import IngestCheckpoint
from core.config import _default_user_id, get_settings_for_user
from core.db.engine import get_session
from core.db.models import FilteredJobListing, JobListing
from core.filters import Stoplists, is_query_relevant
from core.filters.llm_prefilter import LLMPrefilter
from core.semantic import (
    is_enabled as _semantic_enabled,
    persist_embedding,
    record_hit,
    record_miss,
    semantic_lookup,
)
from core.sources import all_sources, get_enabled_names
from core.utils.dedup import generate_job_id
from flows.agent_ingest import (
    AgentDisabledError,
    promote_agent_postings_to_ingest,
)

# MT-235: shared-fetch single-flight TTL. Two users with the same
# (source, query, location, filters) tuple within this window share one
# upstream HTTP fetch instead of paying for it per tenant. 30 minutes
# matches the auto-pipeline supervisor's ingest cycle (1800s in
# ``api/supervisor.py::_DEFAULT_INTERVALS``) so a fresh fetch lands on
# the next cycle boundary; shorter windows defeat the purpose, longer
# ones risk staleness across cycle boundaries. Override via
# ``HIREEX_INGEST_SHARED_FETCH_TTL`` (seconds) for tests / ops tuning.
_SHARED_FETCH_TTL_SECONDS_DEFAULT: int = 30 * 60


def _shared_fetch_ttl_seconds() -> int:
    """Return the shared-fetch cache TTL with a 60s floor."""
    raw = os.environ.get("HIREEX_INGEST_SHARED_FETCH_TTL", "").strip()
    if not raw:
        return _SHARED_FETCH_TTL_SECONDS_DEFAULT
    try:
        return max(60, int(raw))
    except ValueError:
        return _SHARED_FETCH_TTL_SECONDS_DEFAULT


def _shared_fetch_cache_key(
    source: str,
    query: str,
    location: str | None,
    limit: int,
    filters: dict[str, Any],
) -> str:
    """Build a deterministic Redis key for ``fetch_jobs_from_source``.

    The key folds source + query + location + result-shape filters so two
    callers asking for the same upstream slice collide on the same key.
    ``limit`` is part of the key so a request for 50 cannot satisfy a
    request for 100 from cache; ``filters`` is sorted JSON so dict-order
    cannot fragment the cache.
    """
    payload = json.dumps(
        {
            "src": source,
            "q": (query or "").strip().lower(),
            "loc": (location or "").strip().lower(),
            "limit": int(limit),
            "f": filters,
        },
        sort_keys=True,
        default=str,
    )
    digest = sha256(payload.encode("utf-8")).hexdigest()[:32]
    return f"ingest:fetch:{source}:{digest}"


logger = logging.getLogger(__name__)


def get_run_logger() -> logging.Logger:
    """Return the flow logger.

    Post-MT-650 (Prefect rip): ``get_run_logger`` is a thin shim over
    :func:`logging.getLogger` so call sites (and the test fixtures that
    monkeypatch this name) keep working without churn. The Prefect
    runtime was never wired (no Prefect Server, no work pool, no
    ``PREFECT_API_URL``); the decorator only delivered retries +
    structured logging — both replaced by ``tenacity`` and stdlib
    ``logging`` respectively.
    """
    return logging.getLogger("hireex.flow.ingest")


# Country/region → LinkedIn `geoUrn` numeric code. Consumed by
# `fetch_jobs_from_source` so the hard geo filter wins over the text
# `locationFallback` (which LinkedIn re-resolves via exit IP — this
# can pin results to the session's home country without an explicit
# geoUrn). Handles cross-referenced to LinkedIn geo resolver; same
# values as
# `config/search_queries.toml::[search.linkedin.locations].include_geo_ids`.
LOCATION_TO_GEO_ID: dict[str, int] = {
    "Remote": 92000000,  # World
    "Worldwide": 92000000,
    "Global": 92000000,
    "European Union": 90009551,
    "EU": 90009551,
    "Europe, Middle East and Africa": 91000000,
    "EMEA": 91000000,
    "United Kingdom": 101165590,
    "UK": 101165590,
    "Germany": 101282230,
    "Netherlands": 102890719,
    "France": 105015875,
    "Spain": 105646813,
    "Israel": 101620260,
    "IL": 101620260,
    "Tel Aviv": 101620260,
    # Wider remote-friendly hub set (feat/tune-remote round 2)
    "United States": 103644278,
    "USA": 103644278,
    "US": 103644278,
    "Canada": 101174742,
    "Australia": 101452733,
    "Ireland": 104738515,
    "Switzerland": 106693272,
    "Sweden": 105117694,
    "Denmark": 104514075,
    "Norway": 103819153,
    "Finland": 100456013,
    "Singapore": 102454443,
    "Portugal": 100364837,
    "Austria": 103883259,
    "Belgium": 100565514,
    "New Zealand": 105490917,
    "Japan": 101355337,
    # Extra high-pay remote-friendly hubs (feat/tune-remote round 3,
    # 2026-04-22 websearch pass).
    "Iceland": 105238872,
    "Luxembourg": 104042105,
    "United Arab Emirates": 104305776,
    "UAE": 104305776,
    "Dubai": 104305776,
    "Poland": 105072130,
    "Czech Republic": 104508036,
    "Czechia": 104508036,
    "Romania": 106670623,
    "Estonia": 102974008,
}


def _geo_id_for(location: str | None) -> int | None:
    """Return the numeric Voyager geoUrn for a location string, or None."""
    if not location:
        return None
    return LOCATION_TO_GEO_ID.get(location.strip())


def dump_payload_to_file(data: dict[str, Any], prefix: str = "payload") -> str | None:
    """
    Dumps a payload to a JSON file for debugging purposes

    Args:
        data: The data to dump
        prefix: Prefix for the filename

    Returns:
        Path to the created file or None if logging is disabled
    """
    # Check if logging is disabled (default: disabled for performance)
    if (
        os.environ.get("DISABLE_JOB_LOGS", "true").lower() == "true"
        or os.environ.get("HIREEX_DEBUG_LOGGING", "").lower() != "true"
    ):
        logger.debug(f"Job payload logging disabled: {prefix}")
        return None

    # Create logs directory if it doesn't exist
    logs_dir = pathlib.Path("logs")
    logs_dir.mkdir(exist_ok=True)

    # Create filename with timestamp
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{prefix}_{timestamp}.json"
    filepath = logs_dir / filename

    # Write data to file with pretty formatting
    with open(filepath, "w") as f:
        json.dump(data, f, indent=2, default=str)

    logger.info(f"Dumped payload to {filepath}")
    return str(filepath)


@retry(stop=stop_after_attempt(4), wait=wait_fixed(5), reraise=True)
async def fetch_jobs_from_source(
    source_name: str,
    query: str,
    location: str | None = None,
    limit: int = 25,  # Increased default limit
    adapter: Any | None = None,  # Pre-initialized adapter for reuse
    credentials: dict | None = None,
    batch_size: int = 25,  # Process in larger batches
    batch_delay: tuple = (3, 8),  # Delay between batches (min, max) in seconds
    *,
    time_filter: str | None = None,
    # T-320 native LinkedIn filter params (forwarded to the adapter)
    listed_at_hours: int | None = None,
    experience_levels: list[int] | None = None,
    workplace_types: list[int] | None = None,
    easy_apply: bool = False,
    under_10_applicants: bool = False,
    geo_id: int | None = None,
) -> list[dict]:
    """
    Fetch jobs from a specific source.

    Args:
        source_name: Name of the source adapter
        query: Search query
        location: Location filter
        limit: Maximum number of results
        credentials: Source-specific credentials
        batch_size: Number of jobs to fetch in each batch
        batch_delay: Tuple of (min, max) seconds to wait between batches

    Returns:
        List of raw job data dictionaries
    """
    logger.info(
        f"Fetching jobs from {source_name} with query: '{query}', location: '{location}', limit: {limit}"
    )

    if adapter is None:
        raise ValueError(
            f"fetch_jobs_from_source requires a pre-initialized adapter for source={source_name!r}",
        )

    # Forward provider-specific filter kwargs only when the adapter advertises
    # support for them (currently: LinkedIn). Keeping this as an allow-list
    # avoids surprising simpler providers with unknown kwargs. ``offset``
    # is grouped here because the non-LinkedIn adapters (JobSpy, ATS-direct,
    # RSS) do not paginate — they return up to ``limit`` rows in one call
    # and re-fetching with a larger limit is cheaper than threading an
    # offset through every provider.
    extra_kwargs: dict[str, Any] = {}
    if adapter.source_name == "linkedin":
        extra_kwargs.update(
            time_filter=time_filter,
            listed_at_hours=listed_at_hours,
            experience_levels=experience_levels,
            workplace_types=workplace_types,
            geo_id=geo_id,
            easy_apply=easy_apply,
            under_10_applicants=under_10_applicants,
        )

    async def _compute_batches() -> list[dict]:
        """Run the actual upstream HTTP fan-out, paginating if supported."""
        collected: list[dict] = []
        remaining = limit
        while remaining > 0:
            current_batch = min(batch_size, remaining)
            logger.info(
                f"Fetching batch of {current_batch} jobs ({len(collected)}/{limit} total)",
            )

            search_kwargs: dict[str, Any] = {
                "query": query,
                "location": location,
                "limit": current_batch,
                **extra_kwargs,
            }
            # LinkedIn paginates via ``offset``; other adapters don't accept
            # it and would raise TypeError.
            if adapter.source_name == "linkedin":
                search_kwargs["offset"] = len(collected)

            batch = await adapter.search_jobs(**search_kwargs)

            # For non-paginating adapters, one call returns everything up to
            # ``limit``; repeating the loop would just re-fetch identical
            # rows. Break after the first batch for those.
            _paginates = adapter.source_name == "linkedin"

            # Ensure we do not exceed the requested limit even if API returns extra.
            if len(batch) > current_batch:
                logger.debug(
                    "API returned %s items, trimming to %s to respect limit",
                    len(batch),
                    current_batch,
                )
                batch = batch[:current_batch]

            if not batch:
                logger.warning("No jobs returned in batch, stopping")
                break

            # Skip debug logging in production for performance.
            if (
                len(collected) == 0
                and os.environ.get("HIREEX_DEBUG_LOGGING", "").lower() == "true"
            ):
                dump_filepath = dump_payload_to_file(
                    batch[:3],
                    f"{source_name}_search_sample",
                )
                logger.debug(f"Sample of search results saved to {dump_filepath}")

            collected.extend(batch)
            remaining -= len(batch)

            if not _paginates:
                # Adapter returned everything it will; a second call would
                # just re-fetch the same rows.
                break

            if remaining > 0:
                delay = random.uniform(batch_delay[0], batch_delay[1])
                logger.info(f"Waiting {delay:.2f}s before next batch")
                await asyncio.sleep(delay)
        return collected

    # MT-235: shared-fetch single-flight. Two tenants asking for the same
    # ``(source, query, location, filters, limit)`` slice within
    # ``_shared_fetch_ttl_seconds`` collide on one Redis key — the second
    # caller waits for the leader's write and returns the cached rows
    # without paying the upstream HTTP cost (LinkedIn rate-limit budget,
    # Tavily $/call). Cache_predicate=bool skips the write on empty
    # results so a transient empty fetch does not poison the next tick.
    cache_filters: dict[str, Any] = {
        "tf": time_filter,
        "lh": listed_at_hours,
        "el": list(experience_levels) if experience_levels else None,
        "wt": list(workplace_types) if workplace_types else None,
        "ea": bool(easy_apply),
        "ua": bool(under_10_applicants),
        "g": geo_id,
        # ``credentials`` deliberately not included — keys differ per
        # tenant but the upstream content does not, so collapsing them
        # is the whole point.
    }
    cache_key = _shared_fetch_cache_key(
        source_name,
        query,
        location,
        limit,
        cache_filters,
    )
    all_jobs = await _redis_cache.single_flight(
        cache_key,
        ttl=_shared_fetch_ttl_seconds(),
        compute_fn=_compute_batches,
        cache_predicate=bool,
    )

    logger.info(
        f"Total jobs fetched: {len(all_jobs)} (time_filter={time_filter}) "
        f"shared_fetch_key={cache_key[-12:]}",
    )
    return all_jobs


async def fetch_job_details(
    source_name: str,
    job_id: str,
    adapter: Any | None = None,
    credentials: dict | None = None,
) -> dict:
    """Fetch detailed information for a specific job via the given adapter.

    Args:
        source_name: Name of the source adapter (used for logging only).
        job_id: Job identifier.
        adapter: Pre-initialized SourceAdapter; must be provided — the
            real ingest path always threads one through via the registry.
        credentials: Legacy kwarg kept for test-mock compatibility; unused.

    Returns:
        Detailed job data dictionary from ``adapter.get_job_details``.
    """
    logger.info(f"Fetching job details for {job_id} from {source_name}")

    if adapter is None:
        raise ValueError(
            f"fetch_job_details requires a pre-initialized adapter for source={source_name!r}",
        )

    job_details = await adapter.get_job_details(job_id)

    # Debug-only summary logging. Field shapes are LinkedIn-flavoured but
    # harmless when absent on other providers.
    title = job_details.get("title", "N/A")
    company = (
        job_details.get("companyDetails", {})
        .get(
            "com.linkedin.voyager.deco.jobs.web.shared.WebCompactJobPostingCompany",
            {},
        )
        .get("companyResolutionResult", {})
        .get("name", "N/A")
    )
    description = (
        job_details.get("description", {}).get("text", "")
        if isinstance(job_details.get("description"), dict)
        else job_details.get("description", "")
    )
    description_length = len(description) if description else 0

    logger.info(
        f"Job details fetched for {job_id}: Title='{title}', Company='{company}'"
    )
    logger.info(f"Description length: {description_length} chars")

    important_fields = [
        "title",
        "formattedLocation",
        "listedAt",
        "expireAt",
        "workplaceTypesResolutionResults",
        "jobState",
        "applies",
        "entityUrn",
        "applyMethod",
    ]

    logger.debug("Key fields from job details:")
    for field in important_fields:
        if field in job_details:
            value = job_details[field]
            if isinstance(value, dict):
                logger.debug(f"  {field}: <dict with {len(value)} keys>")
            elif isinstance(value, list):
                logger.debug(f"  {field}: <list with {len(value)} items>")
            else:
                logger.debug(f"  {field}: {value}")

    if os.environ.get("HIREEX_DEBUG_LOGGING", "").lower() == "true":
        dump_filepath = dump_payload_to_file(
            job_details,
            f"{source_name}_job_details_{job_id}",
        )
        logger.debug(f"Full job details saved to {dump_filepath}")

    return job_details


async def parse_job_listing(
    source_name: str,
    raw_data: dict,
    adapter: Any | None = None,
) -> JobListing:
    """Parse raw job data into a :class:`JobListing` model.

    Args:
        source_name: Name of the source adapter (used for logging + registry fallback).
        raw_data: Raw job data dict.
        adapter: Pre-initialized SourceAdapter to delegate to. When ``None``,
            the registry is consulted for the named source — this path only
            fires in non-hot test code; the live flow always threads one.

    Returns:
        Parsed :class:`JobListing` instance.
    """
    run_logger = get_run_logger()
    job_id = raw_data.get("entityUrn", "").split(":")[-1]
    run_logger.info(f"Parsing job listing for {job_id} from {source_name}")

    if adapter is None:
        # Fallback: resolve via registry. Keeps the helper callable in tests
        # / ad-hoc scripts without forcing every caller to thread an adapter.
        sources = all_sources()
        if source_name not in sources:
            raise ValueError(f"Unsupported source: {source_name}")
        adapter = sources[source_name]()

    job_listing = adapter.parse_job_listing(raw_data)

    run_logger.debug(
        f"Parsed job {job_id}: {job_listing.role_title} at {job_listing.company_title}",
    )
    run_logger.debug(
        f"Location: {job_listing.role_location}, Work type: {job_listing.work_type}",
    )

    model_json = job_listing.model_dump_json()
    run_logger.debug(
        f"Job listing model: {model_json[:500]}..."
        if len(model_json) > 500
        else model_json,
    )

    return job_listing


async def load_existing_external_ids(source: str) -> set:
    """
    Load existing external IDs from both job_listings and filtered_jobs tables.

    Args:
        source: Source name to filter by

    Returns:
        Set of existing external IDs from both tables
    """
    logger = get_run_logger()
    existing_ids = set()
    max_retries = 2
    retry_delay = 3

    for attempt in range(1, max_retries + 1):
        try:
            logger.info(
                f"Loading existing external IDs from both tables (attempt {attempt}/{max_retries})"
            )
            async with asyncio.timeout(60):
                async with get_session() as session:
                    await session.execute(text("SET LOCAL statement_timeout = '60s'"))

                    # Load from job_listings table
                    stmt1 = select(JobListing.external_id).where(
                        JobListing.source == source
                    )
                    result1 = await session.execute(stmt1)
                    job_ids = {row[0] for row in result1}

                    # Load from filtered_jobs table
                    stmt2 = select(FilteredJobListing.external_id).where(
                        FilteredJobListing.source == source
                    )
                    result2 = await session.execute(stmt2)
                    filtered_ids = {row[0] for row in result2}

                    # Union both sets
                    existing_ids = job_ids | filtered_ids

            logger.info(
                f"Loaded {len(job_ids)} IDs from job_listings, "
                f"{len(filtered_ids)} IDs from filtered_jobs, "
                f"{len(existing_ids)} total unique IDs for source '{source}'",
            )
            return existing_ids

        except TimeoutError:
            logger.warning(
                f"Timeout loading external IDs (attempt {attempt}/{max_retries})"
            )
            if attempt < max_retries:
                logger.info(f"Waiting {retry_delay} seconds before retry...")
                await asyncio.sleep(retry_delay)
                retry_delay *= 2
            else:
                logger.exception(
                    "Max retries reached, continuing with empty external ID set"
                )
                return set()
        except Exception as e:
            logger.error(f"Error loading existing external_ids: {e}", exc_info=True)
            if attempt < max_retries:
                logger.info(f"Waiting {retry_delay} seconds before retry...")
                await asyncio.sleep(retry_delay)
                retry_delay *= 2
            else:
                logger.exception(
                    "Max retries reached, continuing with empty external ID set"
                )
                return set()

    return existing_ids


async def bulk_save_filtered_jobs(
    filtered_jobs: list[FilteredJobListing], existing_ids_cache: set | None = None
) -> int:
    """
    Bulk save filtered job listings with optimized duplicate handling.

    Args:
        filtered_jobs: List of FilteredJobListing objects to save
        existing_ids_cache: Optional set of existing external IDs to avoid duplicates

    Returns:
        Number of jobs successfully saved
    """
    if not filtered_jobs:
        return 0

    run_logger = get_run_logger()
    run_logger.info(f"Starting bulk save for {len(filtered_jobs)} filtered jobs")

    # Use provided cache or load existing IDs from both tables
    if existing_ids_cache is None:
        source = filtered_jobs[0].source if filtered_jobs else "unknown"
        existing_ids_in_db = await load_existing_external_ids(source)
    else:
        existing_ids_in_db = existing_ids_cache.copy()

    # Filter out duplicates in memory
    new_jobs = [j for j in filtered_jobs if j.external_id not in existing_ids_in_db]
    duplicate_count = len(filtered_jobs) - len(new_jobs)

    # DIAGNOSTIC: Detailed duplicate analysis for filtered jobs
    run_logger.info("🔍 DUPLICATE ANALYSIS (Filtered Jobs):")
    run_logger.info(f"   • Total filtered jobs: {len(filtered_jobs)}")
    run_logger.info(f"   • DB duplicates found: {duplicate_count}")
    run_logger.info(f"   • New filtered jobs to save: {len(new_jobs)}")

    if duplicate_count > 0:
        run_logger.info(
            f"Filtered out {duplicate_count} duplicate filtered jobs in memory"
        )

    if duplicate_count == len(filtered_jobs):
        run_logger.warning(f"⚠️  ALL {len(filtered_jobs)} filtered jobs are duplicates!")

    if not new_jobs:
        run_logger.info("No new filtered jobs to save after in-memory filtering.")
        return 0

    # Batch insert
    BATCH_SIZE = 100
    total_saved = 0

    for i in range(0, len(new_jobs), BATCH_SIZE):
        batch = new_jobs[i : i + BATCH_SIZE]

        try:
            async with asyncio.timeout(60):
                async with get_session() as session:
                    await session.execute(text("SET LOCAL statement_timeout = '60s'"))
                    session.add_all(batch)
                    await session.commit()
                    batch_saved = len(batch)
                    total_saved += batch_saved
                    run_logger.info(
                        f"Filtered batch {i // BATCH_SIZE + 1}: Saved {batch_saved} jobs."
                    )

                    # Update cache
                    for job in batch:
                        existing_ids_in_db.add(job.external_id)
        except Exception as e:
            run_logger.exception(f"Error saving filtered jobs batch: {e}")
            # Try individual saves for this batch
            for job in batch:
                try:
                    async with get_session() as session:
                        session.add(job)
                        await session.commit()
                        total_saved += 1
                        existing_ids_in_db.add(job.external_id)
                except Exception as individual_error:
                    run_logger.warning(
                        f"Failed to save individual filtered job {job.external_id}: {individual_error}"
                    )

    run_logger.info(f"Bulk save completed: {total_saved} filtered jobs saved.")
    return total_saved


async def _stamp_provenance(
    session,
    *,
    source: str,
    external_ids: list[str],
    dedup_hashes: dict[str, str],
    search_query: str | None,
    search_location: str | None,
    touch_first_seen: bool,
) -> None:
    """Stamp T-310 provenance columns on rows identified by (source, external_id).

    ``touch_first_seen=True`` initializes ``first_seen`` to NOW() when null
    (used on freshly-inserted rows). ``last_seen`` is always set to NOW().
    ``dedup_hash``/``search_query``/``search_location`` are written from
    per-row inputs; ``COALESCE`` on ``search_query``/``search_location``
    preserves any pre-existing value on re-ingest so that rows keep the
    *first* search that surfaced them unless the caller supplies new values.

    No-op if the T-310 columns are absent (pre-merge); a single warning is
    logged per batch and work continues.
    """
    if not external_ids:
        return

    run_logger = get_run_logger()
    # dedup_hashes keyed by external_id; build parallel arrays for the UPDATE.
    eids = list(external_ids)
    hashes = [dedup_hashes.get(eid, "") for eid in eids]
    first_seen_expr = (
        "first_seen = COALESCE(first_seen, NOW())"
        if touch_first_seen
        else "first_seen = first_seen"  # no-op on dup path when column exists
    )
    sql = text(
        f"""
        UPDATE job_listings AS j
           SET last_seen = NOW(),
               {first_seen_expr},
               dedup_hash = COALESCE(NULLIF(v.dedup_hash, ''), j.dedup_hash),
               search_query = COALESCE(j.search_query, :search_query),
               search_location = COALESCE(j.search_location, :search_location)
          FROM (SELECT UNNEST(CAST(:eids AS text[])) AS external_id,
                       UNNEST(CAST(:hashes AS text[])) AS dedup_hash) AS v
         WHERE j.source = :source AND j.external_id = v.external_id
        """,
    )
    try:
        await session.execute(
            sql,
            {
                "source": source,
                "eids": eids,
                "hashes": hashes,
                "search_query": search_query,
                "search_location": search_location,
            },
        )
    except Exception as exc:
        run_logger.warning(
            "Provenance stamp skipped (T-310 schema not present?): %s",
            exc,
        )


async def bulk_save_job_listings(
    job_listings: list[JobListing],
    existing_ids_cache: set | None = None,
    *,
    search_query: str | None = None,
    search_location: str | None = None,
) -> int:
    """
    Optimized bulk save with in-memory duplicate filtering and batch processing.
    Uses provided cache or loads existing external_ids for the source once.

    Args:
        job_listings: A list of JobListing model instances to save.
        existing_ids_cache: Optional pre-loaded set of existing external_ids to avoid DB query.

    Returns:
        The number of newly saved job listings.
    """
    if not job_listings:
        return 0

    run_logger = get_run_logger()
    run_logger.info(f"Attempting to bulk save {len(job_listings)} job listings.")

    source = job_listings[0].source

    # 0. Pre-compute canonical dedup hashes for *every* incoming row so we can
    #    stamp provenance both on fresh inserts AND on duplicates (`last_seen`
    #    bump). See ADR-011 / T-310 for the normalization rule.
    dedup_hashes: dict[str, str] = {
        j.external_id: generate_job_id(j.role_title, j.company_title, j.role_location)
        for j in job_listings
    }

    # 1. Use provided cache or load existing external_ids
    if existing_ids_cache is not None:
        existing_ids_in_db = existing_ids_cache.copy()
        run_logger.info(
            f"Using provided cache with {len(existing_ids_in_db)} existing external_ids for source '{source}'"
        )
    else:
        # Fallback: Load existing external_ids with retry logic
        existing_ids_in_db = set()
        max_retries = 3
        retry_delay = 5

        for attempt in range(1, max_retries + 1):
            try:
                run_logger.info(
                    f"Attempt {attempt}/{max_retries} to load existing external IDs"
                )
                async with asyncio.timeout(45):  # Optimized timeout to 45 seconds
                    async with get_session() as session:
                        await session.execute(
                            text("SET LOCAL statement_timeout = '45s'")
                        )
                        stmt = select(JobListing.external_id).where(
                            JobListing.source == source
                        )
                        result = await session.execute(stmt)
                        existing_ids_in_db = {row[0] for row in result}

                run_logger.info(
                    f"Loaded {len(existing_ids_in_db)} existing external_ids for source '{source}' into memory"
                )
                break
            except TimeoutError:
                run_logger.warning(
                    f"Timeout loading external IDs (attempt {attempt}/{max_retries})"
                )
                if attempt < max_retries:
                    run_logger.info(f"Waiting {retry_delay} seconds before retry...")
                    await asyncio.sleep(retry_delay)
                    retry_delay *= 2
                else:
                    run_logger.exception(
                        "Max retries reached, cannot proceed without external IDs"
                    )
                    return 0
            except Exception as e:
                run_logger.exception(f"Error loading existing external_ids: {e}")
                if attempt < max_retries:
                    run_logger.info(f"Waiting {retry_delay} seconds before retry...")
                    await asyncio.sleep(retry_delay)
                    retry_delay *= 2
                else:
                    run_logger.exception(
                        "Max retries reached, cannot proceed without external IDs"
                    )
                    return 0

    # 2. IN-MEMORY FILTERING: Filter out duplicates without DB calls
    new_jobs = [j for j in job_listings if j.external_id not in existing_ids_in_db]
    duplicate_count = len(job_listings) - len(new_jobs)

    # DIAGNOSTIC: Detailed duplicate analysis
    run_logger.info("🔍 DUPLICATE ANALYSIS (Job Listings):")
    run_logger.info(f"   • Total processed jobs: {len(job_listings)}")
    run_logger.info(f"   • DB duplicates found: {duplicate_count}")
    run_logger.info(f"   • New jobs to save: {len(new_jobs)}")
    run_logger.info(f"   • DB cache size: {len(existing_ids_in_db)}")

    # Sample diagnostic for first few jobs
    for i, job in enumerate(job_listings[:3]):
        is_duplicate = job.external_id in existing_ids_in_db
        job_title = (
            getattr(job, "title", "Unknown")[:30]
            if hasattr(job, "title")
            else "Unknown"
        )
        run_logger.info(
            f"🔍 DIAGNOSTIC Job {i + 1}: ID={job.external_id}, Title='{job_title}...', Duplicate={is_duplicate}"
        )

    if duplicate_count > 0:
        run_logger.info(f"Filtered out {duplicate_count} duplicate jobs in memory")

    if duplicate_count == len(job_listings):
        run_logger.warning(
            f"⚠️  ALL {len(job_listings)} jobs are duplicates - no new jobs to save!"
        )
        run_logger.warning(
            "⚠️  This suggests LinkedIn is returning the same jobs repeatedly"
        )

    if not new_jobs:
        run_logger.info("No new jobs to save after in-memory filtering.")
        # Even with zero inserts, re-ingested rows need a last_seen bump so the
        # dashboard can show "still posted" recency.
        duplicate_eids = [
            j.external_id for j in job_listings if j.external_id in existing_ids_in_db
        ]
        if duplicate_eids:
            try:
                async with get_session() as session:
                    await _stamp_provenance(
                        session,
                        source=source,
                        external_ids=duplicate_eids,
                        dedup_hashes=dedup_hashes,
                        search_query=search_query,
                        search_location=search_location,
                        touch_first_seen=False,
                    )
                    await session.commit()
            except Exception as stamp_exc:
                run_logger.warning(f"last_seen bump skipped: {stamp_exc}")
        return 0

    # 3. OPTIMIZED BATCH INSERT: Use larger batches since we pre-filtered duplicates
    BATCH_SIZE = 100  # Larger batches since we know they're all unique
    total_saved = 0

    for i in range(0, len(new_jobs), BATCH_SIZE):
        batch = new_jobs[i : i + BATCH_SIZE]

        max_batch_retries = 2  # Reduced retries for faster failure detection
        batch_retry_delay = 3
        batch_saved = 0

        for batch_attempt in range(1, max_batch_retries + 1):
            try:
                run_logger.info(
                    f"Batch {i // BATCH_SIZE + 1}: Attempt {batch_attempt}/{max_batch_retries}"
                )
                async with asyncio.timeout(60):  # Optimized timeout to 60 seconds
                    async with get_session() as session:
                        # Set optimized timeout for batch operations
                        await session.execute(
                            text("SET LOCAL statement_timeout = '60s'")
                        )
                        session.add_all(batch)
                        await session.flush()
                        # Stamp T-310 provenance (dedup_hash, first_seen,
                        # last_seen, search_query, search_location) in the
                        # same transaction as the insert.
                        await _stamp_provenance(
                            session,
                            source=source,
                            external_ids=[j.external_id for j in batch],
                            dedup_hashes=dedup_hashes,
                            search_query=search_query,
                            search_location=search_location,
                            touch_first_seen=True,
                        )
                        await session.commit()
                        batch_saved = len(batch)
                        total_saved += batch_saved
                        run_logger.info(
                            f"Batch {i // BATCH_SIZE + 1}: Saved {batch_saved} new jobs."
                        )

                        # Update in-memory cache to prevent duplicates in next batch
                        for job in batch:
                            existing_ids_in_db.add(job.external_id)
                            _emit_ingest_saved(
                                job,
                                source=source,
                                search_query=search_query,
                                search_location=search_location,
                            )

                # Успешно сохранили, выходим из цикла повторов
                break

            except TimeoutError:
                run_logger.warning(
                    f"Batch {i // BATCH_SIZE + 1}: Timeout during save (attempt {batch_attempt}/{max_batch_retries})"
                )
                if batch_attempt < max_batch_retries:
                    run_logger.info(
                        f"Waiting {batch_retry_delay} seconds before retry..."
                    )
                    await asyncio.sleep(batch_retry_delay)
                    batch_retry_delay *= 2  # Экспоненциальная задержка
                else:
                    run_logger.exception(
                        f"Batch {i // BATCH_SIZE + 1}: Max retries reached, trying individual saves"
                    )
                    batch_saved = await _save_jobs_individually_optimized(
                        batch, existing_ids_in_db
                    )
                    total_saved += batch_saved
            except IntegrityError as e:
                # Handle race conditions with optimized individual inserts
                run_logger.warning(
                    f"Batch {i // BATCH_SIZE + 1}: IntegrityError (race condition): {e}"
                )
                batch_saved = await _save_jobs_individually_optimized(
                    batch, existing_ids_in_db
                )
                total_saved += batch_saved
                break  # Не нужно повторять после перехода к индивидуальному сохранению
            except Exception as e:
                run_logger.exception(
                    f"Batch {i // BATCH_SIZE + 1}: Error during bulk save: {e}"
                )
                if batch_attempt < max_batch_retries:
                    run_logger.info(
                        f"Waiting {batch_retry_delay} seconds before retry..."
                    )
                    await asyncio.sleep(batch_retry_delay)
                    batch_retry_delay *= 2
                else:
                    run_logger.exception(
                        f"Batch {i // BATCH_SIZE + 1}: Max retries reached, skipping batch"
                    )
                    continue

    run_logger.info(f"Optimized bulk save completed: {total_saved} total jobs saved.")
    return total_saved


async def _save_jobs_individually_optimized(
    jobs: list[JobListing], existing_cache: set
) -> int:
    """
    Optimized individual job save using in-memory cache for duplicate checking.

    Args:
        jobs: List of job listings to save
        existing_cache: In-memory set of existing external_ids

    Returns:
        Number of jobs successfully saved
    """
    saved_count = 0
    run_logger = get_run_logger()

    for job in jobs:
        # Check in-memory cache first - no DB call needed
        if job.external_id in existing_cache:
            continue  # Already exists, skip

        max_job_retries = 2  # Reduced retries for faster processing
        job_retry_delay = 1

        for job_attempt in range(1, max_job_retries + 1):
            try:
                async with asyncio.timeout(
                    30
                ):  # Optimized timeout to 30 seconds for individual saves
                    async with get_session() as session:
                        # Set optimized timeout for individual operations
                        await session.execute(
                            text("SET LOCAL statement_timeout = '30s'")
                        )
                        session.add(job)
                        await session.commit()
                        saved_count += 1
                        # Update cache to prevent future duplicates
                        existing_cache.add(job.external_id)
                        _emit_ingest_saved(
                            job,
                            source=getattr(job, "source", "?") or "?",
                        )
                # Успешно сохранили, выходим из цикла повторов
                break
            except TimeoutError:
                run_logger.warning(
                    f"Timeout saving job {job.external_id} (attempt {job_attempt}/{max_job_retries})"
                )
                if job_attempt < max_job_retries:
                    run_logger.debug(
                        f"Waiting {job_retry_delay} seconds before retry..."
                    )
                    await asyncio.sleep(job_retry_delay)
                    job_retry_delay *= 2  # Экспоненциальная задержка
                else:
                    run_logger.exception(
                        f"Max retries reached for job {job.external_id}, skipping"
                    )
                    continue
            except IntegrityError:
                # Race condition - job was added by another process
                run_logger.debug(
                    f"Job {job.external_id} was added by another process (race condition)"
                )
                existing_cache.add(job.external_id)  # Update cache
                break  # Выходим из цикла повторов, так как запись уже существует
            except Exception as e:
                run_logger.warning(
                    f"Failed to save individual job {job.external_id}: {e}"
                )
                if job_attempt < max_job_retries:
                    run_logger.debug(
                        f"Waiting {job_retry_delay} seconds before retry..."
                    )
                    await asyncio.sleep(job_retry_delay)
                    job_retry_delay *= 2
                else:
                    run_logger.exception(
                        f"Max retries reached for job {job.external_id}, skipping"
                    )
                    continue

    run_logger.info(f"Optimized individual save completed: {saved_count} jobs saved.")
    return saved_count


async def _save_jobs_individually(jobs: list[JobListing], source: str) -> int:
    """
    Legacy save jobs individually - kept for compatibility.
    Consider using _save_jobs_individually_optimized with cache instead.
    """
    run_logger = get_run_logger()
    run_logger.warning(
        "Using legacy _save_jobs_individually - consider optimized version"
    )

    # Create a simple cache for this batch
    existing_cache = set()
    return await _save_jobs_individually_optimized(jobs, existing_cache)


def _emit_ingest_saved(
    job: "JobListing",
    *,
    source: str,
    search_query: str | None = None,
    search_location: str | None = None,
) -> None:
    """Emit one compact ``+ ...`` line + one ``INGEST_JSON:`` payload per save.

    Mirrors ``flows/score._emit_score`` so the /ingest proc log viewer has the
    same shape as /score: a dark-background-friendly one-liner plus a
    machine-parseable JSON sibling line.
    """
    try:
        title = (getattr(job, "role_title", None) or "N/A").strip()
        company = (getattr(job, "company_title", None) or "N/A").strip()
        location = (getattr(job, "role_location", None) or "").strip()
        external_id = getattr(job, "external_id", None)
        url = getattr(job, "role_url", None)
        posted_at = getattr(job, "posted_at", None)
        (title[:34]).ljust(34)
        (company[:22]).ljust(22)
        (location[:18]).ljust(18) if location else " " * 18
        if posted_at is not None:
            with contextlib.suppress(Exception):
                (datetime.now(UTC) - posted_at).days
        payload: dict[str, Any] = {
            "external_id": external_id,
            "title": title,
            "company": company,
            "location": location or None,
            "query": search_query,
            "source": source,
            "posted_ts": posted_at.isoformat() if posted_at is not None else None,
            "url": url,
            "decision": "saved",
        }
        try:
            json.dumps(payload, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            json.dumps({"external_id": external_id, "error": "json_encode_failed"})
        sys.stdout.flush()
    except Exception:
        pass


def _emit_ingest_drop(
    *,
    title: str,
    company: str,
    location: str,
    reason: str,
) -> None:
    """Emit one ``- ...`` line for a pre-LLM dropped raw job (no INGEST_JSON)."""
    try:
        (title[:34]).ljust(34)
        (company[:22]).ljust(22)
        (location[:18]).ljust(18) if location else " " * 18
        sys.stdout.flush()
    except Exception:
        pass


@retry(stop=stop_after_attempt(3), wait=wait_fixed(10), reraise=True)
async def process_job_batch(
    raw_jobs: list[dict],
    source_name: str,
    credentials: dict | None,
    fetch_details: bool,
    concurrency: int = 16,  # Increased default concurrency
    adapter: Any | None = None,  # Pre-initialized adapter for reuse
    existing_ids_cache: set | None = None,  # Pre-loaded cache to avoid DB queries
    prefilter_enabled: bool = False,  # Enable LLM prefiltering
    prefilter_threshold: float = 0.45,  # Prefilter threshold
    *,
    search_query: str | None = None,
    search_location: str | None = None,
    # MT-116/MT-111: owner of the run; routes per-tenant settings into
    # the prefilter and semantic-dedup threshold lookup.
    user_id: str | None = None,
) -> tuple[int, int, int, int]:
    """
    Processes a batch of raw jobs by fetching details, parsing, and saving them.
    Optionally applies LLM prefiltering to route irrelevant jobs to filtered_jobs table.

    Uses a semaphore to limit concurrent detail fetch requests to avoid rate limiting.

    Args:
        raw_jobs: List of raw job dictionaries from the search source.
        source_name: The name of the source (e.g., 'linkedin').
        credentials: Credentials for the source API.
        fetch_details: Flag to control whether to fetch detailed job info.
        concurrency: The maximum number of concurrent detail fetch operations.
        adapter: Pre-initialized adapter for reuse.
        existing_ids_cache: Pre-loaded cache to avoid DB queries.
        prefilter_enabled: Whether to apply LLM prefiltering.
        prefilter_threshold: Threshold for prefilter relevance score.

    Returns:
        A tuple (jobs_saved, jobs_filtered, jobs_failed, jobs_dropped_prefilter_error).
        The fourth element counts jobs dropped because the prefilter LLM call raised
        an exception — these default to REJECT (not relevant) to prevent silent
        token leaks into the paid scorer queue.
    """
    run_logger = get_run_logger()
    run_logger.info(
        f"Processing batch of {len(raw_jobs)} jobs with concurrency {concurrency}."
    )

    if prefilter_enabled:
        run_logger.info(f"Prefiltering enabled with threshold {prefilter_threshold}")

    semaphore = Semaphore(concurrency)

    jobs_to_save: list[JobListing] = []
    filtered_jobs_to_save: list[FilteredJobListing] = []
    failed_jobs_count = 0
    # Count prefilter-call failures separately from general processing
    # failures so operators can distinguish OpenRouter flakiness from
    # real parse/ingest faults. Rows with a prefilter error are now
    # dropped (not saved as "relevant") to prevent silent token leaks
    # into the paid scorer queue.
    prefilter_error_count = 0
    # Per-batch failure classification (bug A#10): tally exceptions by
    # class name so operators can distinguish unusable sources from
    # noisy ones. Local dict — no module-level state.
    failed_by_type: dict[str, int] = {}

    # Initialize prefilter if enabled
    prefilter = None
    if prefilter_enabled:
        try:
            # MT-111: scope to the run owner so the tenant's BYOK key,
            # model_prefilter, and base_url reach the backend instead of
            # the admin defaults.
            prefilter = LLMPrefilter(user_id=user_id)
            run_logger.info("LLM prefilter initialized successfully")
        except Exception as e:
            run_logger.exception(f"Failed to initialize LLM prefilter: {e}")
            prefilter_enabled = False

    async def process_single_job(raw_job: dict, idx: int):
        """Helper to process one job, protected by the semaphore."""
        nonlocal failed_jobs_count, failed_by_type, prefilter_error_count
        job_id = raw_job.get("entityUrn", "").split(":")[-1]
        run_logger.info(f"Processing job {idx + 1}/{len(raw_jobs)}: {job_id}")

        try:
            async with semaphore:
                if fetch_details and adapter is not None:
                    detailed_job = await fetch_job_details(
                        source_name, job_id, adapter, credentials
                    )
                    raw_job.update(detailed_job)

                start_time = time.time()
                job_listing = await parse_job_listing(
                    source_name, raw_job, adapter=adapter
                )
                parse_duration = time.time() - start_time
                run_logger.debug(f"Parsed job {job_id} in {parse_duration:.2f} seconds")

                # T-413 semantic dedup: the row already passed the exact
                # dedup-hash check in `ingest_jobs`. Now try a cosine NN
                # lookup against recent embeddings; if a near-duplicate
                # exists, copy its scored axes and skip prefilter + scorer.
                # `semantic_lookup` returns None instantly when the feature
                # flag is off, so this is safe unconditionally.
                # Only touch the hit/miss counters when the feature is
                # actually running. Otherwise a disabled pipeline would
                # increment ``misses`` on every ingest, dragging the UI
                # hit-rate card toward 0% forever (bug hunt B #1).
                if _semantic_enabled():
                    raw_row = job_listing.dict()
                    # MT-116: forward owner so per-tenant threshold override fires.
                    match = await semantic_lookup(raw_row, user_id=user_id)
                    if match is not None:
                        for k, v in match.scored_axes.items():
                            setattr(job_listing, k, v)
                        job_listing.duplicate_of = match.source_job_id
                        job_listing.semantic_sim = match.cosine
                        job_listing.score_reused_from = match.source_job_id
                        record_hit()
                        run_logger.info(
                            "semantic dup hit: job %s -> source %s (cos=%.3f, model=%s)",
                            job_id,
                            match.source_job_id,
                            match.cosine,
                            match.model,
                        )
                        # Short-circuit: row is "relevant, pre-scored" — lands
                        # in the saved pool with axes populated, no prefilter
                        # and no LLM scoring call needed.
                        return ("relevant", job_listing)
                    record_miss()

                # Apply prefiltering if enabled
                if prefilter_enabled and prefilter:
                    try:
                        prefilter_response = await prefilter.assess(
                            title=job_listing.role_title,
                            description=job_listing.role_description,
                            timeout=90,
                        )

                        # Store prefilter results
                        reasoning = f"[prefilter] {prefilter_response.reasoning}"
                        if job_listing.ai_model_reasoning:
                            job_listing.ai_model_reasoning = (
                                f"{reasoning}; {job_listing.ai_model_reasoning}"
                            )
                        else:
                            job_listing.ai_model_reasoning = reasoning

                        # FIX B1: persist score to the dedicated DB column so the
                        # standalone sweep (flows/prefilter.py) treats this row as
                        # already-prefiltered (WHERE prefilter_match_score IS NULL).
                        # Setting it on `job_listing` BEFORE the FilteredJobListing
                        # spread below ensures both the "relevant" and "filtered"
                        # branches persist the value.
                        job_listing.prefilter_match_score = (
                            prefilter_response.match_score
                        )

                        # Store raw prefilter data
                        if not job_listing.raw_payload:
                            job_listing.raw_payload = {}
                        job_listing.raw_payload["prefilter"] = {
                            "match_score": prefilter_response.match_score,
                            "confidence": prefilter_response.confidence,
                            "reasoning": prefilter_response.reasoning,
                            "elapsed_s": prefilter_response.elapsed_s,
                            "threshold": prefilter_threshold,
                        }

                        # Route based on threshold
                        if prefilter_response.match_score < prefilter_threshold:
                            # Convert to FilteredJobListing — prefilter_match_score
                            # rides along via the dict spread.
                            filtered_job = FilteredJobListing(
                                **{
                                    k: v
                                    for k, v in job_listing.dict().items()
                                    if k != "id"
                                },
                            )
                            return ("filtered", filtered_job)
                        return ("relevant", job_listing)

                    except Exception as prefilter_error:
                        # FIX B2: default to REJECT on prefilter error, not
                        # "relevant". A flaky OpenRouter response must not let a
                        # job bypass the prefilter and land in the paid scorer
                        # queue (silent token leak). Log loudly so operators see
                        # it; count in the cycle summary.
                        prefilter_error_count += 1
                        run_logger.error(
                            "prefilter call failed for job=%s title=%r: %s",
                            job_id,
                            job_listing.role_title,
                            prefilter_error,
                            exc_info=True,
                        )
                        return ("prefilter_error", None)
                else:
                    return ("relevant", job_listing)

        except Exception as e:
            failed_jobs_count += 1
            # Empty / ultra-short JDs are LinkedIn telling us the detail
            # page is blank for that id (country-locked, removed, private).
            # Nothing we can do downstream; demote to DEBUG so real
            # pipeline faults stay readable in the warning stream.
            msg = str(e)
            if "Job description must be at least 10 characters" in msg:
                run_logger.debug(f"Skipped job {job_id}: empty JD from source")
            else:
                exc_type = type(e).__name__
                failed_by_type[exc_type] = failed_by_type.get(exc_type, 0) + 1
                run_logger.warning(f"Failed to process job {job_id}: {exc_type}: {e}")
            return ("failed", None)

    # Process all jobs concurrently
    processing_tasks = [
        process_single_job(raw_job, idx) for idx, raw_job in enumerate(raw_jobs)
    ]
    results = await asyncio.gather(*processing_tasks)

    # Separate results by type
    for result_type, job_data in results:
        if result_type == "relevant" and job_data:
            jobs_to_save.append(job_data)
        elif result_type == "filtered" and job_data:
            filtered_jobs_to_save.append(job_data)
        # "failed" and "prefilter_error" rows are already counted in their
        # respective counters; neither gets persisted.

    run_logger.info(
        f"Processing complete: {len(jobs_to_save)} relevant jobs, "
        f"{len(filtered_jobs_to_save)} filtered jobs, "
        f"{failed_jobs_count} failed jobs, "
        f"{prefilter_error_count} dropped on prefilter error",
    )
    if failed_by_type:
        run_logger.info(f"ingest failed_by_type={dict(failed_by_type)}")

    # Save relevant jobs
    saved_count = 0
    if jobs_to_save:
        saved_count = await bulk_save_job_listings(
            jobs_to_save,
            existing_ids_cache,
            search_query=search_query,
            search_location=search_location,
        )

        # T-413 persist embedding after a fresh score. `bulk_save_job_listings`
        # uses `session.add_all` + `flush()`, so each JobListing that actually
        # hit the DB now has `.id` populated. Skip rows that were semantic
        # dups (their embedding lives on the source row already) and rows that
        # bulk_save filtered out as external_id duplicates (`.id is None`).
        # `persist_embedding` is a no-op when the feature flag is off and is
        # idempotent on job_id, so this is safe to run unconditionally.
        for j in jobs_to_save:
            if getattr(j, "id", None) is None:
                continue
            if getattr(j, "duplicate_of", None) is not None:
                continue
            try:
                await persist_embedding(j.id, j.dict())
            except Exception as emb_exc:
                run_logger.warning(
                    "persist_embedding failed for job %s: %s",
                    j.id,
                    emb_exc,
                )

    # Save filtered jobs
    filtered_count = 0
    if filtered_jobs_to_save:
        filtered_count = await bulk_save_filtered_jobs(
            filtered_jobs_to_save, existing_ids_cache
        )

    return saved_count, filtered_count, failed_jobs_count, prefilter_error_count


async def ingest_jobs(
    query: str,
    location: str | None = None,
    source: str = "linkedin",
    limit: int = 25,  # Increased default limit for larger batches
    fetch_details: bool = True,
    prefilter_enabled: bool | None = None,  # Override config setting
    prefilter_threshold: float | None = None,  # Override config threshold
    *,
    time_filter: str | None = None,  # Supported filters: day, week, month, all, early
    # T-320 native LinkedIn filter params. ``None`` means: inherit from
    # ``config/search_queries.toml::[search.linkedin.defaults]``. Bool
    # values follow the same precedence.
    listed_at_hours: int | None = None,
    experience_levels: list[int] | None = None,
    workplace_types: list[int] | None = None,
    easy_apply: bool | None = None,
    under_10_applicants: bool | None = None,
    search_query: str | None = None,  # T-311 provenance: overrides `query`
    search_location: str | None = None,  # T-311 provenance: overrides `location`
    # Threaded by MT-03 caller-sweep (per-user TOML loading) and MT-04
    # (audit + agent fan-out skeleton). Kept as ``user_id`` to match the
    # 25 callers updated in MT-03; MT-04's ``triggered_by_user_id`` is
    # semantically the same — it's the user whose context owns the run.
    user_id: str | None = None,
) -> dict[str, int]:
    """
    Ingest jobs from a specified source with optional LLM prefiltering.

    This flow fetches a list of jobs, then processes them in a single batch
    task to reduce Prefect overhead and manage concurrency gracefully.
    Jobs can be prefiltered using LLM to route irrelevant ones to filtered_jobs table.

    Args:
        query: Search query.
        location: Location filter.
        source: Source name (e.g., 'linkedin').
        limit: Maximum number of results to fetch.
        fetch_details: Whether to fetch detailed job information.
        prefilter_enabled: Override config setting for prefiltering.
        prefilter_threshold: Override config threshold for prefiltering.
        time_filter: Optional time filter for the job search.
        user_id: MT-03: per-user settings + queries owner. ``None``
            falls back to ``Settings.auth.default_user`` (admin). MT-04
            promotes this to a positional arg and rewires the flow.

    Returns:
        A dictionary summarizing the results of the ingestion.
    """
    start_time = time.time()
    logger.info(
        f"Starting job ingestion flow for query: '{query}', location: '{location}', source: {source}, limit: {limit}"
    )

    user = user_id or _default_user_id()
    settings = get_settings_for_user(user)

    # T-320: pull LinkedIn native filter defaults from search_queries.toml.
    # Overrides from kwargs (non-``None``) win; otherwise fall back to the
    # TOML ``[search.linkedin.defaults]`` block.
    # feat/tune-remote: when `[search.linkedin.locations].remote_mode`
    # is `"remote_only"`, narrow ``workplace_types`` to ``[2]`` (remote
    # only, no hybrid). ``"remote_first"`` keeps the defaults list as-is.
    if source in {"linkedin"}:
        try:
            from core.config import (  # local import, avoids cycle
                get_search_queries_for_user,
            )

            _sq = get_search_queries_for_user(user)
            _defaults = _sq.search.linkedin.defaults
            _locations = _sq.search.linkedin.locations
            if listed_at_hours is None:
                listed_at_hours = _defaults.listed_at_hours
            if experience_levels is None:
                experience_levels = list(_defaults.experience_levels)
            if workplace_types is None:
                workplace_types = list(_defaults.workplace_types)
                if _locations.remote_mode == "remote_only":
                    # Narrow to LinkedIn f_WT=2 (remote only). Explicit
                    # caller overrides still win — this only fires when
                    # the caller left ``workplace_types=None``.
                    workplace_types = [2]
                    logger.info(
                        "remote_mode=remote_only -> workplace_types narrowed to [2]",
                    )
                # Per-location override: keep hybrid in play for regions
                # listed in `hybrid_allowed_locations`. Useful when a
                # desk-adjacent top-tier role clears a comp floor that
                # the scoring prompt enforces downstream.
                allow_hybrid = getattr(_locations, "hybrid_allowed_locations", [])
                if location and location in allow_hybrid and 3 not in workplace_types:
                    workplace_types = sorted({*workplace_types, 3})
                    logger.info(
                        "hybrid_allowed_locations includes '%s' -> workplace_types=%s",
                        location,
                        workplace_types,
                    )
            if easy_apply is None:
                easy_apply = bool(_defaults.easy_apply)
            if under_10_applicants is None:
                under_10_applicants = bool(_defaults.under_10_applicants)
            logger.info(
                "T-320 LinkedIn filters: listed_at_hours=%s, experience_levels=%s, "
                "workplace_types=%s, easy_apply=%s, under_10_applicants=%s, "
                "location='%s', remote_mode=%s",
                listed_at_hours,
                experience_levels,
                workplace_types,
                easy_apply,
                under_10_applicants,
                location,
                _locations.remote_mode,
            )
        except Exception as exc:  # pragma: no cover - defensive fallback
            logger.warning(
                "Failed to load LinkedIn search defaults, proceeding without: %s", exc
            )

    # Normalize None booleans to False once defaults have been applied.
    easy_apply = bool(easy_apply) if easy_apply is not None else False
    under_10_applicants = (
        bool(under_10_applicants) if under_10_applicants is not None else False
    )

    # Initialize statistics
    stats = {
        "saved": 0,
        "filtered": 0,
        "failed": 0,
        "skipped": 0,
        "total_fetched": 0,
        "redis_hits": 0,
        "db_hits": 0,
    }

    # Resumable-ingest checkpoint (T-322). Skip this combination if it was
    # already scraped in the current cycle; mark it done on successful
    # completion so a subsequent crash-and-restart resumes past it.
    checkpoint_filters: dict[str, Any] = {
        "source": source,
        "limit": limit,
        "time_filter": time_filter,
        "fetch_details": fetch_details,
    }
    # MT-256: per-user checkpoint so tenant A's "done" mark cannot
    # silently skip tenant B's identical-query ingest. Falls back to
    # the legacy global path when ``user`` is not threaded.
    ckpt = IngestCheckpoint(user_id=user).load()
    if ckpt.is_done(query, location or "", checkpoint_filters):
        logger.info(
            "checkpoint skip: '%s' @ '%s' already scraped this cycle",
            query,
            location,
        )
        stats["checkpoint_skipped"] = 1
        return stats

    # Determine prefilter settings. Previous ``x and y or z`` form
    # short-circuited at ``False``/``0.0`` — a legitimate
    # ``prefilter.enabled=False`` or ``threshold=0.0`` config got silently
    # overwritten (bug A #7).
    _pf_cfg = getattr(settings, "prefilter", None)
    if prefilter_enabled is None:
        prefilter_enabled = (
            bool(getattr(_pf_cfg, "enabled", False)) if _pf_cfg else False
        )
    if prefilter_threshold is None:
        prefilter_threshold = (
            float(_pf_cfg.threshold)
            if _pf_cfg is not None and getattr(_pf_cfg, "threshold", None) is not None
            else 0.45
        )

    if prefilter_enabled:
        logger.info(f"Prefiltering enabled with threshold {prefilter_threshold}")

    # Resolve the provider adapter through the registry. Credentials,
    # session handshakes and mock toggles are all the adapter's concern —
    # this flow stays source-agnostic.
    if source not in all_sources():
        raise ValueError(f"unknown source: {source}")
    # MT-112: scope toggle lookup to the run owner; without ``user_id`` every
    # tenant inherits the admin's default ``source_enabled`` mapping.
    if source not in get_enabled_names(user_id=user):
        logger.info(f"source '{source}' is disabled in settings — skipping")
        return {"saved": 0, "filtered": 0, "failed": 0}
    # MT-115: hand the resolved ``user`` to adapters that opt into per-user
    # credentials (e.g. LinkedIn). Adapters predating MT-115 keep zero-arg
    # construction so we don't break ATS / RSS / JobSpy paths.
    _adapter_cls = all_sources()[source]
    try:
        _adapter_accepts_user = (
            "user_id"
            in inspect.signature(
                _adapter_cls.__init__,
            ).parameters
        )
    except (TypeError, ValueError):
        _adapter_accepts_user = False
    adapter = _adapter_cls(user_id=user) if _adapter_accepts_user else _adapter_cls()
    # MT-540: degrade-gracefully on missing creds / transient init errors.
    # A misconfigured tenant used to crash the entire wave at the first
    # adapter.initialize() — every other registered source got skipped.
    # We now log a structured ``ingest.source_skipped`` line and return
    # an empty stat dict so the orchestrator can roll on to the next
    # source. The exception set is narrow on purpose: programmer errors
    # (TypeError, AttributeError) keep crashing.
    try:
        await adapter.initialize()
    except (TimeoutError, RuntimeError, OSError) as init_exc:
        msg = str(init_exc).lower()
        reason = "no_creds" if "creds" in msg or "credential" in msg else "init_failed"
        logger.warning(
            "ingest.source_skipped reason=%s source=%s detail=%s",
            reason,
            source,
            init_exc,
            extra={
                "ingest.source_skipped": True,
                "ingest.source": source,
                "ingest.skip_reason": reason,
            },
        )
        return {
            "saved": 0,
            "filtered": 0,
            "failed": 0,
            "source_init_failed": 1,
        }
    logger.info(f"{source} adapter initialized and ready for reuse")

    # Credentials are owned by the adapter now; keep an empty dict for the
    # legacy ``credentials=`` kwarg on helpers (no live consumer reads it).
    credentials: dict[str, str] = {}

    # Get settings from config, with sane defaults
    fetch_batch_size = getattr(settings.ingestion, "fetch_batch_size", 25)
    process_concurrency = getattr(settings.ingestion, "process_concurrency", 16)

    # Resolve the text-location to a numeric Voyager geoUrn. Only LinkedIn
    # consumes this today; other providers ignore the kwarg harmlessly.
    geo_id = _geo_id_for(location) if adapter.source_name == "linkedin" else None
    if adapter.source_name == "linkedin" and location and geo_id is None:
        logger.warning(
            "No geoUrn mapping for location=%r; falling back to text hint "
            "(LinkedIn may bias by session IP). Add it to LOCATION_TO_GEO_ID "
            "in flows/ingest.py if this query should be geo-hard.",
            location,
        )

    # 1. Fetch raw job listings from the source with adapter reuse
    raw_jobs = await fetch_jobs_from_source(
        source_name=source,
        query=query,
        location=location,
        limit=limit,
        adapter=adapter,
        credentials=credentials,
        batch_size=fetch_batch_size,
        time_filter=time_filter,
        listed_at_hours=listed_at_hours,
        experience_levels=experience_levels,
        workplace_types=workplace_types,
        easy_apply=easy_apply,
        under_10_applicants=under_10_applicants,
        geo_id=geo_id,
    )
    stats["total_fetched"] = len(raw_jobs)
    logger.info(f"Fetched {stats['total_fetched']} raw jobs from {source}")

    # A-15: after the upstream fan-out, promote any pending rows from
    # ``agent_job_postings`` into ``job_listings`` so they flow through
    # the same dedup / prefilter / score path below. Guarded by
    # ``[agent].enabled`` — the promote helper itself no-ops when false
    # so we do not touch ``agent_*`` tables in pre-agent installs.
    if getattr(settings, "agent_config", None) is not None and (
        settings.agent_config.enabled
    ):
        try:
            async with get_session() as _agent_session:
                # MT-110: forward the resolved actor (``user`` is set above
                # at line ~1253 from ``user_id``). The bare-name reference
                # used to be a NameError swallowed by the broad ``except``,
                # silently no-oping the agent fan-out for every tenant
                # with ``[agent].enabled=true``.
                await promote_agent_postings_to_ingest(
                    _agent_session,
                    triggered_by_user_id=user,
                )
                await _agent_session.commit()
        except (SQLAlchemyError, AgentDisabledError) as _promote_exc:
            # MT-110: tightened the catch from blanket ``Exception`` so a
            # future name typo crashes loudly instead of becoming a
            # warning that nobody reads.
            logger.warning(
                "agent_ingest promotion failed (continuing): %s",
                _promote_exc,
            )

    if not raw_jobs:
        # MT-117: do NOT mark_done on empty fetches. A rate-limited adapter
        # returning [] used to lock the combo for the full TTL, hiding any
        # rows that show up on the next tick. The empty_fetch log line lets
        # operators grep for repeat offenders without burning user shortlists.
        logger.info(
            "No jobs found; checkpoint NOT marked done so the next tick retries",
            extra={
                "ingest.empty_fetch": True,
                "query": query,
                "location": location or "",
                "source": source,
            },
        )
        return stats

    # 2. IMMEDIATELY filter duplicates before expensive processing
    # Use content-based deduplication with Redis + ID-based with DB
    cached_hashes = set()
    existing_ids_in_db = set()

    logger.info("🔍 Checking for existing jobs...")
    logger.info(f"📊 DIAGNOSTIC: Total raw jobs fetched: {len(raw_jobs)}")

    try:
        from core.cache.redis_helper import cache

        logger.info("📦 Attempting Redis cache connection...")
        await cache.connect()
        # MT-118: scope the content-hash dedup set per tenant. A new tenant
        # joining the cluster used to inherit every earlier tenant's
        # already-seen hashes via the shared ``job_hashes:<source>`` set,
        # which collapsed their first ingest into "every row is a content
        # duplicate" — empty shortlist on day 1.
        cached_hashes = await cache.get_existing_job_hashes(
            source,
            user_id=str(user) if user else None,
        )
        if cached_hashes:
            stats["redis_hits"] = len(cached_hashes)
            logger.info(f"🎯 Redis SUCCESS: loaded {stats['redis_hits']} job hashes")
        else:
            logger.info("💨 Redis cache empty")
    except Exception as e:
        logger.warning(f"❌ Redis cache failed: {e}")

    # Always load DB IDs for new job detection
    logger.info("🗄️ Loading existing job IDs from database...")
    existing_ids_in_db = await load_existing_external_ids(source)
    stats["db_hits"] = len(existing_ids_in_db)
    logger.info(f"📊 DB loaded: {stats['db_hits']} existing job IDs")

    # DIAGNOSTIC: Sample some job IDs to check
    sample_jobs = raw_jobs[:5] if raw_jobs else []
    for i, job in enumerate(sample_jobs):
        job_id = job.get("entityUrn", "").split(":")[-1]
        in_db = job_id in existing_ids_in_db
        is_content_dup = (
            cached_hashes and cache.is_job_duplicate(job, cached_hashes)
            if getattr(cache, "connected", False)
            else False
        )
        logger.info(
            f"🔍 DIAGNOSTIC Job {i + 1}: ID={job_id}, InDB={in_db}, ContentDup={is_content_dup}"
        )

    # Filter duplicates using both content hash and ID checks
    new_raw_jobs = []
    skipped_duplicates = 0
    db_duplicates = 0
    content_duplicates = 0
    batch_ids = set()  # Track IDs in current batch separately

    for job in raw_jobs:
        # LinkedIn rows carry ``entityUrn``; non-LinkedIn adapters emit
        # the already-canonicalised ``external_id``. Fall through to the
        # entityUrn path for legacy LinkedIn raw payloads.
        job_id = job.get("external_id") or job.get("entityUrn", "").split(":")[-1] or ""

        # Skip if job ID already exists in DB
        if job_id and job_id in existing_ids_in_db:
            skipped_duplicates += 1
            db_duplicates += 1
            continue

        # Skip if job content is duplicate (from cache)
        if cached_hashes and cache.is_job_duplicate(job, cached_hashes):
            skipped_duplicates += 1
            content_duplicates += 1
            continue

        # In-batch dedup: guard against the empty-string collapse that
        # used to silently truncate non-LinkedIn batches to 1 row.
        if job_id and job_id in batch_ids:
            skipped_duplicates += 1
            continue

        # This is a new job
        new_raw_jobs.append(job)
        if job_id:
            batch_ids.add(job_id)

    # DIAGNOSTIC: Report detailed duplicate breakdown
    logger.info("🔍 DUPLICATE ANALYSIS:")
    logger.info(f"   • Total fetched: {len(raw_jobs)}")
    logger.info(f"   • DB duplicates: {db_duplicates}")
    logger.info(f"   • Content duplicates: {content_duplicates}")
    logger.info(f"   • New jobs: {len(new_raw_jobs)}")
    logger.info(f"   • Redis cache size: {len(cached_hashes)}")
    logger.info(f"   • DB cache size: {len(existing_ids_in_db)}")

    if len(new_raw_jobs) == 0:
        if db_duplicates == len(raw_jobs):
            logger.warning("⚠️  ALL jobs are DB duplicates - no new jobs found")
        elif content_duplicates > 0:
            logger.warning(
                f"⚠️  ALL jobs filtered by content cache - {content_duplicates} content duplicates"
            )
        else:
            logger.warning("⚠️  No new jobs after filtering - unknown reason")

    stats["skipped"] = skipped_duplicates
    logger.info(
        f"Duplicate filtering: {stats['total_fetched']} fetched → {len(new_raw_jobs)} new jobs (skipped {stats['skipped']} duplicates)"
    )

    if not new_raw_jobs:
        # MT-117: all-duplicate fetch is also "soft fail, retry next tick".
        # The last_seen bump for duplicates already ran inside ``bulk_save_*``;
        # not marking the combo done lets the next cycle pick up genuinely
        # new rows that lost a race with a sibling tick.
        logger.info(
            "No new jobs after duplicate filtering; checkpoint NOT marked done",
            extra={
                "ingest.all_duplicates": True,
                "query": query,
                "location": location or "",
                "source": source,
            },
        )
        return stats

    # 2b. Pre-LLM stoplist + fuzz filter (ADR-013, ticket 321). Dropped jobs
    # are logged only — they are NOT persisted to the DB.
    stoplists = Stoplists.load()
    fuzz_threshold = 80
    filters_cfg = getattr(settings, "filters", None)
    if filters_cfg is not None:
        fuzz_threshold = int(getattr(filters_cfg, "fuzz_threshold", 80))

    prefilter_kept: list[dict] = []
    dropped_title = 0
    dropped_company = 0
    dropped_fuzz = 0
    dropped_user_reject = 0
    for raw_job in new_raw_jobs:
        # LinkedIn raw rows carry ``title`` / ``companyName``;
        # JobSpy / ATS / RSS adapters emit ``role_title`` /
        # ``company_title`` directly. Without this fallback the fuzz
        # filter saw title="" for every non-LinkedIn row and dropped
        # 100% of them as off-topic.
        title = (raw_job.get("title") or raw_job.get("role_title") or "").strip()
        company = (
            raw_job.get("companyName")
            or raw_job.get("company")
            or raw_job.get("company_title")
            or ""
        )
        # Per-user rejection list: dedup_hash of (title|company|location).
        # Previously `rejected_ids` was loaded but never consulted — making
        # `config/rejected.json` write-only. This closes the loop.
        raw_loc = (
            raw_job.get("formattedLocation")
            or raw_job.get("location")
            or raw_job.get("role_location")
            or ""
        )
        dh = generate_job_id(title, company, raw_loc)
        if stoplists.is_in_reject_list(dh):
            dropped_user_reject += 1
            logger.debug("prefilter drop (user reject): %s @ %s", title, company)
            _emit_ingest_drop(
                title=title, company=company, location=raw_loc, reason="user_reject"
            )
            continue
        if stoplists.is_title_blacklisted(title):
            dropped_title += 1
            logger.debug("prefilter drop (title bl): %s", title)
            _emit_ingest_drop(
                title=title, company=company, location=raw_loc, reason="title-blacklist"
            )
            continue
        if stoplists.is_company_blacklisted(company):
            dropped_company += 1
            logger.debug("prefilter drop (company bl): %s", company)
            _emit_ingest_drop(
                title=title,
                company=company,
                location=raw_loc,
                reason="company-blacklist",
            )
            continue
        if not is_query_relevant(title, query, threshold=fuzz_threshold):
            dropped_fuzz += 1
            logger.debug("prefilter drop (fuzz<%d): %s", fuzz_threshold, title)
            _emit_ingest_drop(
                title=title,
                company=company,
                location=raw_loc,
                reason=f"off-topic (fuzz<{fuzz_threshold})",
            )
            continue
        prefilter_kept.append(raw_job)

    logger.info(
        "prefilter %d -> %d (user_reject=%d, title_bl=%d, company_bl=%d, fuzz<%d=%d)",
        len(new_raw_jobs),
        len(prefilter_kept),
        dropped_user_reject,
        dropped_title,
        dropped_company,
        fuzz_threshold,
        dropped_fuzz,
    )
    stats["prefilter_dropped"] = (
        dropped_title + dropped_company + dropped_fuzz + dropped_user_reject
    )
    stats["prefilter_dropped_title"] = dropped_title
    stats["prefilter_dropped_company"] = dropped_company
    stats["prefilter_dropped_fuzz"] = dropped_fuzz
    stats["prefilter_dropped_user_reject"] = dropped_user_reject
    new_raw_jobs = prefilter_kept

    if not new_raw_jobs:
        logger.info("No jobs remain after pre-LLM stoplist/fuzz filter.")
        return stats

    # 3. Process only the new jobs (no duplicates)
    # Pass ORIGINAL DB cache, not modified one
    original_db_cache = await load_existing_external_ids(source)

    # T-311 provenance: stamp every row with the search that surfaced it. If
    # the caller passed explicit search_query/search_location kwargs, use them;
    # otherwise fall back to the live flow args.
    provenance_query = search_query if search_query is not None else query
    provenance_location = search_location if search_location is not None else location

    (
        saved_count,
        filtered_count,
        failed_count,
        dropped_prefilter_error,
    ) = await process_job_batch(
        raw_jobs=new_raw_jobs,
        source_name=source,
        adapter=adapter,
        credentials=credentials,
        fetch_details=fetch_details,
        concurrency=process_concurrency,
        existing_ids_cache=original_db_cache,  # Pass clean cache
        prefilter_enabled=prefilter_enabled,
        prefilter_threshold=prefilter_threshold,
        search_query=provenance_query,
        search_location=provenance_location,
        # MT-116/MT-111: thread owner so prefilter + dedup honour the row.
        user_id=user,
    )
    stats["dropped_prefilter_error"] = dropped_prefilter_error

    # T-311: rows filtered out as duplicates by the in-memory check above never
    # reach bulk_save, but they DO still need a last_seen bump so the
    # dashboard can surface "still-posted" jobs. Run a targeted stamp for them.
    duplicate_external_ids: list[str] = []
    duplicate_hashes: dict[str, str] = {}
    for job in raw_jobs:
        # Source-agnostic id lookup: non-LinkedIn adapters emit
        # ``external_id`` directly; LinkedIn raw payloads carry the
        # encoded ``entityUrn``.
        eid = job.get("external_id") or job.get("entityUrn", "").split(":")[-1] or ""
        if not eid:
            continue
        if eid in existing_ids_in_db:
            duplicate_external_ids.append(eid)
            # Try flat canonical keys first (all non-LinkedIn adapters),
            # then fall back to LinkedIn's nested company-resolution path.
            company = (
                job.get("company_title")
                or job.get("companyName")
                or job.get("company")
                or (
                    job.get("companyDetails", {})
                    .get(
                        "com.linkedin.voyager.deco.jobs.web.shared.WebCompactJobPostingCompany",
                        {},
                    )
                    .get("companyResolutionResult", {})
                    .get("name")
                )
            )
            duplicate_hashes[eid] = generate_job_id(
                job.get("role_title") or job.get("title"),
                company,
                job.get("role_location") or job.get("formattedLocation"),
            )
    if duplicate_external_ids:
        try:
            async with get_session() as session:
                await _stamp_provenance(
                    session,
                    source=source,
                    external_ids=duplicate_external_ids,
                    dedup_hashes=duplicate_hashes,
                    search_query=provenance_query,
                    search_location=provenance_location,
                    touch_first_seen=False,
                )
                await session.commit()
        except Exception as dup_exc:
            logger.warning(f"last_seen bump on duplicates failed: {dup_exc}")

    stats["saved"] = saved_count
    stats["filtered"] = filtered_count
    stats["failed"] = failed_count

    # Update Redis cache with newly processed job hashes
    if saved_count > 0 or filtered_count > 0:
        try:
            # Convert processed jobs back to dict format for caching
            job_dicts = []
            for job in new_raw_jobs:
                if isinstance(job, dict):
                    job_dicts.append(job)
                else:
                    # Skip caching if jobs are already processed objects
                    break

            if job_dicts:
                # MT-118: tenant-scoped write so we do not leak this user's
                # ingest into another tenant's shared dedup set.
                await cache.cache_job_hashes(
                    source,
                    job_dicts,
                    ttl=900,
                    user_id=str(user) if user else None,
                )
                logger.debug(f"Updated Redis cache with {len(job_dicts)} job hashes")
        except Exception as e:
            logger.debug(
                f"Redis cache update failed: {e}"
            )  # Silent fail for cache update

    end_time = time.time()
    duration = end_time - start_time

    # Calculate final metrics
    total_processed = saved_count + filtered_count + failed_count
    stats["skipped"] = skipped_duplicates + (
        len(new_raw_jobs) - total_processed
    )  # Include any processing failures as skipped
    stats["db_duplicates"] = db_duplicates
    stats["content_duplicates"] = content_duplicates

    logger.info(f"Job ingestion flow completed in {duration:.2f} seconds")
    logger.info(
        f"Results: {stats['saved']} relevant jobs saved, {stats['filtered']} jobs filtered out, "
        f"{stats['failed']} jobs failed, {stats['skipped']} jobs skipped (duplicates/errors).",
    )
    logger.info("🔍 FINAL DUPLICATE BREAKDOWN:")
    logger.info(f"   • DB duplicates: {stats.get('db_duplicates', 0)}")
    logger.info(f"   • Content duplicates: {stats.get('content_duplicates', 0)}")
    logger.info(f"   • Redis cache hits: {stats.get('redis_hits', 0)}")
    logger.info(f"   • DB cache hits: {stats.get('db_hits', 0)}")

    # Stage-by-stage funnel (bughunt-b): single line that accounts for every
    # fetched job so the "30 fetched, 1 saved — where did the 23 go?" black
    # hole is never reopaque again. Every job must show up in exactly one
    # bucket. Identity check: fetched = dupes + prefilter_dropped + filtered
    # (LLM) + prefilter_error + failed + saved.
    fetched_ = stats.get("total_fetched", 0)
    dupes_ = stats.get("db_duplicates", 0) + stats.get("content_duplicates", 0)
    pfd_ = stats.get("prefilter_dropped", 0)
    filt_ = stats.get("filtered", 0)
    fail_ = stats.get("failed", 0)
    pferr_ = stats.get("dropped_prefilter_error", 0)
    saved_ = stats.get("saved", 0)
    accounted = dupes_ + pfd_ + filt_ + fail_ + pferr_ + saved_
    logger.info(
        "FUNNEL: fetched=%d = dupes=%d + prefilter_dropped=%d "
        "(title=%d, company=%d, fuzz=%d, user_reject=%d) + "
        "llm_filtered=%d + dropped_prefilter_error=%d + failed=%d + "
        "saved=%d (accounted=%d, missing=%d)",
        fetched_,
        dupes_,
        pfd_,
        stats.get("prefilter_dropped_title", 0),
        stats.get("prefilter_dropped_company", 0),
        stats.get("prefilter_dropped_fuzz", 0),
        stats.get("prefilter_dropped_user_reject", 0),
        filt_,
        pferr_,
        fail_,
        saved_,
        accounted,
        max(0, fetched_ - accounted),
    )
    logger.info(
        f"Performance: {stats['total_fetched'] / duration:.1f} jobs/sec fetched, {stats['saved'] / duration:.1f} jobs/sec saved"
    )

    # T-322 / MT-117: mark this combination done only when the run made
    # real progress (saved or filtered at least one row). A flow that
    # ended on early-return paths or wrote zero rows must not lock the
    # combination — otherwise transient outages stick for the full TTL.
    if (stats.get("saved", 0) + stats.get("filtered", 0)) > 0:
        try:
            ckpt.mark_done(query, location or "", checkpoint_filters)
        except OSError as exc:
            logger.warning("checkpoint mark_done failed: %s", exc)
    else:
        logger.info(
            "checkpoint NOT marked done (zero progress); next tick will retry",
            extra={
                "ingest.zero_progress": True,
                "query": query,
                "location": location or "",
                "source": source,
            },
        )

    return stats


if __name__ == "__main__":
    import argparse
    import sys

    # Configure logging
    log_level = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, log_level),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    # Parse command line arguments with argparse for better flag support
    parser = argparse.ArgumentParser(description="Ingest jobs from various sources")
    parser.add_argument("query", help="Search query")
    parser.add_argument("location", nargs="?", help="Location filter")
    parser.add_argument("source", nargs="?", default="linkedin", help="Source name")
    parser.add_argument(
        "limit", nargs="?", type=int, default=25, help="Maximum results"
    )
    parser.add_argument(
        "--prefilter", action="store_true", help="Enable LLM prefiltering"
    )
    parser.add_argument(
        "--prefilter-threshold", type=float, help="Prefilter threshold (0.0-1.0)"
    )
    parser.add_argument(
        "--no-fetch-details",
        action="store_true",
        help="Skip fetching detailed job info",
    )

    args = parser.parse_args()

    # Run the flow with parsed arguments
    results = asyncio.run(
        ingest_jobs(
            query=args.query,
            location=args.location,
            source=args.source,
            limit=args.limit,
            fetch_details=not args.no_fetch_details,
            prefilter_enabled=args.prefilter,
            prefilter_threshold=args.prefilter_threshold,
        )
    )

    if results.get("filtered", 0) > 0:
        pass
