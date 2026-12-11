# Share company board lists

A Hireex pack is a signed JSON file containing a list of public company board
slugs and their adapters. Its scope gives the region, role family and language.
Packs do not contain profiles, CVs, scores, notes, application status, API
keys or the publisher's private key.

From your Hireex installation, export selected enabled boards:

    uv run python -m domain.packs export --region eu --role-family engineering \
      --language en --select greenhouse:synthetic-labs --output boards.json

Repeat `--select adapter:slug` or `--adapter adapter` to narrow the export.
The output must be a new file. The first export creates a key protected by
local file permissions under the Hireex state directory. To specify another
owner-only directory, pass `--state PATH` before the command.

Inspect the downloaded file or preview its import:

    uv run python -m domain.packs inspect boards.json
    uv run python -m domain.packs import boards.json

These commands verify the signature and show the key ID, scope and entry
counts before any settings change. Compare the key ID with one you received
from the publisher through a trusted channel. The signature establishes that
the file is intact and signed by the holder of that key. Confirm who controls
the key independently.

Add the selected boards to your source settings with the key ID from the
preview:

    uv run python -m domain.packs import boards.json --confirm PUBLISHER_KEY_ID

Use `--user UUID` for export and confirmed import when the database contains
more than one user. Import merges valid new boards into the selected user's
regular source settings and enables the corresponding sources. It counts
invalid, already present and excess boards without replacing existing ones.
Discovery reads the imported boards under the usual source rules.

See the [pack threat model](packs-threat-model.md) for publisher key verification,
privacy and entry removal. URL subscriptions are experimental.

## Share individual job pointers

Use `--job POSTING_UUID` once per job to export only those job pointers. To
include enabled company boards in the same pack, select them with `--select`
or `--adapter`. An export with no job IDs or board filters includes all enabled
boards. A pointer carries the public posting URL, adapter, basic listing
metadata, observation dates and a content digest. The adapter has to recognize
the URL and its board. The digest can show that the observed content changed.

Inspect or preview a pack before confirming an import. A confirmed import
reads the selected jobs through the existing source adapters. Each URL must
match a posting returned by its origin. Hireex saves the origin's text and
attribution using its regular ingest rules and retains existing job notes and
status. The command counts refused, expired and other failed reads. Source
refusals, robots rules, request limits and per-host delays still apply.
A partial result or an absent posting in a rolling feed may be inconclusive.
