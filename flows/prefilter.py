"""
Standalone prefilter flow for sweeping existing job listings.

Applies LLM prefiltering to existing jobs in job_listings table
and moves irrelevant ones to filtered_jobs table.
"""

import asyncio
from datetime import UTC, datetime, timedelta
import logging
import os
import time

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from tenacity import retry, stop_after_attempt, wait_fixed

from core.config import _default_user_id, get_settings_for_user
from core.db.engine import get_session
from core.db.models import FilteredJobListing, JobListing
from core.filters.llm_prefilter import LLMPrefilter

logger = logging.getLogger(__name__)


def get_run_logger() -> logging.Logger:
    """Return the flow logger.

    Post-MT-650 (Prefect rip): ``get_run_logger`` is a thin shim over
    :func:`logging.getLogger` so call sites keep working without churn.
    """
    return logging.getLogger("hireex.flow.prefilter")


@retry(stop=stop_after_attempt(3), wait=wait_fixed(10), reraise=True)
async def load_candidate_jobs(
    limit: int = 500,
    days_back: int = 30,
    batch_size: int = 50,
) -> list[JobListing]:
    """
    Load candidate jobs from job_listings table for prefiltering.

    Args:
        limit: Maximum number of jobs to load
        days_back: Only consider jobs from last N days
        batch_size: Batch size for database queries

    Returns:
        List of JobListing objects to evaluate
    """
    run_logger = get_run_logger()

    # Calculate date threshold
    cutoff_date = datetime.now(UTC) - timedelta(days=days_back)

    jobs = []
    offset = 0

    while len(jobs) < limit:
        current_batch_size = min(batch_size, limit - len(jobs))

        try:
            async with get_session() as session:
                # Load jobs that haven't been prefiltered yet
                # (prefilter_match_score is NULL).
                # MT-119: skip semantic-dup mirrors. ``duplicate_of IS NOT
                # NULL`` rows already inherited the source row's score,
                # so re-running the LLM on them would double-bill and
                # could drop a shortlisted row when the second classify
                # disagrees with the first.
                stmt = (
                    select(JobListing)
                    .where(JobListing.created_at >= cutoff_date)
                    .where(JobListing.prefilter_match_score.is_(None))
                    .where(JobListing.duplicate_of.is_(None))
                    .order_by(JobListing.created_at.desc())
                    .offset(offset)
                    .limit(current_batch_size)
                )

                result = await session.execute(stmt)
                batch_jobs = result.scalars().all()

                if not batch_jobs:
                    break

                jobs.extend(batch_jobs)
                offset += len(batch_jobs)

                run_logger.info(
                    f"Loaded batch of {len(batch_jobs)} jobs (total: {len(jobs)})"
                )

        except Exception as e:
            run_logger.exception(f"Error loading jobs batch at offset {offset}: {e}")
            break

    run_logger.info(f"Loaded {len(jobs)} candidate jobs for prefiltering")
    return jobs


