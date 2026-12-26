# Job sources and extensions

Hireex uses one source registry in `domain/sources/registry.py`, shared by the application, discovery, ingestion and MCP setup. There is no Prefect runtime: the application scheduler and worker use PostgreSQL state, with Redis available for application services.

All sources are **off by default**. Users choose sources and boards explicitly. Public postings retain attribution and original-site links.

## Built-in adapters

Greenhouse, Lever, RemoteOK, Workable and Rippling read live feeds. Airtable
reads pasted CSV. Three reads are listed but unavailable, with the reason shown in
`GET /api/sources` and in the app:

- Ashby: its `robots.txt` refuses automated reading of the job API.
- SmartRecruiters: the same.
- Airtable live shared views: `robots.txt` refuses it. Paste a CSV export.

Hireex does not work around a `robots.txt` exclusion.

Jobicy is a separately admitted bundled adapter, also off by default. It needs no key and uses a shared refresh deadline across the installation. LinkedIn is registered as unavailable until an approved read API integration is supplied.

### Airtable

To try saving a job without a live feed, use a fresh local workspace. Leave Auto
and all sources off. This fictional example will stay in your workspace.

1. When **Set up your search** appears, open **Settings → Sources** from the sidebar.
   Under **Airtable shared view**, paste this single row without a header.

   ```csv
   5/12/2026,Engineering,Sample Platform Engineer,Example Robotics,Tools,https://robotics.example/jobs/platform/
   ```

2. Choose **Import from Airtable**. Check that one job was collected.
3. Open **Jobs**, search for `Platform`, open **Sample Platform Engineer**, and choose **Save**.
4. Press **Escape**, select **Saved**, and reload. The same job should still appear.

Paste a CSV you have permission to use. Hireex parses the CSV locally without
contacting Airtable. Live import of a shared view is unavailable. There is no
bundled table.

## Credit and links

Job cards link the named source to the posting. Exports and tools can carry a
plain URL or omit a withheld link. Remote OK requires a followed link back.
Jobicy requires clear credit with a direct link. Keep the credit and link if
you use a listing elsewhere. Check the publisher's terms before you share,
republish or send a description to a model provider. Access to a public feed
does not by itself grant permission for those uses.

## Refusals, closed postings and removals

- After a 401, 403 or 429, Lite uses the source's `Retry-After` value or waits
  one hour after 429 and one day after 401 or 403. The general wait is capped
  at seven days. Jobicy can impose a longer delay after 429 or 503.
- When Jobicy is enabled, a permitted refresh checks up to 100 stored public
  Jobicy IDs before reading the feed. The oldest checks go first. Larger
  collections take several refreshes. A confirmed closure or elapsed expiry
  removes the posting from active results. Your history can still contain
  the job and your notes. An unknown result preserves the previous state
  until the next check. A confirmed closure needs an active result to reopen. Leaving the seven-day feed does not prove closure.
  Check the original before acting.
- Employers and boards can ask to be left out. See
  [requests from employers and job boards](employer-requests.md).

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

Use the existing request budget, per-host politeness, size and timeout controls. Every request, including robots checks, counts against the run budget. A source failure is itemized and does not roll back successful sources. Every request identifies itself as `Hireex/<version> (+https://hireex.ai/employers/)`; an operator sets `HIREEX_CONTACT` to their own email address or URL.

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
