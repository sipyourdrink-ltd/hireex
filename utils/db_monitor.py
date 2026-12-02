#!/usr/bin/env python
"""
Database connection monitor for debugging concurrent access issues.

Usage:
    python utils/db_monitor.py
"""

import asyncio
from datetime import datetime
import logging

from sqlalchemy import text

from core.config import _default_user_id, get_settings_for_user
from core.db.engine import (
    check_database_connection,
    get_pool_status,
    get_session,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)


async def monitor_connections() -> None:
    """Monitor database connections and pool status."""

    # Check basic connectivity
    is_connected, error = await check_database_connection()
    if not is_connected:
        logger.error(f"Database connection failed: {error}")
        return

    logger.info("Database connection successful")

    # Get pool status
    pool_status = await get_pool_status()
    logger.info(f"Pool status: {pool_status}")

    # Run some test queries to check performance
    logger.info("\nRunning performance tests...")

    # Test 1: Simple query
    start = datetime.now()
    async with get_session() as session:
        result = await session.execute(text("SELECT COUNT(*) FROM job_listings"))
        count = result.scalar()
    duration = (datetime.now() - start).total_seconds()
    logger.info(f"Test 1 - Count query: {count} jobs in {duration:.3f}s")

    # Test 2: Concurrent queries
    logger.info("\nTest 2 - Running 10 concurrent queries...")

    async def run_query(idx):
        start = datetime.now()
        async with get_session() as session:
            result = await session.execute(
                text("SELECT COUNT(*) FROM job_listings WHERE match_score IS NULL"),
            )
            count = result.scalar()
        duration = (datetime.now() - start).total_seconds()
        return idx, count, duration

    tasks = [run_query(i) for i in range(10)]
    results = await asyncio.gather(*tasks)

    for idx, count, duration in results:
        logger.info(f"  Query {idx}: {count} unscored jobs in {duration:.3f}s")

    # Check pool status after concurrent queries
    pool_status = await get_pool_status()
    logger.info(f"\nPool status after concurrent queries: {pool_status}")

    # Test 3: Lock contention test
    logger.info("\nTest 3 - Testing lock contention...")

    async def update_with_lock(idx):
        start = datetime.now()
        try:
            async with get_session() as session:
                # Try to lock and update the same set of records
                result = await session.execute(
                    text("""
                        UPDATE job_listings
                        SET is_being_scored = true
                        WHERE id IN (
                            SELECT id FROM job_listings
                            WHERE is_being_scored = false
                            LIMIT 5
                            FOR UPDATE SKIP LOCKED
                        )
                        RETURNING id
                    """),
                )
                updated_ids = [row[0] for row in result]
                await session.commit()

                # Simulate some work
                await asyncio.sleep(0.5)

                # Release locks
                await session.execute(
                    text("""
                        UPDATE job_listings
                        SET is_being_scored = false
                        WHERE id = ANY(:ids)
                    """),
                    {"ids": updated_ids},
                )
                await session.commit()

            duration = (datetime.now() - start).total_seconds()
            return idx, len(updated_ids), duration, None
        except Exception as e:
            duration = (datetime.now() - start).total_seconds()
            return idx, 0, duration, str(e)

    tasks = [update_with_lock(i) for i in range(5)]
    results = await asyncio.gather(*tasks)

    for idx, count, duration, error in results:
        if error:
            logger.error(f"  Worker {idx}: Failed in {duration:.3f}s - {error}")
        else:
            logger.info(f"  Worker {idx}: Updated {count} records in {duration:.3f}s")

    # Final pool status
    pool_status = await get_pool_status()
    logger.info(f"\nFinal pool status: {pool_status}")

    # MT-03: process-global monitor — admin settings only.
    settings = get_settings_for_user(_default_user_id())
    logger.info("\nDatabase configuration:")
    logger.info(f"  Pool size: {settings.database.pool_size}")
    logger.info(f"  Max overflow: {settings.database.max_overflow}")
    logger.info(f"  Echo: {settings.database.echo}")


async def test_parallel_scripts() -> None:
    """Simulate running ingest and score scripts in parallel."""
    logger.info("\nTest 4 - Simulating parallel script execution...")

    async def simulate_ingest() -> None:
        logger.info("Ingest: Starting...")
        for i in range(3):
            async with get_session() as session:
                # Simulate loading existing IDs
                result = await session.execute(
                    text(
                        "SELECT COUNT(*) FROM job_listings WHERE source = 'greenhouse'"
                    ),
                )
                count = result.scalar()
                logger.info(f"Ingest: Iteration {i + 1}, found {count} existing jobs")

                # Simulate batch insert
                await asyncio.sleep(1)
        logger.info("Ingest: Completed")

    async def simulate_score() -> None:
        logger.info("Score: Starting...")
        for i in range(5):
            async with get_session() as session:
                # Simulate getting unscored jobs
                result = await session.execute(
                    text("""
                        SELECT COUNT(*) FROM job_listings
                        WHERE match_score IS NULL AND is_being_scored = false
                    """),
                )
                count = result.scalar()
                logger.info(f"Score: Iteration {i + 1}, found {count} unscored jobs")

                # Simulate scoring
                await asyncio.sleep(0.5)
        logger.info("Score: Completed")

    # Run both "scripts" in parallel
    await asyncio.gather(simulate_ingest(), simulate_score())

    # Check final pool status
    pool_status = await get_pool_status()
    logger.info(f"\nPool status after parallel execution: {pool_status}")


async def main() -> None:
    """Main monitoring function."""
    logger.info("Starting database connection monitor...")

    try:
        await monitor_connections()
        await test_parallel_scripts()
    except Exception as e:
        logger.error(f"Monitor failed: {e}", exc_info=True)
    finally:
        # Cleanup
        from core.db.engine import cleanup_engine

        await cleanup_engine()


if __name__ == "__main__":
    asyncio.run(main())