@retry(stop=stop_after_attempt(3), wait=wait_fixed(5), reraise=True)
async def prefilter_job_batch(
    jobs: list[JobListing],
    threshold: float = 0.45,
    dry_run: bool = False,
    user_id: str | None = None,
) -> dict[str, int]:
    """
    Apply prefiltering to a batch of jobs.

    Args:
        jobs: List of jobs to prefilter
        threshold: Relevance threshold for filtering
        dry_run: If True, only log decisions without making changes
        user_id: Email of the prefilter's owning user. ``None`` falls
            back to ``Settings.auth.default_user`` (admin) per MT-03.

    Returns:
        Dictionary with counts of relevant, filtered, and failed jobs
    """
    run_logger = get_run_logger()

    if not jobs:
        return {"relevant": 0, "filtered": 0, "failed": 0}

    # Initialize prefilter
    try:
        # MT-03: thread the user id through so the prefilter consumes the
        # right per-user prompt + LLM tier.
        _user = user_id or _default_user_id()
        prefilter = LLMPrefilter(user_id=_user)
        settings = get_settings_for_user(_user)
        timeout = settings.prefilter.timeout
        run_logger.info(
            f"Prefilter initialized for batch of {len(jobs)} jobs (timeout: {timeout}s)"
        )
    except Exception as e:
        run_logger.exception(f"Failed to initialize prefilter: {e}")
        return {"relevant": 0, "filtered": 0, "failed": len(jobs)}

    relevant_count = 0
    filtered_count = 0
    failed_count = 0

    for job in jobs:
        try:
            # Add small delay to prevent Ollama overload
            await asyncio.sleep(0.5)

            # Apply prefilter with retry logic
            prefilter_response = await prefilter.assess(
                title=job.role_title,
                description=job.role_description,
                timeout=timeout,
            )

            # Prepare prefilter data
            prefilter_data = {
                "match_score": prefilter_response.match_score,
                "confidence": prefilter_response.confidence,
                "reasoning": prefilter_response.reasoning,
                "elapsed_s": prefilter_response.elapsed_s,
                "threshold": threshold,
                "processed_at": datetime.now(UTC).isoformat(),
            }

            # Update job with prefilter results
            reasoning = f"[prefilter] {prefilter_response.reasoning}"
            if job.ai_model_reasoning:
                job.ai_model_reasoning = f"{reasoning}; {job.ai_model_reasoning}"
            else:
                job.ai_model_reasoning = reasoning

            # Save prefilter score to dedicated field
            job.prefilter_match_score = prefilter_response.match_score

            if not job.raw_payload:
                job.raw_payload = {}
            job.raw_payload["prefilter"] = prefilter_data

            # Decide action based on threshold
            if prefilter_response.match_score < threshold:
                # Job should be moved to filtered_jobs IMMEDIATELY
                job_data = {
                    k: v
                    for k, v in job.__dict__.items()
                    if k != "id" and not k.startswith("_")
                }

                # Generate new UUID for filtered_jobs to avoid conflicts
                import uuid

                job_data["uuid"] = uuid.uuid4()

                filtered_job = FilteredJobListing(**job_data)

                # Move to filtered_jobs table immediately (unless dry run)
                if not dry_run:
                    async with get_session() as session:
                        try:
                            # Add to filtered_jobs
                            session.add(filtered_job)
                            await session.flush()  # Get ID

                            # Remove from job_listings
                            await session.delete(job)
                            await session.commit()

                            run_logger.info(
                                f"🔄 MOVED: '{job.role_title}' at {job.company_title} → filtered_jobs"
                            )

                        except IntegrityError as e:
                            await session.rollback()
                            if "duplicate key value violates unique constraint" in str(
                                e
                            ):
                                # Job already exists in filtered_jobs, just remove from job_listings
                                run_logger.warning(
                                    f"⚠️  DUPLICATE: '{job.role_title}' already in filtered_jobs, removing from job_listings"
                                )
                                await session.delete(job)
                                await session.commit()
                                run_logger.info(
                                    f"🗑️  REMOVED: '{job.role_title}' from job_listings (duplicate)"
                                )
                            else:
                                raise  # Re-raise if it's a different integrity error

                filtered_count += 1

                run_logger.info(
                    f"🚫 FILTERED: '{job.role_title}' at {job.company_title} "
                    f"(score={prefilter_response.match_score:.2f} < {threshold}) - "
                    f"{prefilter_response.reasoning}",
                )
            else:
                # Job stays in job_listings but gets updated with prefilter data immediately
                if not dry_run:
                    async with get_session() as session:
                        await session.merge(job)
                        await session.commit()
                        run_logger.info(
                            f"📝 UPDATED: '{job.role_title}' at {job.company_title} with prefilter data"
                        )

                relevant_count += 1

                run_logger.info(
                    f"✅ RELEVANT: '{job.role_title}' at {job.company_title} "
                    f"(score={prefilter_response.match_score:.2f} >= {threshold}) - "
                    f"{prefilter_response.reasoning}",
                )

        except Exception as e:
            # При ошибке НЕ перемещаем вакансию в filtered_jobs
            # Оставляем её в job_listings для повторной обработки
            run_logger.exception(
                f"❌ FAILED: '{job.role_title}' at {job.company_title} - {e!s}"
            )
            run_logger.info("🔄 RETRY LATER: Job will remain in job_listings for retry")
            failed_count += 1

            # Не добавляем prefilter данные в raw_payload при ошибке
            # Это позволит системе попробовать снова позже

    run_logger.info(
        f"Prefilter results: {relevant_count} relevant, "
        f"{filtered_count} filtered, {failed_count} failed",
    )

    if dry_run:
        run_logger.info("DRY RUN: No database changes made")

    return {
        "relevant": relevant_count,
        "filtered": filtered_count,
        "failed": failed_count,
    }


