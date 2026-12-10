# Hireex local Claude plugin · 0.1.1

For an existing local Hireex source installation. This is not an
Anthropic directory listing or an "official Claude Jobs" product.

For a returning user, [review previously collected jobs](../../docs/job-review.md)
with `find_jobs_to_review`. Use `tools/list` to see the tools available in
this installation.

## What it does

The plugin supplies a `job-search` skill and a local stdio MCP server.
Alongside `extract_cv` for reviewing CV extraction, the server offers two
paged readers for explicit shortlist and history requests.

- `read_shortlist`: open, unarchived jobs; the owner's blocked-company filter,
  saved adjusted scores first, unscored jobs last, deterministic ordering.
- `read_history`: the owner's discovery runs, newest first.

For a standalone vacancy check, use [check_job](../../docs/job-check.md).
It also accepts pasted public observations without loading a profile.

Both readers accept `page` (1–10000) and `page_size` (1–50, default 10).
Shortlist also accepts an optional literal text query `q` of at most 200
characters. Unexpected arguments, including user ids, paths, URLs and
credentials, are rejected. Readers do not execute a source or model.

A page has `schema_version: 1`, `state` (`ok` or `empty`), `items`,
`total`, `page`, `page_size`, `has_next`, `next_page` and `message`.
At the maximum page, `next_page` is null; narrow the query to read beyond that
window. Shortlist adds `sort: adjusted`.

Job fields are `id`, `url`, `source`, `title`, `company`, `location`,
`work_type`, salary min/max/currency/period, `score`, `raw_score`, `action`,
`archived`, `posted_at`, `collected_at` and `attribution`.
Decimal salaries use the application's JSON string representation.
An unscored job has null scores; no fit score is invented.
History returns run `id`, status, timestamps, stop actor, limits and usage.
It excludes user ids and arbitrary event/error details.

## Requirements and application contract

- Python 3.12+ and a source checkout containing this candidate's
  `app/`, `domain/` and `mcp/`; install its locked dependencies with uv.
- The existing local application's migrated PostgreSQL database, using its
  existing `hireex_app` runtime role and local owner resolution.
- `HIREEX_APP_ROOT`: absolute checkout path, containing `.venv/`.
- `HIREEX_DATA_DIR`: the exact settings/profile directory used by that app.
- `HIREEX_DATABASE_URL`: the app's database configuration, supplied by the
  existing approved environment/helper. Keep credentials out of argv,
  plugin JSON, shell history and logs.
- Local single-user application configuration. Authenticated/remote mode is
  rejected; the launcher does not change the mode.

Migrations and job execution remain owned by the application.
`start_discovery` queues a run. The application's running automation executes
it only when Auto pipeline is enabled; otherwise execute the run in its UI.
A queued run is not a completed search. A source-only installation without a
running application worker can read results and queue work, but does not execute
the queue by starting this plugin.

The launcher has no model puller: confirmed `pull_model` returns
`not_configured`. Configure the local provider/model through Hireex before
`setup_cv`. Profile setup stores a structured profile and is refused when the
provider is neither `local` nor `apple_local`. The plugin does not add a
provider or auto-match.

This candidate verifies the **source installation** contract. A container-only
installation needs the release owner's tested environment/launcher integration;
the plugin does not reach into production containers or volumes.

## Load locally

Use the reviewed private branch/commit shown in the GP-02 receipt. From that
checkout, in a shell that already has the **isolated application's** database
and data-directory configuration loaded:

```bash
uv sync --frozen
export HIREEX_APP_ROOT="$PWD"
claude --version
claude plugin validate "$HIREEX_APP_ROOT/plugins/hireex"
claude --plugin-dir "$HIREEX_APP_ROOT/plugins/hireex"
```

In the Claude session:

```text
/mcp
/hireex:job-search
```

Ask it to call `status`, `read_shortlist` and `read_history` and preserve the
actual results. For setup/discovery, use only an isolated synthetic profile and
explicitly chosen test sources/model.

`--plugin-dir` loads the plugin for that session. **Removal:** exit and restart
Claude without that flag. It does not install a persistent user plugin or delete
application data. The automated client check below separately exercises a real
install and uninstall in a temporary user configuration.

