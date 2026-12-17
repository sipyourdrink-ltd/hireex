# Testing HireEx

This document outlines the testing strategy for the HireEx project.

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
pytest --cov

# Run specific test category
pytest tests/unit/
pytest tests/integration/

# Run specific test file
pytest tests/unit/test_json_extractor.py
```

## Test services

Every test run uses throwaway Redis and Postgres containers on
non-default ports, never the host's own services: a Redis on
`127.0.0.1:6379` or a Postgres on `127.0.0.1:5432` may be shared with
other services, and the suite writes counters, cache entries and rows
(the e2e suite also creates and drops databases).

Without configuration the app points at exactly those host services
(`REDIS_URL` defaults to `redis://localhost:6379`, `HIREEX_DATABASE__URL`
to `...@localhost:5432/hireex`). `tests/conftest.py` therefore stops the
run before collection when `REDIS_URL`, `HIREEX_REDIS__URL`,
`HIREEX_DATABASE__URL`, `HIREEX_DATABASE__MAINTENANCE_URL`,
`HIREEX_TEST_DB_DSN`, `HIREEX_DB_ADMIN_URL` or `HIREEX_DB_HOST`/`_PORT`
(or a code default) resolves to `localhost` / `127.0.0.1` / `::1` on port
6379 (Redis) or 5432 (Postgres).

Start throwaway services and point the run at them:

```bash
docker run --rm -d --name hx-test-redis -p 127.0.0.1:56379:6379 redis:7-alpine
docker run --rm -d --tmpfs /var/lib/postgresql/data --name hx-test-pg -e POSTGRES_PASSWORD=test -e POSTGRES_DB=hireex_test \
  -p 127.0.0.1:55432:5432 pgvector/pgvector:pg15
export REDIS_URL=redis://127.0.0.1:56379/0
export HIREEX_DATABASE__URL=postgresql+asyncpg://postgres:test@127.0.0.1:55432/hireex_test
uv run alembic upgrade head
uv run pytest
docker rm -fv hx-test-redis hx-test-pg
```

Tests that use fakeredis or mocks need no Redis server; the app's Redis
helpers fail open when nothing listens on `REDIS_URL`.

Opt-ins, only when the default-port service is itself a throwaway (the
CI `python` job's service containers): `HIREEX_TEST_ALLOW_HOST_REDIS=1`
and `HIREEX_TEST_ALLOW_HOST_POSTGRES=1`.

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