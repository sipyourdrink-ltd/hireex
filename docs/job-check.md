# Check one vacancy before sharing it

Two boards advertise a worldwide remote role. They use one feed. The employer says US only.
The board count does not determine the hiring region.

## Reproduce the example without a model

From an installed source checkout, run

    python -m domain.job_card docs/examples/job-check.json --at 2026-12-10T12:00:00Z
    python -m domain.job_card docs/examples/job-check.json --at 2026-12-10T12:00:00Z --text

The first command prints JSON. The second prints a short version with sources.
At this historical date the region is US, the two worldwide entries share one
origin, and the disagreement remains visible. Replay at 2026-12-13T00:00:00Z
to see the expired state. Neither example contacts an employer. The text card labels
each dated quote and distinguishes the last source check from the time you evaluated
the file.

## Look up one public claim

The JSON card gives the job a `fingerprint` and each source statement a
`claim_fingerprint`. To revisit the employer's hiring-region claim in the example, run

    python -m domain.job_card docs/examples/job-check.json --at 2026-12-10T12:00:00Z --claim claim_99a6cead2daeeb6b14ac4f3836855a0615a8efe8a43807e19ebe50c7253b6eff

For MCP, add the same `claim_fingerprint` to the existing `check_job` arguments.
The response includes matching dated quotes, the most recent observation of that
statement, and the resolved value and conflicting current values for its field.
At expiry the historical quote remains visible. A missing or other job's claim
returns `recognized: false` with no source records.

The identifier binds the normalized public job URL, field, source, source kind,
lineage, value and literal quote. Observing the same statement again preserves its
identifier. A different statement or job gets a different identifier.

## Use the installed Hireex plugin in Claude Code

> Pass the contents of docs/examples/job-check.json as the arguments to
> check_job. Keep the check offline. Show the last observation, the underlying
> sources and any disagreement. Ask one question. Leave missing facts unknown.

The tool evaluates at the current time, so this fictional vacancy will go stale.
The plugin must be installed and running. For a saved job, pass its posting_id
instead of canonical_url. That path uses the owner's open or bookmarked jobs and excludes
blocked and archived entries. A listing is an observation, not confirmation of
hiring eligibility. No ranking, change of application state or message follows.

## Supply a different role

Use public vacancy excerpts only. Review every source, date and attribution.
The tool compares supplied facts. It cannot authenticate a quote. It accepts
up to 32 observations with a field, literal value, excerpt, HTTPS source, kind,
timestamp and optional lifetime. A syndicated copy needs its originating link.
Use employer only for the canonical posting. Submit an explicit open or closed
status label. A failed request is not evidence of closure. Expired, future and
superseded observations remain in the audit output for inspection.

Public facts and private preferences belong in separate files. Never paste a
CV, a candidate identifier, an access link or personal notes. Check the result
before sharing. It includes excerpts exactly as supplied. Only recognized job
identity parameters survive in a URL. This local evidence report includes quotes
and is distinct from the public catalog snapshot accepted by the web viewer.


The job drawer’s Evidence tab uses the same resolver as the local tool. Expand a
field to read its source quotes, dates, and current or expired status. Ingestion
keeps each owner's observations before merging duplicate postings. When a mirror
explicitly links to a recognized employer board, both listings share its job
identity. Ordinary office locations stay unconfirmed as hiring regions.

Some ATS feeds publish pay and work mode in structured fields. A source marked
`Structured posting fields` displays the adapter’s values. A single salary bound
keeps its direction, and an omitted pay period stays unknown.
