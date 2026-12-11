# Pack threat model

Packs are public files with an Ed25519 signature. Treat the file as untrusted
until its structure and signature have been checked. Treat its publisher as
unknown until you have verified the key separately.

| Threat | Control | Regression test |
| --- | --- | --- |
| A field carries data expected by another subsystem, such as a prompt, shell fragment or private notes. | The wire models in `domain/packs/format.py` define the fields and bound types and text. The same models are used on export and import. Imported entries are source settings for registered adapters, not prompts or commands. | `test_pack_rejects_private_or_unknown_fields_before_writes`, `test_pack_exports_only_public_fields_and_keeps_local_key_private` |
| A board pointer directs Hireex to an arbitrary host. | A board slug must match an available adapter. A job pointer must match an approved adapter host and path. The adapter builds its request and normal source handling enforces refusal, robots and delay policies. Inspection and preview work locally. | `test_pack_counts_unhandled_host_without_adding_it`, `test_pack_jobs_observe_adapter_delay_and_never_request_foreign_host`, `test_pack_modules_do_not_import_http_clients`, `test_pack_round_trip_reaches_shipped_discovery` |
| A changed file, mismatched key or publisher impersonation causes an unexpected import. | Check the key fingerprint and signature before preview or import. Confirm the expected key ID for a write. Verify the first fingerprint through a separate trusted channel. | `test_pack_import_rejects_a_one_byte_change_without_writes`, `test_pack_confirm_requires_the_verified_publishers_key` |
| A truncated, duplicate-field or malformed file causes a partial import. | Bound the file before parsing and validate the whole document and signature before starting the settings transaction. | `test_pack_rejects_private_or_unknown_fields_before_writes`, `test_pack_stops_on_truncation_without_partial_writes` |
| Publishing discloses the list of boards and the publisher's focus. | Export only selected enabled board slugs, pack scope, date and public key. Review the output before distributing it. | `test_pack_exports_only_public_fields_and_keeps_local_key_private` |
| Downloading reveals which lists interest a subscriber. | The CLI works with local files. Downloading a public pack separately can disclose the subscriber's IP address and the requested scopes to the distribution host. | `test_pack_modules_do_not_import_http_clients`, `test_unused_pack_feature_adds_no_discovery_request` |

## Publisher keys

Record a trusted fingerprint before accepting the first pack. Use the same
publisher key for subsequent exports. The signature links the new file to the
same key while the fingerprint stays constant.

If the publisher rotates the key, verify the new fingerprint through the
same trusted channel and confirm it explicitly before importing again. If a
key is lost or compromised, stop confirming that key, announce its revocation
through the trusted channel and distribute a newly signed snapshot from a new
key. A previously downloaded file will still pass its old signature check, so
revocation depends on subscribers rejecting the old fingerprint.

## Removing an entry

The publisher exports a fresh signed snapshot with the entry omitted and
replaces the published file. Manual CLI imports add boards to source settings.
Remove a board in those settings if you added it by hand or through a manual
import.

URL subscriptions are experimental. A subscription update would compare a
fully verified new snapshot with the last accepted snapshot. It would drop
entries added by that subscription when they are absent from the new snapshot,
retaining manual entries and entries still supplied by another subscription.
A failed verification would leave the last accepted snapshot and settings in
place.
