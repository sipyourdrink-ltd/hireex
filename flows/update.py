#!/usr/bin/env python
"""
Update flow to check and remove unpublished job listings from the database.

This script:
1. Fetches all job listings from the database
2. Checks their current status on LinkedIn
3. Removes jobs that are no longer published (CLOSED, DELETED, etc.)
"""

import asyncio
from datetime import UTC, datetime, timedelta
import json
import logging
import os

from sqlalchemy import and_, delete, func, or_, select
from tenacity import retry, stop_after_attempt, wait_fixed

from core.db.engine import get_session
from core.db.models import JobListing
from core.sources import all_sources
from core.sources.base import SourceAdapter

logger = logging.getLogger(__name__)


def get_run_logger() -> logging.Logger:
    """Return the flow logger.

    Post-MT-650 (Prefect rip): ``get_run_logger`` is a thin shim over
    :func:`logging.getLogger` so call sites keep working without churn.
    """
    return logging.getLogger("hireex.flow.update")


@retry(stop=stop_after_attempt(3), wait=wait_fixed(0), reraise=True)
async def delete_job_by_id(job_id: int) -> int:
    """Delete a single job by ID immediately.

    Args:
        job_id: Primary key of the job to delete

    Returns:
        Number of rows deleted (0 or 1)
    """
    run_logger = get_run_logger()
    async with get_session() as session:
        result = await session.execute(
            delete(JobListing).where(JobListing.id == job_id),
        )
        await session.commit()
        deleted_count = result.rowcount or 0
        if deleted_count:
            run_logger.debug(f"Deleted job id={job_id} immediately")
        return deleted_count


@retry(stop=stop_after_attempt(3), wait=wait_fixed(10), reraise=True)
async def get_jobs_to_check(
    source: str = "linkedin",
    batch_size: int = 100,
    days_old: int | None = None,
    check_all: bool = False,
    min_score: float | None = None,
) -> list[dict]:
    """
    Get jobs from database that need to be checked for unpublished status.

    Args:
        source: Job source (default: linkedin)
        batch_size: Number of jobs to check in one batch
        days_old: Only check jobs older than N days (None = check all)
        check_all: If True, check all jobs regardless of score
        min_score: Only check jobs with match_score >= this value

    Returns:
        List of job records to check
    """
    run_logger = get_run_logger()

    async with get_session() as session:
        # Build query
        query = select(
            JobListing.id,
            JobListing.external_id,
            JobListing.role_title,
            JobListing.company_title,
            JobListing.posting_date,
            JobListing.created_at,
            JobListing.unified_score,
        ).where(
            JobListing.source == source,
        )

        # Add age filter if specified
        if days_old is not None:
            cutoff_date = datetime.now(UTC) - timedelta(days=days_old)
            query = query.where(
                or_(
                    JobListing.posting_date < cutoff_date,
                    and_(
                        JobListing.posting_date.is_(None),
                        JobListing.created_at < cutoff_date,
                    ),
                ),
            )

        # Add score-based filters
        if min_score is not None:
            # Filter by minimum unified_score (0-100 scale)
            # Note: previously used match_score; unified_score is used elsewhere in this flow
            query = query.where(JobListing.unified_score >= min_score)
        elif not check_all:
            # Default: prioritize unscored or low-scored jobs
            # unified_score is 0-100; 30 roughly corresponds to 0.3 in 0-1 scale
            query = query.where(
                or_(
                    JobListing.unified_score.is_(None),
                    JobListing.unified_score < 30,
                ),
            )

        # Order by oldest first
        query = query.order_by(
            JobListing.posting_date.asc().nulls_first(),
            JobListing.created_at.asc(),
        ).limit(batch_size)

        result = await session.execute(query)
        jobs = [dict(row._mapping) for row in result]

        run_logger.info(f"Found {len(jobs)} jobs to check for unpublished status")

        # When using days_old, log the computed cutoff to make filtering explicit
        if days_old is not None:
            cutoff_date = datetime.now(UTC) - timedelta(days=days_old)
            run_logger.info(f"Age cutoff: jobs older than {cutoff_date.isoformat()}")

        # Get some stats
        if jobs:
            stats_query = select(
                func.count(JobListing.id).label("total"),
                func.count(JobListing.unified_score).label("scored"),
                func.avg(JobListing.unified_score).label("avg_score"),
            ).where(JobListing.source == source)

            stats_result = await session.execute(stats_query)
            stats = stats_result.one()

            run_logger.info(
                f"Database stats: {stats.total} total jobs, "
                f"{stats.scored} scored, avg score: {stats.avg_score:.3f}",
            )

    return jobs


