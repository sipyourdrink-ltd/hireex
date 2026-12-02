# Testing HireEx Rebirth

This document outlines the testing strategy for the HireEx Rebirth project.

## Test Structure

The tests are organized into the following categories:

- **Unit Tests**: Test individual components in isolation
- **Integration Tests**: Test interactions between components
- **End-to-End Tests**: Test the complete workflow

## Running Tests

```bash
# Run all tests
pytest

# Run with coverage report
pytest --cov=rebirth

# Run specific test category
pytest tests/unit/
pytest tests/integration/

# Run specific test file
pytest tests/unit/test_json_extractor.py
```

## Test Database Setup

For integration tests that require a database, we use an in-memory SQLite database:

```python
# Example test setup with in-memory database
import pytest
import asyncio
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel

@pytest.fixture(scope="session")
def event_loop():
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()

@pytest.fixture(scope="session")
async def test_engine():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    
    yield engine
    
    async with engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.drop_all)
```

## Mocking External Services

Tests never call a real job board or LLM. Mock HTTP with ``respx``:

```python
# Example test with a mocked Remote OK API
import httpx
import respx

from core.sources.remote_rss.adapter import RemoteOKAdapter

@respx.mock
async def test_remoteok_search():
    respx.get("https://remoteok.com/remote-jobs.json").mock(
        return_value=httpx.Response(
            200,
            json=[{"legal": "..."}, {"id": 1, "position": "Python Dev"}],
        ),
    )
    adapter = RemoteOKAdapter()
    await adapter.initialize()
    results = await adapter.search_jobs("python", "remote")
    
    # Assertions
    assert len(results) == 1
    assert results[0]["role_title"] == "Python Dev"
```

## Test Data

Sample test data is available in `tests/data/`:

- `sample_job_listings.json`: Sample job listings for testing
- `sample_scores.json`: Sample scoring results for testing

## Continuous Integration

Tests are automatically run on GitHub Actions for each pull request and push to the main branch. The workflow is defined in `.github/workflows/test.yml`.

## Test Coverage Goals

- Unit tests: 80%+ coverage
- Integration tests: Key workflows covered
- End-to-end tests: Basic happy path scenarios

## Adding New Tests

When adding new features, follow these guidelines:

1. Add unit tests for all new functions and classes
2. Add integration tests for interactions between components
3. Update end-to-end tests if the workflow changes

## Manual Testing Checklist

For manual testing before releases:

1. Database initialization works correctly
2. Job ingestion from an enabled source works
3. Job scoring works with different LLM providers
4. CLI commands function as expected
5. Docker setup works properly 