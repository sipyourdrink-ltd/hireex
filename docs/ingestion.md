# Collecting jobs in Hireex

[Русский](ru/ingestion.md) · [First search](getting-started.md) · [Source adapters](sources.md)

On a fresh installation all job sources are off. In **Settings → Sources**,
enable one source, save any required board IDs and run **Search**. Collection
works without a model. Keep Auto off until you have checked the first result.

This guide covers the current source tree. The [Lite image](../Dockerfile)
runs `app/`, `domain/` and `mcp/`. The older `api/`, `core/` and `flows/`
trees remain in the repository outside that image.

## Choose a source

`GET /api/sources` lists the [registered adapters](../domain/sources/registry.py),
availability, enable flags and board types. An available adapter can still
lack required settings or encounter a refusal.

| Source | What to supply |
|---|---|
| Greenhouse, Lever, Workable, Rippling | The board ID published by the employer. Hireex does not guess or enumerate IDs. |
| Ashby, SmartRecruiters | Unavailable: their `robots.txt` refuses automated reading. |
| RemoteOK, Jobicy | No board ID. Jobicy shares a refresh limit across the installation, at most one new sync per hour. |
| Airtable | A pasted CSV, parsed on your Hireex server without contacting Airtable. Live shared views are unavailable: `robots.txt` refuses them. |
| LinkedIn | Unavailable in this build. |

`GET /api/settings` reads your choices. `PUT /api/settings` updates
`sources` and `source_boards`. Each provider accepts up to 20 boards.
If a submitted `source_board_baseline` is stale, reload and review the
lists after HTTP 409. [Settings API](../app/routes/settings.py)

## Optional company lists

The two file workflows below were added after `v0.4.0`. This build ships
no directory of real employers.

- **Unsigned local catalog.** The browser reads your
  [`hireex.local-registry.v1` file](../web/lib/local-registry.ts). Only
  compatible `candidate` rows can add boards to a draft. Save sends the
  edited ID lists and their previous values to your installation. Source
  switches stay unchanged. Existing schedules can use the saved boards.
- **Signed company file.** Preview sends the whole file to your installation
  for verification. Check the publisher key independently before confirming
  selected boards. A signature alone grants no permission to collect or
  redistribute data. See [packs and subscriptions](packs.md).

The [demo catalog](../web/components/local-registry.tsx) shows four fictional
examples for browsing only. The [demo seed](../deploy/demo-seed/jobs.json)
contains 100 fictional postings across 68 countries. Open Jobs to see 20 at a
time. Reload or choose **Shuffle examples** for another mix. Opening a job or
turning a page keeps the order. Search and explicit sorts take precedence.
Demo mode blocks collection. The examples never enter a live search.
The examples do not verify live source access or deployment.

## Run and read the result

- `POST /api/ingest/run` collects directly from enabled sources using your
  saved boards. The limit is 60 HTTP requests, including robots checks and
  pagination. A missing required board yields `no board configured`.
- `POST /api/ingest/airtable-csv` accepts a `csv` field containing CSV text.
  An Airtable shared view URL is refused because live reading is unavailable.
- For a tracked [discovery run](../app/routes/discovery.py),
  `POST /api/discovery/runs` creates the run and
  `POST /api/discovery/runs/{run_id}/execute` executes one bounded step.
  Discovery and direct collection use the same [request builder](../app/services/discovery.py).

The [ingest response](../app/routes/ingest.py) reports `requests_made`,
raw counts by source in `by_source`, and `failures`. Check the reason and
`refused` flag even when the request succeeds. HTTP 401, 403, 429 or a
robots.txt exclusion stops that source for the rest of the run. After 401, 403
or 429 the source also [rests across runs](sources.md#refusals-closed-postings-and-removals).
Other sources can still contribute results. Requests identify themselves with
`https://hireex.ai/employers/` as the contact; operators can set
`HIREEX_CONTACT` to their own email address or HTTP(S) URL.
[Request policy](../domain/sources/base.py)

## What gets stored

[IngestService](../app/services/ingest.py) normalizes each posting and
upserts it into the shared `job_postings` table. Keep `attribution` and the
posting `url` together. Credit Remote OK and Jobicy and link back to their
posting pages.
[Your scores, actions and notes](multi-tenancy.md) are separate.

The [`dedup_key`](../domain/jobs.py) uses the source and its job ID. When
there is no ID it uses source, company, title, location and work type.
`accepted` counts distinct valid keys in this batch, including existing
postings. `exact_duplicates` counts repeats within the batch. `invalid`
counts rows rejected during normalization. `linked` counts semantic matches
when a matcher is supplied. The direct route supplies none.
