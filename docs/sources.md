# Job sources and extensions

Hireex uses one source registry in `domain/sources/registry.py`, shared by the application, discovery, ingestion and MCP setup. There is no Prefect runtime: the application scheduler and worker use PostgreSQL state, with Redis available for application services.

All sources are **off by default**. Users choose sources and boards explicitly. Public postings retain attribution and original-site links.

## Built-in adapters

Greenhouse, Lever, Ashby, RemoteOK, SmartRecruiters, Workable, Rippling and Airtable.

Jobicy is a separately admitted bundled adapter, also off by default. It needs no key and uses a shared refresh deadline across the installation. LinkedIn is registered as unavailable until an approved read API integration is supplied.

### Airtable

Paste a CSV you have permission to use. Hireex parses the CSV locally without
contacting Airtable. For live import, paste your own shared view URL and
configure `AIRTABLE_API_KEY` with read access to the base. A public link
alone does not grant API access or redistribution rights.

Scheduled discovery uses the views saved in your own source settings.
Enabling Airtable with no saved URL sends no Airtable requests, even when
the operator has configured a view for direct adapter use. There is no
bundled table. New postings retain the source label without a view ID.

## Add a source

Trusted application code can explicitly call `register_adapter` with an `AdapterEntry`. For a bundled optional adapter, create a named module with a module-level `SOURCES` iterable and add its reviewed version, exact SHA-256, provenance, license, data terms and capabilities to `domain/sources/admission.py`. Follow the [source admission contract](source-extension-contract.md), including its update and rollback procedure.

The registry imports only admitted modules after verifying their exact bytes. It does not scan arbitrary files in `domain/sources/`, and copying a Python file into that directory does not install it. Failed admission leaves a visible unavailable source and does not replace a working registration.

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

A plugin is Python code executed with the application's permissions. Current optional adapters ship inside a reviewed application release and are checked against its named allowlist. Source settings accept source identifiers and board values; they do not accept executable packages, Python or git URLs. There is no remote package installer. A future installer needs a separately reviewed artifact, explicit confirmation, staged verification and durable rollback.

## Verification

Use synthetic fixtures and fake transport, never real CVs or paid provider calls. Cover registry metadata, disabled defaults, board validation, actual request dispatch, malformed payloads, robots refusal, per-source failure isolation and deduplication. Relevant suites are `tests/test_sources*.py`, `tests/test_settings.py`, `tests/test_discovery.py` and `tests/test_ingest_route.py`.

Run:

```sh
uv run --frozen ruff check app domain tests scripts
uv run --frozen mypy app domain
uv run --frozen pytest -q tests/test_sources.py tests/test_settings.py tests/test_discovery.py tests/test_ingest_route.py
```
