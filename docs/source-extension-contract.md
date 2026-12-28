# Optional sources and admission contract

Tracks issue #26. Reviewed 9 December 2026.

## Working extension surface

The [registry](../domain/sources/registry.py) is the source of adapter metadata,
default flags and request shape. Settings, onboarding, manual ingest and the
discovery engine use that same registered identity. A source starts disabled.
An unavailable registered source reports its reason without making a request.

`GET /api/sources` includes additive `board_kind: none | slug | feed` metadata,
alongside the existing `slug_pattern`. Slug sources take explicitly entered
employer board tokens; feed sources take explicitly entered URLs; bare sources
take one canonical request. No path enumerates employer boards. Settings retain
every registered board list and a partial patch changes only the submitted
lists. An explicit empty list clears that source; omitted lists are preserved.

Trusted application code can still call `register_adapter` for an adapter it
owns. Optional bundled source modules use the separate admission boundary below.
Saving settings never accepts Python, a package name or a git URL for execution.

## Admitted public source: Jobicy

The bundled [Jobicy adapter](../domain/sources/jobicy.py) uses the keyless public
`GET https://jobicy.com/api/jobs` contract. It is off by default and needs no
API key. Jobicy permits internal applications and AI products to use its public
listings with attribution and the returned Jobicy URL. The adapter preserves
both. It never reads or attaches Commercial credentials, sends a profile/CV, or
turns user preferences into an upstream query.

The public feed covers seven days with a three-hour publication delay. Cursor
pagination remains on the canonical endpoint, is sequential and bounded by the
run's page/request/response limits, and de-duplicates IDs. Unknown optional
fields stay unknown. Descriptions pass through the existing HTML-to-text ingest
boundary. The feed describes remote jobs, so its source-level work mode is
remote. Missing or aged-out entries never mark stored jobs closed.

Sources: [Jobicy API and fair use](https://github.com/Jobicy/remote-jobs-api),
[official OpenAPI contract](https://jobicy.com/api/openapi.json).

### Cadence and outcomes

A new synchronization pass starts at most once per hour per Hireex database,
across users, API instances and workers. During minute 00 of each UTC hour,
Hireex defers the start to minute 01 without using the hourly slot. A later
retry deadline still applies. An atomic PostgreSQL claim commits
**before** the first HTTP request. Cursor pages are part of that same pass.
`Retry-After` on 429/503 can extend the durable deadline. A crashed or failed
attempt retains its deadline; restarting a service does not reset it.

An early manual or scheduled attempt returns an explicit `refresh deferred
until ...` source failure with zero network requests. It is not reported as an
empty successful feed. This first implementation defers repeated requests; it
does not distribute another user's previously collected result as a new fetch.
Once the deadline expires, the next pass can claim the source again.

Robots refusals and HTTP 401/403/429 remain refusals. Empty JSON success, partial
results, malformed data and pagination limits remain distinguishable. A failure
after valid rows preserves those rows and reports the failure alongside them.
No alternate host, identity or scraping route is attempted. Missing durable
cadence storage fails closed before network access.

Migration `0016_source_sync` stores only a source identifier and timestamp,
without user content. Apply application migrations before enabling this feed.

## Bundled admission, versions and integrity

[admission.py](../domain/sources/admission.py) is the reviewed allowlist. Each
record names the module, internal adapter version, exact SHA-256, provenance,
adapter license, upstream data terms and capabilities. These adapter versions
are internal compatibility versions, not invented upstream release tags.

The registry does not scan or import arbitrary files in `domain/sources/`.
It reads the named regular file, verifies its digest, and executes those exact
verified bytes. A symlink, changed content, unexpected registration or enabled
default fails admission. On initial failure the source is visible as unavailable;
an already registered working entry is preserved. Other sources keep working.

This is admission of code shipped in the application release. It is **not** a
one-click package installer, remote download service or arbitrary plugin loader.

### Update and rollback procedure

1. Review the adapter change and upstream contract. Update its synthetic tests,
   internal version and SHA-256 in `admission.py` together. Keep the provenance,
   license, data terms and capability record accurate. The admission test
   verifies the checked-in bytes; changing only a file cannot silently admit it.
2. Run the source, admission, cadence, settings and ingest/discovery suites.
   Publish/deploy the reviewed application through its existing immutable-image
   release path. Explicit user enablement remains separate from release updates.
3. If release verification fails, keep or restore the previous verified image
   digest using the existing deployment rollback mechanism. Preserve user
   settings and `source_sync_state`; an update or rollback must not reset a quota.
   The cadence migration is additive, so the prior application can ignore it.

A future executable installer is separate work: it would need named immutable
artifacts, content hashes, provenance/licenses, visible capabilities, explicit
confirmation, staged verification and durable rollback. No such external
package artifact is admitted here, and arbitrary git/package input is rejected
by the absence of any execution surface for it.

## Other source candidates

Remotive is not admitted in this release. Its public contract requires credit
and a returned source link, recommends at most four fetches daily, and limits
third-party syndication and signup-gated listing display. Evaluate the actual
product flow against those terms before adding an adapter.

Source: [Remotive API documentation](https://github.com/remotive-com/remote-jobs-api/blob/main/README.md).

## Permitted LinkedIn path

LinkedIn is explicitly listed as unavailable and remains disabled. No scraper,
jobs-guest request, session/cookie reuse or access-control bypass is installed.
Its documented Job Posting API serves authorized publishing by employers and
ATS partners; Apply Connect does not itself authorize arbitrary candidate-side
job-inventory reads.

To admit a future official connector, the operator must supply an approved
read-capable API product, the permitted read endpoint and scopes, the applicable
data-use terms, and an enabled test application/resource. Implement only that
granted contract, with synthetic refusal and authorization-boundary tests before
enabling its factory. No such read authorization was provided for this change.

Sources: [LinkedIn Job Posting API](https://learn.microsoft.com/en-us/linkedin/talent/job-postings/api/overview),
[LinkedIn Talent Solutions](https://learn.microsoft.com/en-us/linkedin/talent/).

## Acceptance evidence

The executable checks use synthetic HTTP responses and disposable PostgreSQL:

- `tests/test_jobicy.py`: canonical request, pagination limits, duplicates,
  attribution, optional fields, no credentials, malformed/empty/partial data,
  robots/refusals, retry deadlines and restart-independent policy injection.
- `tests/test_source_admission.py`: named hash/version/provenance, unknown files
  not imported, mismatched/symlinked modules refused, working entries preserved,
  LinkedIn unavailable without an admitted read contract.
- `tests/test_source_sync.py`: one winner across concurrent claims, actual DB
  reconnect, application-role access, committed-before-HTTP claims and retained
  cadence after failures.
- `tests/test_settings.py`, `tests/test_discovery.py`, `tests/test_ingest_route.py`:
  registered board persistence, partial-patch preservation, metadata, executable
  source selection, and shared manual/discovery cadence without live API calls.