The source checkout is explicit because a cached plugin may have no repository
beside it. `.mcp.json` references only
`${CLAUDE_PLUGIN_ROOT}/scripts/launch.py`; the launcher selects the source
installation using `HIREEX_APP_ROOT`. No application state is stored in the
plugin directory.

## Reproduce automatic checks

Run from a clean worktree with no `.env`. Docker must be available.

```bash
uv sync --frozen --extra dev
.venv/bin/python plugins/hireex/scripts/check.py --receipt /tmp/hireex-plugin-check.json
```

The checker creates a disposable PostgreSQL 17 container on a random loopback
port with tmpfs data, runs the existing MCP safety tests plus new integration
and process tests, then removes the container. Credentials remain in child
environments and are scrubbed from test output. Repository service guards stay
enabled. No live source, model inference or production volume participates.

The tests pass a synthetic profile through `setup_cv`, explicitly select a
fixture source, queue discovery, execute the actual `DiscoveryService`,
persist actual application rows, and read them through MCP. Ranking uses
synthetic persisted scores; this is not an evaluation of a model's job matching.
They also check foreign-owner state/score/history isolation, bounded results,
empty/error states, copied plugin paths containing spaces, JSON-RPC-only
stdout, EOF/SIGTERM and restart.

## Official client check

Use an already admitted official Claude binary:

```bash
.venv/bin/python plugins/hireex/scripts/client_check.py \
  --claude "$HOME/.local/bin/claude" \
  --receipt /tmp/hireex-plugin-client.json
```

This validates the manifest, creates a temporary private local marketplace,
installs the plugin into an isolated HOME, checks MCP connection, uninstalls it
and verifies removal. It performs no model inference and does not sign in.
An authenticated conversation actually calling tools is a separate check;
record the exact client version, candidate SHA and results.

## Compatibility

| Surface | Status |
| --- | --- |
| Linux x86_64 / Python 3.12.3 / stdio | Automated fixture and process checks passed |
| Claude Code 2.1.310 | Manifest, real install, MCP Connected and uninstall verified |
| Authenticated Claude Code tool-use | UNVERIFIED until a signed-in official client runs the workflow |
| macOS / other Claude Code versions | UNVERIFIED |
| Cowork on the user's computer | Local command MCP is documented; this package is UNVERIFIED there |
| claude.ai chat / Desktop Chat tab | Local command MCP is not supported by those chat surfaces |
| Windows | UNVERIFIED; the tested launcher/process contract is POSIX |

The documented target for MCP-entry validation is Claude Code 2.1.281+; this is
not a claim that every such version has been tested. Directory-only warnings
(e.g. a missing listing icon) do not establish or block local transport support.
Public distribution and directory submission remain separate gates.

## Troubleshooting

| Result | Next step |
| --- | --- |
| Missing `HIREEX_APP_ROOT` | Set an absolute reviewed checkout path |
| Missing `.venv` / imports | Run `uv sync --frozen` in that checkout |
| Invalid local configuration | Supply the same data directory/database environment as the local app |
| Database unavailable / `results_unavailable` | Start the local app and verify its migrations/configuration |
| Empty shortlist | Check history, page/query, blocked companies, archive and job action |
| Run remains queued | Check the existing app's worker/Auto pipeline or execute in its UI |
| `local_processing_required` | Select the local model provider in Hireex before profile setup |
| `not_configured` from model pull | Configure/download the model through the app's supported local setup |
| Another `mcp` package shadows Hireex | Recreate the selected checkout's clean locked uv environment |
| Claude not signed in | Complete the owner's normal official-client sign-in; do not substitute an API gateway |

## Sources

- [Anthropic plugin structure](https://claude.com/docs/plugins/build)
- [Claude Code manifest reference](https://code.claude.com/docs/en/plugins/manifest-reference)
- [Plugin loading and copied paths](https://code.claude.com/docs/en/plugins/loading)
- [Support by app](https://claude.com/docs/plugins/platform-support)

The repository-root plugin pairs `skills/hireex-setup/` with the current
`mcp.__main__:run` entry point, which connects to the running app over loopback
HTTP. This nested package pairs `hireex:job-search` with `mcp.server.main`,
which uses the local app's database and owner context directly. Use the skill
for your selected connection path; both use the current MCP tools.
