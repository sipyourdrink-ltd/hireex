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

A removal is applied to the public search on hireex.ai first and ships to
installations in the next release. An installation with the entry:

- does not request that board;
- does not show, export or score its stored postings, including a copy on another
  board that names the removed board as the original;
- does not accept them again from a pasted file, a company pack or another source.

Rows from Jobicy, Remote OK and Airtable carry only a company name. An entry
matches them when the name corresponds to the board ID.

People keep their own records. A personal data export still names the job and the
employer next to what the person did with it, without the link, the source credit
or the posting's details.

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

A malformed entry stops Hireex from reading postings until it is corrected.

This setting covers the jobs stored by the installation. It does not reach the job
search page at `/find` or the assistant's public search: those run in the visitor's
browser or on the person's own computer and check five fixed employers. They follow
the list shipped with the release, so update Hireex to change them.

Hiding does not delete. To delete the stored postings of removed employers, run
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
deleted. It locks those tables briefly. It is safe to run again. If it cannot
read every table, it deletes nothing and reports an error.