async def check_job_status(
    job: dict, adapter: SourceAdapter
) -> tuple[dict, bool, str | None]:
    """
    Check if a job is still published on LinkedIn.

    Args:
        job: Job record from database
        adapter: LinkedIn adapter instance

    Returns:
        Tuple of (job_dict, is_unpublished, reason)
    """
    run_logger = get_run_logger()
    job_id = job["external_id"]

    try:
        # Add delay to avoid rate limiting
        await asyncio.sleep(1)

        # Fetch current job details
        job_details = await adapter.get_job_details(job_id)

        # Check if job is unpublished
        is_unpublished = False
        reason = None

        if not job_details:
            is_unpublished = True
            reason = "empty_response"
        elif job_details.get("jobState") in ["CLOSED", "DELETED", "EXPIRED"]:
            is_unpublished = True
            reason = f"jobState={job_details.get('jobState')}"
        elif job_details.get("isDeleted"):
            is_unpublished = True
            reason = "isDeleted=True"
        elif job_details.get("isClosed"):
            is_unpublished = True
            reason = "isClosed=True"
        elif job_details.get("closedAt") or job_details.get("deletedAt"):
            is_unpublished = True
            reason = "has closedAt/deletedAt timestamp"
        elif not job_details.get("title") and not job_details.get("companyName"):
            is_unpublished = True
            reason = "missing title and company"

        if is_unpublished:
            run_logger.info(
                f"Job {job_id} ({job['role_title']}) is UNPUBLISHED: {reason}",
            )
        else:
            run_logger.debug(f"Job {job_id} is still active")

        return job, is_unpublished, reason

    except Exception as e:
        run_logger.exception(f"Error checking job {job_id}: {e}")
        # Don't delete on error - job might still be valid
        return job, False, f"error: {e!s}"


@retry(stop=stop_after_attempt(3), wait=wait_fixed(0), reraise=True)
async def delete_unpublished_jobs(unpublished_jobs: list[dict]) -> int:
    """
    Delete unpublished jobs from the database.

    Args:
        unpublished_jobs: List of job records to delete

    Returns:
        Number of jobs deleted
    """
    run_logger = get_run_logger()

    if not unpublished_jobs:
        return 0

    job_ids = [job["id"] for job in unpublished_jobs]

    async with get_session() as session:
        # Delete jobs
        result = await session.execute(
            delete(JobListing).where(JobListing.id.in_(job_ids)),
        )
        await session.commit()

        deleted_count = result.rowcount
        run_logger.info(f"Deleted {deleted_count} unpublished jobs from database")

        # Log details of deleted jobs
        for job in unpublished_jobs[:10]:  # Log first 10
            run_logger.debug(
                f"Deleted: {job['external_id']} - {job['role_title']} at {job['company_title']}",
            )

        if len(unpublished_jobs) > 10:
            run_logger.debug(f"... and {len(unpublished_jobs) - 10} more")

    return deleted_count


