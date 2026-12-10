# GP-02 / H01.1 · Hireex local Claude plugin receipt

## Scope and state

Author: the current authorized ChatGPT Chat session, using Termalin for execution.
Code was written in this session; no Codex/Work/API model was dispatched as a code
author. Public documentation assistance was read-only and is not an independent
code review. UI model/effort settings are not independently observable from VPS.

Base: `4d0a6be684252a281fa32bd35de0dca039dfabf8`.
Branch: `pro/hx02-claude-plugin`.
Worktree: `<isolated-worktree>`.
Plugin version: `0.1.0`. Existing application version: `0.1.0`.
The private draft PR and final receipt identify the resulting head SHA.

Initial preflight found the expected main SHA, no open PR, no matching VPS
checkout/branch, and no claim in the repository tree. The current saved HOME-358
brief said PREPARED_NOT_STARTED. Live Plane/Mac claims and the Mac-local
COMPLIANT-EXECUTION/CAPABILITIES/ORG files were unavailable; the owner's explicit
GP-02 authorization supplied the route. A separate claim was written before
implementation at `<private-claim-file>`, starting
2026-12-09 11:00 UTC / 13:00 Asia/Jerusalem.

## A — installation and existing workflow

- A real versioned local plugin with manifest, stdio config, one skill, launcher,
  README, private notice, fixtures and test/compatibility runners.
- The launcher finds an explicit source installation with `HIREEX_APP_ROOT`,
  uses that checkout's locked Python environment, and works when the plugin is
  copied away from the repository into a path with spaces.
- `mcp.server.main` builds the existing `McpContext` from explicit application
  settings, existing stores and `DiscoveryService`. It uses the same
  `hireex_app` database role as `app.main`, with the existing local owner.
- Stdio now retains one asyncio loop for pooled database connections. It emits
  only JSON-RPC on stdout and closes the database on EOF, SIGINT/SIGTERM or pipe
  closure. The tested termination paths are EOF and SIGTERM.
- It does not migrate the database, spawn a worker, download models or change
  the application's source/model/automation selection on startup.
- Existing `start_discovery` remains queue-only. The app executes the run through
  its running automation when enabled or its manual UI execution route.
- `pull_model` remains unconfigured in this launcher; `setup_cv` still requires
  the local provider. The older root skill remains unchanged.

A source installation and local transport are verified. A container-only image
installation is outside the verified contract and needs PRO-HX-01 integration.

## B — real stored shortlist and history

`read_shortlist` calls the same `domain.job_query.query_jobs` used by
`app/routes/jobs.py`, inside `session_scope(user_id=owner.id)`, with the owner's
blocked-company settings. It reads open, unarchived jobs in adjusted-score order,
with the existing deterministic tie-break and unscored jobs last.
`read_history` calls the existing `DiscoveryService.history(owner.id)`.

Both tools cap pages at 10000 and page size at 50, default to 10 rows, reject
unknown parameters and project explicit fields. No caller-supplied owner,
arbitrary URL/path or credential is accepted. Empty pages and unavailable data
have explicit states; null scores stay null. Descriptions, evaluations, CV text,
credentials and arbitrary history event details are excluded.

The application intentionally shares canonical job postings. Owner isolation
applies to private scores, state, settings, profiles and run history; this change
does not invent a separate private posting corpus.

Fixture evidence:

1. Store a synthetic structured profile through `setup_cv`.
2. Choose the synthetic test source and queue a real discovery run through MCP.
3. Run the actual `DiscoveryService` with only the source boundary replaced by
   `FixtureRegistry`; the normal ingest service writes four application rows.
4. Read saved scores/rows through MCP and a separate launcher process.
5. A blocked company leaves three visible jobs. Page 1 contains saved fixture
   scores 87.5 and 71.25; page 2 contains an unscored job with null scores.
6. Another owner's score of 100 and rejected/archive pivot remain invisible;
   another owner's discovery run is absent and its direct service lookup is
   denied for the current owner. Supplying another user id is rejected.
7. Repeat reads and a new launcher process preserve the persisted result.

Scores are seeded test records. Live collection, model inference and model
matching quality were not tested or represented as verified.

## Checks and receipts

All checks ran through Termalin on host
`78241563-361a-4ae6-ba5b-2d0630171f01`, Ubuntu 24.04/x86_64, Python 3.12.3.

| Check | Result | Evidence |
| --- | --- | --- |
| Isolated worktree creation | PASS | job `y51fomveip`, exit 0 |
| Locked Python dependencies | PASS | job `84klvkuc76`, exit 0; lockfile unchanged |
| Existing MCP safety and new tests | PASS: 35 tests | job `s361x2fl36`, exit 0 |
| Ruff on every changed Python module | PASS | same test job |
| Real PostgreSQL ingestion/read/isolation | PASS | disposable PostgreSQL 17, no mounted volume |
| Cached paths / stdout / EOF / SIGTERM / restart | PASS | subprocess integration test |
| Official Claude manifest validation | PASS | Claude Code 2.1.310 |
| Real private install / MCP connection / uninstall | PASS | job `1fkea5zsck`, exit 0 |
| Authenticated Claude conversation calling tools | UNVERIFIED | existing client reports loggedIn=false, authMethod=none |
| Independent non-author review | PENDING | separate session/person required |
| Public release / H02 / directory submission | HOLD | not part of this private draft |

