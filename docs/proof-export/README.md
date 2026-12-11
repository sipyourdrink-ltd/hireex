# Share selected proof for one role

Run the local CLI from a Hireex checkout with its Python dependencies installed. It accepts a small JSON record you curate for this recipient. It never reads your Hireex account archive, CV, saved profile or job database. All commands run offline. You can also keep using your ordinary CV and send it manually.

## Preview and export

Try the mixed English, French and Hebrew synthetic source first. It includes two types of evidence, a private note and one compensation question. Run the commands in a private working directory, adjusting the path to the fixture if necessary.

```sh
umask 077
SOURCE=docs/proof-export/source.example.json
proof() { uv run --offline --frozen python -m domain.proof_export --profile sample-a "$@"; }

proof preview "$SOURCE" --recipient reviewer@example.invalid \
  --purpose "Pre-interview role review" --expires 2099-01-01T00:00:00Z \
  --field work-location --field work-sample --field attestation --field budget --ask budget
```

The preview writes the exact bytes of each available representation to your terminal, with labeled boundaries. It writes the grant ID and SHA-256 digest to standard error. In a personal review, choose an expiry that fits the discussion. Copy the grant ID and digest shown by your own preview into these variables.

```sh
GRANT='paste grant ID here'
DIGEST='paste digest here'
proof show "$GRANT" "$SOURCE" --format html
proof export "$GRANT" "$SOURCE" --format html --confirm "$DIGEST" --output proof-summary.html
proof export "$GRANT" "$SOURCE" --format json --confirm "$DIGEST" --output proof.json
proof export "$GRANT" "$SOURCE" --format email --confirm "$DIGEST" --output email.txt
proof receipt "$GRANT"
```

Open the HTML locally to read or print the one-page summary. The same summary supplies the plain email body. Every exported byte matches the corresponding preview. `--output` creates an owner-only file after confirmation and refuses to overwrite an existing destination. Omitting it writes to standard output. All delivery is manual.

With no `--field` arguments the packet contains only its role, consent and packet version information. Internal field IDs stay in the local receipt. Changing the selection, recipient, purpose or expiry requires a new preview and digest. Changes to selected content, role or evidence freshness invalidate the old preview when checked. Set the source's optional integer `version` to bind consent to a particular revision, even if its visible bytes stay the same. With the same source version, changing an unselected note leaves the preview usable.

```sh
proof withdraw "$GRANT"
proof delete "$GRANT"
```

Withdraw closes the grant immediately, including an unconfirmed preview. Delete removes its receipt, pending answer, accepted answer and quarantine fingerprints. Both block future use of that grant. Delivered files remain with the recipient. Manually stored local copies also remain until you remove them.

## Write a local source

Copy `source.example.json` to a private directory. Set its `profile_id` to the local `--profile` value and use a shareable role ID and title. Each field needs a unique ID, one supported kind and a `disclosure` value of `share_now` before you can select it. Use `private` or `ask_first` to keep a field unavailable. Unselected fields, metadata, source paths and link properties are omitted in every representation. A selected field accepts short plain text. Nested values, control characters and explicit URL or Markdown links are rejected. The recipient sees the role ID, role title, recipient, purpose and expiry even in an empty packet.

| Kind | Selected properties |
| --- | --- |
| `constraint` | `name`, `value` |
| `evidence` | `requirement`, `summary`, `source_kind`, `basis`, `as_of`, optional `valid_through` |
| `question` | `topic`, `question` |

Each packet holds up to five fields. Dates use `YYYY-MM-DD`. Record who checked a work sample or credential in the selected summary when relevant. The evidence basis comes from your source record. Use `verified` only when someone actually checked the evidence. A `user_attestation` must use `self_reported`. An item past its `valid_through` date is labeled stale. Evidence with no validity window retains its observation date. Recheck dated or stale evidence when current validity matters.

The draft public contract and a complete synthetic packet are available alongside this guide. Regenerate the schema with `python -m domain.proof_export schema`. [Packet schema](packet-0.1.schema.json) · [Public example](packet.example.json) · [Synthetic local source](source.example.json)

## Ask for one clarification

Select a question and name that field with `--ask` during the preview. Supported topics are `location`, `compensation_overlap`, `credentials`, `acceptable_proof` and `timeline`.

```sh
proof export "$GRANT" "$SOURCE" --format request --confirm "$DIGEST" --output question.txt
```

Send the request manually. It includes the role, recipient, purpose, expiry, one question and a JSON object the recipient can return by email or file without an account. The reviewer chooses `yes`, `no` or `unknown` and can add a source and the date they answered. Save just their returned JSON object as `reply.json`, or paste the object on standard input using `-` in place of the filename.

Check the actual sender through the channel where you received the reply. Enter that identifier separately with `--from`. The matching fields identify the intended exchange. Sender identity depends on your manual check. Pass `--source` with the same local source JSON you used for `proof export`.

```sh
proof preview-answer "$GRANT" reply.json --from reviewer@example.invalid --source "$SOURCE"
ANSWER_DIGEST='paste the answer preview digest here'
proof accept-answer "$GRANT" reply.json --from reviewer@example.invalid --source "$SOURCE" --confirm "$ANSWER_DIGEST"
proof answer "$GRANT"
```

The candidate previews the answer before accepting it. A matching duplicate has no effect. A different role, request, sender, stale date, expired grant or conflicting answer yields a quarantine reason and exit code 3. The quarantine stores a fingerprint and reason. Accepted answers stay in local state and do not change ratings, rankings or application decisions.

## Where the local state lives

By default the CLI uses `$XDG_STATE_HOME/hireex/proof-export` or `~/.local/state/hireex/proof-export`. Set `--state /private/path` before the subcommand to use another owner-only directory. The SQLite receipt records the profile and role IDs, selected field IDs, scope, dates, state and content digest. Selected proof values and rendered files are regenerated from your local source. An accepted structured reply is stored separately from the displayed receipt. Use separate operating-system accounts for people who need access isolation on a shared machine.
