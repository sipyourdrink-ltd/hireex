# Requests from employers and job boards

An employer or a job board can ask Hireex to correct information about it or to
leave its postings out.

## How to ask

Write to hey@sipyourdrink.ltd, the address on
[hireex.ai/privacy](https://hireex.ai/privacy), or see
[hireex.ai/employers](https://hireex.ai/employers/). Include:

- the employer or board name;
- the job board address, for example `https://job-boards.greenhouse.io/example`;
- what is wrong, or that the postings should be left out;
- how you are connected to the employer or board.

## What is checked

The maintainer checks that the request comes from the employer or board it names,
for example from an email address on its domain, and that the board address
belongs to it. A correction of a posting's text is normally made on the job board
itself, which Hireex reads.

## What a removal does

A removal is an entry in
[`domain/sources/removed.json`](../domain/sources/removed.json):

```json
[{"source": "greenhouse", "slug": "example", "since": "2027-01-15"}]
```

For a Greenhouse board, the same slug also goes into the `removed` list in
[`web/public/find/engine.js`](../web/public/find/engine.js), which the job search
page and the assistant's public search read. A test fails when the two differ.

If the employer is one of the five Greenhouse boards in the public search,
we remove it from that search first. The entry ships in the next release.

A Lite installation with the entry skips the named board and hides matching
postings from job results, posting exports and scoring. It filters new imports,
including copies with a recognizable original board link. For Jobicy, Remote OK
and Airtable, employer matching uses the company name and any recognizable
board link. Copies with a different name and no recognizable link can be missed.

The older multi-container setup filters new imports and skips excluded listings
during URL verification. It can still display stored rows. The following storage,
export and purge instructions apply to Lite.

For a request from an entire feed, use `jobicy:*` or `remoteok:*` (the same
source and a literal `"*"` slug in the shipped list). These are the only two
whole-feed entries. They block requests, including robots checks, and cover
stored and imported jobs from that source even when the URL points elsewhere.
An employer entry such as `jobicy:example` still matches by company name.

Feed exclusions also cover copies with a matching listing or original link.
The recognized hosts and paths are `jobicy.com/jobs/<id>`, `jobicy.com/api/jobs`,
`remoteok.com/remote-jobs/<id>`, `remoteok.com/jobs/<id>`, `remoteok.com/api`
and `remoteok.com/remote-jobs.json`. New imports retain only the feed key for
a mirror's original link in the shared board index. Older copies whose only
feed link was discarded on import cannot be identified from that index.

A personal export keeps the job title, employer and source ID. It omits the
posting link, attribution text and listing observations. Separate records such
as scores, notes and evidence can still contain details about the job.

## What cannot be reached

- Self-hosted installations until their operator updates.
- Exports, backups, mail already sent and other copies outside the database.
- Text that users wrote or copied into their own notes elsewhere.

## For operators

To remove a board before updating, set `HIREEX_REMOVED_BOARDS` to
`source:slug` pairs separated by commas or spaces, and restart:

```sh
HIREEX_REMOVED_BOARDS="greenhouse:example, lever:example"
```

To exclude both whole feeds as well, use
`HIREEX_REMOVED_BOARDS="greenhouse:example, lever:example, jobicy:*, remoteok:*"`.
Restart every collector and reader with the same setting. The purge command
must run with those entries too. A feed exclusion alone leaves other boards'
listings for the same company in place unless they link to that feed.

A malformed entry stops Hireex from reading postings until it is corrected.

This setting covers the jobs stored by the installation. It does not reach the job
search page at `/find` or the assistant's public search: those run in the visitor's
browser or on the person's own computer and check five fixed employers. They follow
the list shipped with the release, so update Hireex to change them.

Hiding does not delete. To delete the stored postings of removed employers and feeds, run
the purge command with the database owner's connection:

```sh
python -m app.purge_removed
```

In the Lite container:

```sh
docker exec -e HIREEX_DATABASE__MAINTENANCE_URL='postgresql+asyncpg://postgres@/hireex?host=/tmp' \
  hireex /app/.venv/bin/python -m app.purge_removed
```

It deletes the postings in every workspace, together with the scores, actions,
notes and notifications attached to them, and prints how many rows of each it
deleted. The purge can wait up to 30 seconds for each table lock. It holds the
locks until the transaction ends. It is safe to run again. If it cannot
read every table, it deletes nothing and reports an error.
