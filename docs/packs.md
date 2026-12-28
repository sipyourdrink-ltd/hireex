# Share company board lists

A Hireex pack is a signed JSON file containing a list of public company board
slugs and their adapters. Its scope gives the region, role family and language.
Packs do not contain profiles, CVs, scores, notes, application status, API
keys or the publisher's private key.

Saved boards use each provider's default host. A board entry can omit
`region` or use `null`. Lever also accepts `"global"`. If a board would
require a different or unknown host, such as Lever EU, Hireex rejects the file
before importing any entries. An established subscription pauses and keeps its
previous imports. Ask the publisher for a pack without the affected boards.
The list's `scope.region` never selects a host. Individual job pointers use
the host in their verified URL.

Pausing a subscription leaves scheduled searches active. If you imported
regional boards with an earlier version, review the saved IDs in **Sources**
and disable the provider until you can verify those boards on its default host.

## Choose company sites in Hireex

On the last setup step, check **Review a company list after setup** to open
**Settings → Sources** when you finish. Leave it unchecked to continue as
usual. You can always open Sources later.

1. Choose a signed Hireex company JSON file (up to 1 MB). **Preview file**
   sends it to your Hireex server for verification. Use a server you trust.
   Files containing job pointers, unsigned drafts and raw CSV files cannot be
   imported here. A region describes the list and does not filter job results.
2. Check the displayed public key against the key obtained independently from
   the publisher. Select the boards you want, acknowledge the key check, and
   choose **Add boards**. Choose **Cancel** to discard the preview.
3. Review the saved boards and remaining slots under each provider. A source
   holds 20 boards across files. If any selection exceeds capacity, the entire
   import stops. Deselect boards to fit. Adding a board to a disabled provider
   requires separate consent to resume searches on its listed saved boards.
   Existing schedules apply. The file creates no schedule or subscription.
   If any listed source changed, preview the file again before importing.
4. To stop a source, switch it off in Sources. To remove a single board,
   edit the enabled source's list and save it. Import another file the same way.

## Export or import from the command line

From your Hireex installation, export selected enabled boards:

    uv run python -m domain.packs export --region eu --role-family engineering \
      --language en --select greenhouse:synthetic-labs --output boards.json

Repeat `--select adapter:slug` or `--adapter adapter` to narrow the export.
The output must be a new file. The first export creates a
[publisher key](#back-up-or-replace-the-publisher-key).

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

A confirmed import displays the verified key ID on standard error before it
opens the database. The result on standard output remains JSON. A matching
`--confirm` value can be used directly without a preview. Verify that ID with
the publisher through a trusted channel first.

Use `--user UUID` for export and confirmed import when the database contains
more than one user. Import merges valid new boards into the selected user's
regular source settings and enables the corresponding sources. It counts
invalid, already present and excess boards without replacing existing ones.
Discovery reads the imported boards under the usual source rules.

See the [pack threat model](packs-threat-model.md) for publisher key verification,
privacy and entry removal. URL subscriptions are experimental.

## Back up or replace the publisher key

The CLI stores the private signing key in `ed25519.key` under
`$XDG_STATE_HOME/hireex/packs` (default `~/.local/state/hireex/packs`).
If you pass `--state PATH` before `export`, the key is in `PATH` instead.
Use the same directory for each export. Keep an encrypted backup of the key
separate from published files. A database backup alone cannot restore it.

When moving to another machine, restore `ed25519.key` **before exporting**.
Use an empty state directory (`0700`) and a regular file (`0600`), both owned
by the account that runs the CLI. Export to a new local file. Check that
`publisher.public_key` matches the value in a trusted earlier pack before
sharing the file.

If you cannot recover the key or suspect compromise,
[revoke it](packs-threat-model.md#publisher-keys). Point `--state` at a new
empty directory to create a replacement on export. Sign all published packs
and the updated index with the new key. Announce the change through a trusted
channel so subscribers can verify the key before confirming it.

## Share individual job pointers

Use `--job POSTING_UUID` once per job to export only those job pointers. To
include enabled company boards in the same pack, select them with `--select`
or `--adapter`. An export with no job IDs or board filters includes all enabled
boards. A pointer carries the public posting URL, adapter, basic listing
metadata, observation dates and a content digest. The adapter has to recognize
the URL and its board. The digest can show that the observed content changed.

Inspect or preview a pack before confirming an import. A confirmed import
reads the selected jobs through the existing source adapters. A pointer whose
source is off is not requested; switch the source on in **Settings → Sources**
and import again. A subscription applies the same rule. Each URL must
match a posting returned by its origin. Hireex saves the origin's text and
attribution using its regular ingest rules and retains existing job notes and
status. The command counts refused and other failed reads. Source
refusals, robots rules, request limits and per-host delays still apply.
An absent posting, an unusable row, or a failed board request is inconclusive
and counts as a failed read. These results do not establish that the individual
job has expired. Ashby imports include only postings explicitly marked for
public listing; direct-link-only postings are not imported from its board.

## Subscribe to an index (experimental)

In **Settings → Sources → Pack subscription**, enter your publisher's HTTPS
index URL and the region and role-family labels to follow. Spell the labels
as the publisher does. Capitalization does not affect matching. A fresh
install has no subscription and makes no pack requests. The index and pack
hosts can see your IP address and which files you request.

Preview the publisher before the first import. Hireex verifies the signed
index and shows the publisher's Ed25519 public key. Compare it with the key
you obtained from the publisher through a trusted channel, then explicitly
confirm the import. Cancelling clears the preview. Scheduled updates wait
until the first import has been confirmed and the key pinned.

After the first import, use **Update now** or set an interval in hours. A
changed key, invalid signature or mismatched pack pauses an established
subscription before import. If a host cannot be reached, the last successful
update remains visible. To follow a replacement key, remove the subscription,
configure it again and confirm the new key after verifying it independently.

Each verified update replaces the list of boards supplied by the subscription.
Boards present before subscription remain in Settings. Use the switch in
**Sources** to enable a disabled provider. Importing boards leaves its switch
off. Removing a subscription stops updates and offers to keep its imports.
If you choose to remove them, boards added by the subscription are removed
from Settings. Providers still managed by an older subscription that enabled
them return to their previous state. Jobs collected only by the subscription
without a status or notes are moved to your Archive.

An index is a signed JSON object with `format` set to `hireex-pack-index/0`,
the same `publisher` object as a pack, and `packs`, an array of entries. Each
entry has `scope`, `created`, `url`, `size` in bytes, and lowercase `sha256`
of the exact bytes served at `url`. The index and the packs use the same
signing key. Add the hex signature as `signature` after signing the canonical
JSON of the other fields using the same serialization as packs. Serve the
documents over public HTTPS on port 443 without redirects or compression.
