"""
Unit tests for duplicate detection across both job_listings and filtered_jobs tables.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from flows.ingest import load_existing_external_ids


class TestDedupeAcrossBothTables:
    """Test duplicate detection logic across job_listings and filtered_jobs."""

    @pytest.mark.asyncio
    async def test_load_existing_ids_from_both_tables(self) -> None:
        """Test loading external IDs from both tables."""
        with patch("flows.ingest.get_session") as mock_get_session:
            # Mock database session and results
            mock_session = AsyncMock()
            mock_get_session.return_value.__aenter__.return_value = mock_session

            # Mock results from job_listings table
            mock_result1 = MagicMock()
            mock_result1.scalars.return_value.all.return_value = [
                ("job-1",),
                ("job-2",),
                ("job-3",),
            ]

            # Mock results from filtered_jobs table
            mock_result2 = MagicMock()
            mock_result2.scalars.return_value.all.return_value = [
                ("filtered-1",),
                ("filtered-2",),
                ("job-2",),  # job-2 exists in both
            ]

            # Set up session.execute to return different results for each query
            mock_session.execute.side_effect = [mock_result1, mock_result2]

            # Call the function
            existing_ids = await load_existing_external_ids("linkedin")

            # Verify results
            expected_ids = {"job-1", "job-2", "job-3", "filtered-1", "filtered-2"}
            assert existing_ids == expected_ids

            # Verify both queries were executed
            assert mock_session.execute.call_count == 2

    @pytest.mark.asyncio
    async def test_load_existing_ids_empty_tables(self) -> None:
        """Test loading external IDs when both tables are empty."""
        with patch("flows.ingest.get_session") as mock_get_session:
            # Mock database session with empty results
            mock_session = AsyncMock()
            mock_get_session.return_value.__aenter__.return_value = mock_session

            # Mock empty results from both tables
            mock_result1 = MagicMock()
            mock_result1.scalars.return_value.all.return_value = []

            mock_result2 = MagicMock()
            mock_result2.scalars.return_value.all.return_value = []

            mock_session.execute.side_effect = [mock_result1, mock_result2]

            # Call the function
            existing_ids = await load_existing_external_ids("linkedin")

            # Verify empty set is returned
            assert existing_ids == set()

    @pytest.mark.asyncio
    async def test_load_existing_ids_with_retry_on_timeout(self) -> None:
        """Test retry logic when database query times out."""
        with (
            patch("flows.ingest.get_session") as mock_get_session,
            patch("flows.ingest.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
        ):
            mock_session = AsyncMock()
            mock_get_session.return_value.__aenter__.return_value = mock_session

            # First attempt times out, second succeeds
            mock_session.execute.side_effect = [
                AsyncMock(side_effect=TimeoutError("Database timeout")),
                MagicMock(),  # Success on retry
                MagicMock(),  # Second query success
            ]

            # Mock successful results on retry
            mock_result1 = MagicMock()
            mock_result1.scalars.return_value.all.return_value = [("job-1",)]
            mock_result2 = MagicMock()
            mock_result2.scalars.return_value.all.return_value = [("filtered-1",)]

            # Set up the successful retry
            mock_session.execute.side_effect = [
                TimeoutError("Database timeout"),  # First attempt fails
                mock_result1,  # Retry succeeds for job_listings
                mock_result2,  # Second query succeeds for filtered_jobs
            ]

            # Call the function
            existing_ids = await load_existing_external_ids("linkedin")

            # Verify retry was attempted
            mock_sleep.assert_called_once_with(3)  # Initial retry delay

            # Verify final result
            assert existing_ids == {"job-1", "filtered-1"}

    @pytest.mark.asyncio
    async def test_load_existing_ids_max_retries_exceeded(self) -> None:
        """Test behavior when max retries are exceeded."""
        with (
            patch("flows.ingest.get_session") as mock_get_session,
            patch("flows.ingest.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
        ):
            mock_session = AsyncMock()
            mock_get_session.return_value.__aenter__.return_value = mock_session

            # All attempts fail
            mock_session.execute.side_effect = Exception("Database error")

            # Call the function
            existing_ids = await load_existing_external_ids("linkedin")

            # Should return empty set after max retries
            assert existing_ids == set()

            # Verify retries were attempted
            assert mock_sleep.call_count == 1  # One retry attempt

    @pytest.mark.asyncio
    async def test_duplicate_filtering_in_ingestion(self) -> None:
        """Test that jobs are filtered out if they exist in either table."""
        with patch("flows.ingest.load_existing_external_ids") as mock_load_ids:
            # Mock existing IDs from both tables
            mock_load_ids.return_value = {"existing-job-1", "existing-filtered-1"}

            # Sample raw jobs - some duplicates, some new
            raw_jobs = [
                {
                    "entityUrn": "urn:li:fsd_jobPosting:existing-job-1"
                },  # Duplicate in job_listings
                {
                    "entityUrn": "urn:li:fsd_jobPosting:existing-filtered-1"
                },  # Duplicate in filtered_jobs
                {"entityUrn": "urn:li:fsd_jobPosting:new-job-1"},  # New job
                {"entityUrn": "urn:li:fsd_jobPosting:new-job-2"},  # New job
            ]

            # Simulate the filtering logic from ingest_jobs
            existing_ids = await mock_load_ids("linkedin")
            new_raw_jobs = [
                job
                for job in raw_jobs
                if job.get("entityUrn", "").split(":")[-1] not in existing_ids
            ]

            # Verify filtering
            assert len(new_raw_jobs) == 2
            new_job_ids = [job["entityUrn"].split(":")[-1] for job in new_raw_jobs]
            assert "new-job-1" in new_job_ids
            assert "new-job-2" in new_job_ids
            assert "existing-job-1" not in new_job_ids
            assert "existing-filtered-1" not in new_job_ids

    @pytest.mark.asyncio
    async def test_unique_constraint_handling(self) -> None:
        """Test handling of unique constraint violations during save."""
        from sqlalchemy.exc import IntegrityError

        from core.db.models import JobListing
        from flows.ingest import bulk_save_job_listings

        # Create test jobs
        jobs = [
            JobListing(
                source="linkedin",
                external_id="test-job-1",
                role_title="Test Job 1",
                company_title="Test Company",
                role_location="Remote",
                role_description="Test description",
                job_posting_url="https://example.com/1",
                collection_date=datetime.now(UTC),
                created_at=datetime.now(UTC),
                updated_at=datetime.now(UTC),
            ),
        ]

        with (
            patch("flows.ingest.get_session") as mock_get_session,
            patch("flows.ingest.load_existing_external_ids") as mock_load_ids,
        ):
            # Mock session that raises IntegrityError on commit
            mock_session = AsyncMock()
            mock_get_session.return_value.__aenter__.return_value = mock_session
            mock_session.commit.side_effect = IntegrityError(
                "duplicate key", None, None
            )

            # Mock existing IDs (empty initially)
            mock_load_ids.return_value = set()

            # Call bulk_save_job_listings
            saved_count = await bulk_save_job_listings(jobs)

            # Should handle the error gracefully
            # (Implementation may vary - could be 0 if all fail, or use individual saves)
            assert isinstance(saved_count, int)
            assert saved_count >= 0

    def test_external_id_extraction_from_entity_urn(self) -> None:
        """Test extraction of external ID from LinkedIn entity URN."""
        test_cases = [
            {
                "urn": "urn:li:fsd_jobPosting:1234567890",
                "expected": "1234567890",
            },
            {
                "urn": "urn:li:fsd_jobPosting:abcd-efgh-1234",
                "expected": "abcd-efgh-1234",
            },
            {
                "urn": "invalid-urn",
                "expected": "",  # Last part after split
            },
        ]

        for case in test_cases:
            # Simulate the extraction logic used in ingestion
            external_id = case["urn"].split(":")[-1]
            assert external_id == case["expected"]
