# Job sources and extensions

Hireex uses one source registry in `domain/sources/registry.py`, shared by the application, discovery, ingestion and MCP setup. There is no Prefect runtime: the application scheduler and worker use PostgreSQL state, with Redis available for application services.

All sources are **off by default**. Users choose sources and boards explicitly. Public postings retain attribution and original-site links.

## Built-in adapters

Greenhouse, Lever, Ashby, RemoteOK, SmartRecruiters, Workable, Rippling and Airtable. Airtable accepts pasted shared-view CSV or keyed REST access; anonymous browser extraction is not used where the site's robots policy disallows it.

## Add a source

Create `domain/sources/<name>.py` with a module-level `SOURCES` iterable of `AdapterEntry` values. The registry discovers non-built-in modules lazily, validates their metadata and never lets a plugin silently replace a built-in.

An adapter implements:

```python
class ExampleAdapter:
    source = "example"

    def __init__(self, runtime: SourceRuntime) -> None:
        self.runtime = runtime

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]:
        if not await self.runtime.robots.allows(request.feed, self.source):
            raise SourceRefused("robots policy disallows this source")
        response = await self.runtime.fetcher.get(request.feed)
        require_ok(response)
        for item in load_json(response)["postings"]:
            yield RawPosting(
                source=self.source,
                source_job_id=identifier_field(item, "id"),
                url=web_url(item["url"]),
                title=text_field(item, "title"),
                company=text_field(item, "company"),
                description=text_field(item, "description"),
                attribution="Example public jobs feed",
                collected_at=self.runtime.clock(),
            )
```

Use the actual existing helpers for the selected source shape; the example is intentionally a skeleton, not a complete payload parser. Do not invent missing posting fields, fetch at import/construction time, follow redirects, bypass an access control or replay a refusal through another host or identity.

`AdapterEntry` declares the source name, label, description, optional base URL, board kind and lazy factory. Use `feed_boards=True` for URL feeds or a validated `slug_pattern` for employer boards. An unavailable adapter has `factory=None` and a concrete `unavailable_reason`; it remains visibly disabled rather than pretending to work.

## Settings and execution

The settings model derives enable flags and board storage from registered adapters. Registered slug, bare-feed and URL-feed sources become real `FetchRequest`s through the shared builder in `app/services/discovery.py`; the ingest route uses the same builder. There is no second per-source dispatch table to update.

Use the existing request budget, per-host politeness, size and timeout controls. Every request, including robots checks, counts against the run budget. A source failure is itemized and does not roll back successful sources.

## Optional plugins and installation trust

A plugin is Python code executed with the user's permissions. The current drop-in mechanism is for reviewed, locally installed source modules; it is not an arbitrary one-click package installer. A future install button needs a named allowlist, immutable version/hash, provenance and permission disclosure, explicit confirmation, rollback and tests. Do not turn a source name into an arbitrary git or shell install.

## Verification

Use synthetic fixtures and fake transport, never real CVs or paid provider calls. Cover registry metadata, disabled defaults, board validation, actual request dispatch, malformed payloads, robots refusal, per-source failure isolation and deduplication. Relevant suites are `tests/test_sources*.py`, `tests/test_settings.py`, `tests/test_discovery.py` and `tests/test_ingest_route.py`.

Run:

```sh
uv run --frozen ruff check app domain tests scripts
uv run --frozen mypy app domain
uv run --frozen pytest -q tests/test_sources.py tests/test_settings.py tests/test_discovery.py tests/test_ingest_route.py
```