The first backend run reported 33 warnings from the existing legacy test
bootstrap (also present during pre-change collection), with no test failures.
The official validator distinguishes runtime validity from directory submission:
the manifest passes; a directory license/listing icon is not supplied for this
private package. No directory submission was attempted.

Full sanitized receipts are on VPS in
`<private-receipts-directory>/`. The final PR body records checks
against the committed head; the initial receipts above explicitly had a dirty
worktree before the commit.

The official executable was discovered at
`<user-bin>/claude` resolving to native version `2.1.310`, outside
the default PATH. Its temporary HOME/marketplace install was removed after the
check. No existing Claude account configuration was modified. No Infisical store
read or provider credential was needed.

## Compatibility matrix

| Client / platform | Verified | Remaining |
| --- | --- | --- |
| Claude Code 2.1.310, Linux x86_64 | Manifest, actual install/list, MCP Connected, uninstall | Authenticated conversational tool-use UNVERIFIED |
| Automated JSON-RPC client, Python 3.12.3 | initialize, tools/list, status, setup, discovery, saved shortlist/history | No model used |
| Claude Code on macOS / other versions | Documentation support only | UNVERIFIED |
| Local Cowork | Documentation supports local command MCP | UNVERIFIED |
| claude.ai / Desktop Chat | Local command MCP ignored by those surfaces | Not supported by this package |
| Windows | Not exercised | UNVERIFIED |

Owner's local load command, from this reviewed source checkout with an isolated
app's database/data configuration already loaded securely:

```bash
export HIREEX_APP_ROOT="$PWD"
claude plugin validate "$HIREEX_APP_ROOT/plugins/hireex"
claude --plugin-dir "$HIREEX_APP_ROOT/plugins/hireex"
```

Then use `/mcp`, `/hireex:job-search`, and call `status`, `read_shortlist`,
`read_history` against synthetic data. The owner completes their normal
official-client sign-in first; no API/gateway substitute is authorized.
Exit and restart without `--plugin-dir` to remove the session-only load.
The package README contains reproducible backend and actual install/remove
compatibility commands.

## Concurrent work and PRO-HX-01 interface

A later pre-push check found:

- PR #27, PRO-HX-01, head
  `fa7a1ec6662a78abed1e23a098e5b3305e2ab444`: only
  `web/tests/experience-integration.test.tsx`; no file overlap.
- PR #28, head `4044ebe3651bc83e4b918cecaee790b2b969510d`: overlaps
  `mcp/server.py`, `mcp/tools.py`, `tests/test_mcp.py` and introduces a different
  root plugin implementation. Further writes to those shared files stopped.
  [Conflict reported](https://github.com/sipyourdrink-ltd/hireex/pull/28#issuecomment-7549262292).

The independent `plugins/hireex/` files and this receipt were completed.
This branch remains based on the requested main snapshot; it has not absorbed
#28's broad changes or claimed their acceptance. Select/integrate one MCP
implementation before merging. Existing local worktrees were not overwritten.

**Single PRO-HX-01 interface request:** confirm the integrated application
candidate SHA (accounting for #28), source-install recipe, application version
and eventual image/archive namespace. This package's proposed contract is
Python 3.12+, `uv sync --frozen`, explicit `HIREEX_APP_ROOT`, the same existing
`HIREEX_DATABASE_URL`/`HIREEX_DATA_DIR`, and existing runtime role
`hireex_app`. No pyproject/lockfile/install/release edit is required for the
verified source route. If the release requires container-only installation,
PRO-HX-01 owns the container environment/launcher bridge.

For integration CI, the minimal follow-up is to run
`.venv/bin/python plugins/hireex/scripts/check.py` explicitly; package process
tests sit outside the current root pytest testpaths. Core new MCP tests are in
the already collected `tests/test_mcp.py`. No common workflow was edited here.

Proposed private archive namespace, pending integration:
`hireex-claude-plugin-0.1.0-<short-sha>.zip`, containing the plugin folder.
No image, archive release, marketplace catalog or public listing was published.
PRO-HX-01/coordinator ACK is pending; a sent request is not acceptance.

## D102 / H02 remainder

No new authentication, owner-isolation policy, RLS policy or transport trust
boundary was introduced in this diff. There is no D102 change request for this
implementation. Existing local checks and the application's restricted role are
preserved and exercised. If integration with #28 changes a boundary, isolate that
specific change for D102 review instead of treating this receipt as permission.

H02 still prevents public distribution of the mixed repository history.
This is a private implementation/draft-PR receipt, not an independent acceptance,
publication decision, or Fable TaskStore completion. The coordinator can update
the existing H01.1 assignment from the actual PR/head/check receipts.