async def update_jobs(
    source: str = "linkedin",
    batch_size: int = 200,
    days_old: int | None = 7,
    check_all: bool = False,
    dry_run: bool = False,
    concurrency: int = 5,
    min_score: float | None = None,
) -> dict[str, int]:
    """
    Update job listings by removing unpublished ones.

    Args:
        source: Job source to check (default: linkedin)
        batch_size: Number of jobs to check in one batch
        days_old: Only check jobs older than N days (None = check all)
        check_all: If True, check all jobs regardless of score
        dry_run: If True, don't actually delete anything
        concurrency: Number of concurrent job checks
        min_score: Only check jobs with match_score >= this value

    Returns:
        Dictionary with update statistics
    """
    logger.info(
        f"Starting job update flow: source={source}, batch_size={batch_size}, "
        f"days_old={days_old}, check_all={check_all}, min_score={min_score}, dry_run={dry_run}",
    )

    # Resolve the provider adapter via the registry. Credentials, session
    # handshakes and mock toggles live inside the adapter — this flow
    # stays source-agnostic.
    sources = all_sources()
    if source not in sources:
        raise ValueError(f"unknown source: {source}")
    adapter = sources[source]()
    await adapter.initialize()

    # Initialize aggregated stats
    total_checked = 0
    total_unpublished_jobs = []
    total_error_count = 0
    total_deleted_count = 0

    # Process jobs in batches until all are processed (when check_all=True)
    batch_num = 0
    while True:
        batch_num += 1

        # Get jobs to check for this batch
        jobs_to_check = await get_jobs_to_check.fn(
            source=source,
            batch_size=batch_size,
            days_old=days_old,
            check_all=check_all,
            min_score=min_score,
        )

        if not jobs_to_check:
            if batch_num == 1:
                logger.info("No jobs found to check")
            else:
                logger.info(
                    f"No more jobs found to check after {batch_num - 1} batches"
                )
            break

        logger.info(
            f"Batch {batch_num}: Checking {len(jobs_to_check)} jobs for unpublished status"
        )

        # Check jobs concurrently with semaphore
        semaphore = asyncio.Semaphore(concurrency)

        async def check_with_semaphore(job):
            async with semaphore:
                return await check_job_status.fn(job, adapter)

        # Launch checks and process as they complete for immediate deletion
        tasks = [
            asyncio.create_task(check_with_semaphore(job)) for job in jobs_to_check
        ]
        batch_unpublished_jobs = []
        batch_error_count = 0

        for fut in asyncio.as_completed(tasks):
            try:
                result = await fut
            except Exception as e:  # Defensive: should be handled inside task
                logger.exception(f"Error in job check: {e}")
                batch_error_count += 1
                continue

            job, is_unpublished, reason = result
            if is_unpublished:
                batch_unpublished_jobs.append(job)
                # Immediate deletion per requirement
                if dry_run:
                    logger.info(
                        f"Would delete: {job['external_id']} - {job['role_title']} "
                        f"at {job['company_title']} (reason: {reason})",
                    )
                else:
                    try:
                        deleted = await delete_job_by_id.fn(job["id"])
                        total_deleted_count += deleted
                        if deleted == 0:
                            logger.warning(
                                f"Immediate delete returned 0 rows for job id={job['id']}",
                            )
                    except Exception as del_err:
                        logger.exception(
                            f"Immediate delete failed for job id={job['id']}: {del_err}",
                        )

        # Update totals
        total_checked += len(jobs_to_check)
        total_unpublished_jobs.extend(batch_unpublished_jobs)
        total_error_count += batch_error_count

        logger.info(
            f"Batch {batch_num} complete: {len(batch_unpublished_jobs)} unpublished jobs found, "
            f"{batch_error_count} errors",
        )

        # Deletion already performed above per job; keep DRY RUN details informative
        if dry_run and batch_unpublished_jobs:
            logger.info(
                f"Batch {batch_num} DRY RUN: Would delete {len(batch_unpublished_jobs)} jobs",
            )

        # If not checking all jobs, or if batch returned fewer jobs than batch_size, we're done
        if not check_all or len(jobs_to_check) < batch_size:
            break

    logger.info(
        f"All batches complete: {len(total_unpublished_jobs)} total unpublished jobs found, "
        f"{total_error_count} total errors across {batch_num} batches",
    )

    # total_deleted_count already tracked during immediate deletes

    # Save report
    if total_unpublished_jobs:
        report = {
            "timestamp": datetime.now().isoformat(),
            "checked": total_checked,
            "unpublished": len(total_unpublished_jobs),
            "deleted": total_deleted_count,
            "errors": total_error_count,
            "dry_run": dry_run,
            "batches_processed": batch_num,
            "jobs": [
                {
                    "id": job["id"],
                    "external_id": job["external_id"],
                    "title": job["role_title"],
                    "company": job["company_title"],
                    "posting_date": job["posting_date"].isoformat()
                    if job["posting_date"]
                    else None,
                    "created_at": job["created_at"].isoformat()
                    if job["created_at"]
                    else None,
                    "score": job["unified_score"],
                }
                for job in total_unpublished_jobs
            ],
        }

        report_path = (
            f"logs/update_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        )
        os.makedirs("logs", exist_ok=True)
        with open(report_path, "w") as f:
            json.dump(report, f, indent=2)
        logger.info(f"Report saved to: {report_path}")

    return {
        "checked": total_checked,
        "unpublished": len(total_unpublished_jobs),
        "deleted": total_deleted_count,
        "errors": total_error_count,
    }


if __name__ == "__main__":
    import sys

    # Configure logging
    log_level = os.environ.get("LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=getattr(logging, log_level),
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    )

    # Parse command line arguments
    batch_size = 200
    days_old = 7
    check_all = False
    dry_run = False

    for arg in sys.argv[1:]:
        if arg.startswith("--batch-size="):
            batch_size = int(arg.split("=")[1])
        elif arg.startswith("--days-old="):
            days_old = int(arg.split("=")[1]) if arg.split("=")[1] != "all" else None
        elif arg == "--check-all":
            check_all = True
        elif arg == "--dry-run":
            dry_run = True
        elif arg in ["-h", "--help"]:
            sys.exit(0)

    # Run the flow
    results = asyncio.run(
        update_jobs(
            batch_size=batch_size,
            days_old=days_old,
            check_all=check_all,
            dry_run=dry_run,
        )
    )
