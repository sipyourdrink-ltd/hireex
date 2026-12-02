"""
Unit tests for ingestion prefilter routing logic.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.db.models import JobListing
from core.filters.llm_prefilter import PreFilterResponse
from flows.ingest import process_job_batch


class TestIngestPrefilterRouting:
    """Test prefilter routing in ingestion flow."""

    @pytest.fixture
    def sample_job_listing(self):
        """Create a sample JobListing for testing."""
        return JobListing(
            source="linkedin",
            external_id="test-job-123",
            role_title="Senior Python Developer",
            company_title="Test Company",
            role_location="Remote",
            role_description="We are looking for a senior Python developer...",
            job_posting_url="https://example.com/job/123",
            collection_date=datetime.now(UTC),
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )

    @pytest.fixture
    def sample_raw_job(self):
        """Create sample raw job data."""
        return {
            "entityUrn": "urn:li:fsd_jobPosting:test-job-123",
            "title": "Senior Python Developer",
            "companyDetails": {
                "com.linkedin.voyager.deco.jobs.web.shared.WebCompactJobPostingCompany": {
                    "companyResolutionResult": {
                        "name": "Test Company",
                    },
                },
            },
            "formattedLocation": "Remote",
            "description": {
                "text": "We are looking for a senior Python developer...",
            },
        }

    @pytest.mark.asyncio
    async def test_prefilter_routes_relevant_job(
        self, sample_raw_job, sample_job_listing
    ) -> None:
        """Test that relevant jobs are routed to job_listings table."""
        with (
            patch(
                "flows.ingest.fetch_job_details", new_callable=AsyncMock
            ) as mock_fetch,
            patch(
                "flows.ingest.parse_job_listing", new_callable=AsyncMock
            ) as mock_parse,
            patch(
                "flows.ingest.bulk_save_job_listings", new_callable=AsyncMock
            ) as mock_save_jobs,
            patch(
                "flows.ingest.bulk_save_filtered_jobs", new_callable=AsyncMock
            ) as mock_save_filtered,
            patch("flows.ingest.LLMPrefilter") as mock_prefilter_class,
        ):
            # Mock dependencies
            mock_fetch.return_value = {"detailed": "data"}
            mock_parse.return_value = sample_job_listing
            mock_save_jobs.return_value = 1
            mock_save_filtered.return_value = 0

            # Mock prefilter to return high relevance score
            mock_prefilter = MagicMock()
            mock_prefilter.assess = AsyncMock(
                return_value=PreFilterResponse(
                    match_score=0.85,  # Above threshold
                    confidence=0.90,
                    reasoning="Strong match for Python role",
                    elapsed_s=1.5,
                )
            )
            mock_prefilter_class.return_value = mock_prefilter

            # Run process_job_batch with prefiltering enabled
            saved, filtered, failed, _ = await process_job_batch(
                raw_jobs=[sample_raw_job],
                source_name="linkedin",
                credentials={"username": "test", "password": "test"},
                fetch_details=True,
                prefilter_enabled=True,
                prefilter_threshold=0.45,
            )

            # Verify results
            assert saved == 1
            assert filtered == 0
            assert failed == 0

            # Verify prefilter was called
            mock_prefilter.assess.assert_called_once()

            # Verify job was saved to main table
            mock_save_jobs.assert_called_once()
            mock_save_filtered.assert_not_called()

    @pytest.mark.asyncio
    async def test_prefilter_routes_irrelevant_job(
        self, sample_raw_job, sample_job_listing
    ) -> None:
        """Test that irrelevant jobs are routed to filtered_jobs table."""
        with (
            patch(
                "flows.ingest.fetch_job_details", new_callable=AsyncMock
            ) as mock_fetch,
            patch(
                "flows.ingest.parse_job_listing", new_callable=AsyncMock
            ) as mock_parse,
            patch(
                "flows.ingest.bulk_save_job_listings", new_callable=AsyncMock
            ) as mock_save_jobs,
            patch(
                "flows.ingest.bulk_save_filtered_jobs", new_callable=AsyncMock
            ) as mock_save_filtered,
            patch("flows.ingest.LLMPrefilter") as mock_prefilter_class,
        ):
            # Mock dependencies
            mock_fetch.return_value = {"detailed": "data"}
            mock_parse.return_value = sample_job_listing
            mock_save_jobs.return_value = 0
            mock_save_filtered.return_value = 1

            # Mock prefilter to return low relevance score
            mock_prefilter = MagicMock()
            mock_prefilter.assess = AsyncMock(
                return_value=PreFilterResponse(
                    match_score=0.25,  # Below threshold
                    confidence=0.85,
                    reasoning="Not relevant for technical role",
                    elapsed_s=1.2,
                )
            )
            mock_prefilter_class.return_value = mock_prefilter

            # Run process_job_batch with prefiltering enabled
            saved, filtered, failed, _ = await process_job_batch(
                raw_jobs=[sample_raw_job],
                source_name="linkedin",
                credentials={"username": "test", "password": "test"},
                fetch_details=True,
                prefilter_enabled=True,
                prefilter_threshold=0.45,
            )

            # Verify results
            assert saved == 0
            assert filtered == 1
            assert failed == 0

            # Verify prefilter was called
            mock_prefilter.assess.assert_called_once()

            # Verify job was saved to filtered table
            mock_save_filtered.assert_called_once()
            mock_save_jobs.assert_not_called()

    @pytest.mark.asyncio
    async def test_prefilter_disabled_routes_all_to_main(
        self, sample_raw_job, sample_job_listing
    ) -> None:
        """Test that when prefiltering is disabled, all jobs go to main table."""
        with (
            patch(
                "flows.ingest.fetch_job_details", new_callable=AsyncMock
            ) as mock_fetch,
            patch(
                "flows.ingest.parse_job_listing", new_callable=AsyncMock
            ) as mock_parse,
            patch(
                "flows.ingest.bulk_save_job_listings", new_callable=AsyncMock
            ) as mock_save_jobs,
            patch(
                "flows.ingest.bulk_save_filtered_jobs", new_callable=AsyncMock
            ) as mock_save_filtered,
        ):
            # Mock dependencies
            mock_fetch.return_value = {"detailed": "data"}
            mock_parse.return_value = sample_job_listing
            mock_save_jobs.return_value = 1
            mock_save_filtered.return_value = 0

            # Run process_job_batch with prefiltering disabled
            saved, filtered, failed, _ = await process_job_batch(
                raw_jobs=[sample_raw_job],
                source_name="linkedin",
                credentials={"username": "test", "password": "test"},
                fetch_details=True,
                prefilter_enabled=False,
                prefilter_threshold=0.45,
            )

            # Verify results
            assert saved == 1
            assert filtered == 0
            assert failed == 0

            # Verify job was saved to main table only
            mock_save_jobs.assert_called_once()
            mock_save_filtered.assert_not_called()

    @pytest.mark.asyncio
    async def test_prefilter_error_defaults_to_relevant(
        self, sample_raw_job, sample_job_listing
    ) -> None:
        """Test that prefilter errors default to treating job as relevant."""
        with (
            patch(
                "flows.ingest.fetch_job_details", new_callable=AsyncMock
            ) as mock_fetch,
            patch(
                "flows.ingest.parse_job_listing", new_callable=AsyncMock
            ) as mock_parse,
            patch(
                "flows.ingest.bulk_save_job_listings", new_callable=AsyncMock
            ) as mock_save_jobs,
            patch(
                "flows.ingest.bulk_save_filtered_jobs", new_callable=AsyncMock
            ) as mock_save_filtered,
            patch("flows.ingest.LLMPrefilter") as mock_prefilter_class,
        ):
            # Mock dependencies
            mock_fetch.return_value = {"detailed": "data"}
            mock_parse.return_value = sample_job_listing
            mock_save_jobs.return_value = 1
            mock_save_filtered.return_value = 0

            # Mock prefilter to raise an error
            mock_prefilter = MagicMock()
            mock_prefilter.assess = AsyncMock(side_effect=Exception("API error"))
            mock_prefilter_class.return_value = mock_prefilter

            # Run process_job_batch with prefiltering enabled
            saved, filtered, failed, _ = await process_job_batch(
                raw_jobs=[sample_raw_job],
                source_name="linkedin",
                credentials={"username": "test", "password": "test"},
                fetch_details=True,
                prefilter_enabled=True,
                prefilter_threshold=0.45,
            )

            # Verify results - job should be treated as relevant despite error
            assert saved == 1
            assert filtered == 0
            assert failed == 0

            # Verify job was saved to main table
            mock_save_jobs.assert_called_once()
            mock_save_filtered.assert_not_called()

    @pytest.mark.asyncio
    async def test_prefilter_data_stored_in_job(
        self, sample_raw_job, sample_job_listing
    ) -> None:
        """Test that prefilter results are stored in job's raw_payload."""
        with (
            patch(
                "flows.ingest.fetch_job_details", new_callable=AsyncMock
            ) as mock_fetch,
            patch(
                "flows.ingest.parse_job_listing", new_callable=AsyncMock
            ) as mock_parse,
            patch(
                "flows.ingest.bulk_save_job_listings", new_callable=AsyncMock
            ) as mock_save_jobs,
            patch(
                "flows.ingest.bulk_save_filtered_jobs", new_callable=AsyncMock
            ) as mock_save_filtered,
            patch("flows.ingest.LLMPrefilter") as mock_prefilter_class,
        ):
            # Mock dependencies
            mock_fetch.return_value = {"detailed": "data"}
            mock_parse.return_value = sample_job_listing
            mock_save_jobs.return_value = 1
            mock_save_filtered.return_value = 0

            # Mock prefilter response
            prefilter_response = PreFilterResponse(
                match_score=0.75,
                confidence=0.80,
                reasoning="Good technical match",
                elapsed_s=2.1,
            )

            mock_prefilter = MagicMock()
            mock_prefilter.assess = AsyncMock(return_value=prefilter_response)
            mock_prefilter_class.return_value = mock_prefilter

            # Run process_job_batch with prefiltering enabled
            _saved, _filtered, _failed, _ = await process_job_batch(
                raw_jobs=[sample_raw_job],
                source_name="linkedin",
                credentials={"username": "test", "password": "test"},
                fetch_details=True,
                prefilter_enabled=True,
                prefilter_threshold=0.45,
            )

            # Verify prefilter data was stored
            mock_save_jobs.assert_called_once()
            saved_jobs = mock_save_jobs.call_args[0][0]  # First argument (jobs list)

            assert len(saved_jobs) == 1
            job = saved_jobs[0]

            # Check that prefilter data is in raw_payload
            assert "prefilter" in job.raw_payload
            prefilter_data = job.raw_payload["prefilter"]

            assert prefilter_data["match_score"] == 0.75
            assert prefilter_data["confidence"] == 0.80
            assert prefilter_data["reasoning"] == "Good technical match"
            assert prefilter_data["threshold"] == 0.45

            # Check that reasoning is in ai_model_reasoning
            assert "[prefilter]" in job.ai_model_reasoning
            assert "Good technical match" in job.ai_model_reasoning