async def prefilter_sweep(
    threshold: float = 0.45,
    limit: int = 500,
    days_back: int = 30,
    batch_size: int = 20,
    dry_run: bool = False,
) -> dict[str, int]:
    """
    Sweep existing job listings and apply prefiltering.

    Loads jobs from job_listings table, applies LLM prefiltering,
    and moves irrelevant jobs to filtered_jobs table.

    Args:
        threshold: Relevance threshold (0.0-1.0)
        limit: Maximum number of jobs to process
        days_back: Only process jobs from last N days
        batch_size: Number of jobs to process in each batch
        dry_run: If True, only log decisions without making changes

    Returns:
        Dictionary with processing statistics
    """
    start_time = time.time()
    logger.info(
        f"Starting prefilter sweep: threshold={threshold}, limit={limit}, "
        f"days_back={days_back}, batch_size={batch_size}, dry_run={dry_run}",
    )

    # Load candidate jobs
    jobs = await load_candidate_jobs(limit=limit, days_back=days_back)

    if not jobs:
        logger.info("No jobs found to prefilter")
        return {"relevant": 0, "filtered": 0, "failed": 0, "total_processed": 0}

    # Process jobs in batches
    total_relevant = 0
    total_filtered = 0
    total_failed = 0

    for i in range(0, len(jobs), batch_size):
        batch = jobs[i : i + batch_size]
        batch_num = i // batch_size + 1
        total_batches = (len(jobs) + batch_size - 1) // batch_size

        logger.info(f"Processing batch {batch_num}/{total_batches} ({len(batch)} jobs)")

        batch_results = await prefilter_job_batch(
            jobs=batch,
            threshold=threshold,
            dry_run=dry_run,
        )

        total_relevant += batch_results["relevant"]
        total_filtered += batch_results["filtered"]
        total_failed += batch_results["failed"]

        # Small delay between batches to avoid overwhelming the LLM API
        if i + batch_size < len(jobs):
            await asyncio.sleep(2)

    end_time = time.time()
    duration = end_time - start_time
    total_processed = total_relevant + total_filtered + total_failed

    logger.info(f"Prefilter sweep completed in {duration:.2f} seconds")
    logger.info(
        f"Results: {total_relevant} relevant jobs, {total_filtered} filtered jobs, "
        f"{total_failed} failed jobs, {total_processed} total processed",
    )

    if total_processed > 0:
        logger.info(f"Performance: {total_processed / duration:.1f} jobs/sec")

    return {
        "relevant": total_relevant,
        "filtered": total_filtered,
        "failed": total_failed,
        "total_processed": total_processed,
    }


if __name__ == "__main__":
    import argparse

    # Configure logging
    log_level = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, log_level),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    # Parse command line arguments
    parser = argparse.ArgumentParser(description="Prefilter sweep for existing jobs")
    parser.add_argument("command", choices=["sweep"], help="Command to run")
    parser.add_argument(
        "--threshold", type=float, default=0.45, help="Prefilter threshold (0.0-1.0)"
    )
    parser.add_argument(
        "--limit", type=int, default=500, help="Maximum number of jobs to process"
    )
    parser.add_argument(
        "--days-back", type=int, default=30, help="Only process jobs from last N days"
    )
    parser.add_argument(
        "--batch-size", type=int, default=20, help="Batch size for processing"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Only log decisions without making changes",
    )

    args = parser.parse_args()

    if args.command == "sweep":
        results = asyncio.run(
            prefilter_sweep(
                threshold=args.threshold,
                limit=args.limit,
                days_back=args.days_back,
                batch_size=args.batch_size,
                dry_run=args.dry_run,
            )
        )

        if args.dry_run or results.get("filtered", 0) > 0:
            pass
    else:
        pass
