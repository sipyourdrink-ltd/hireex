# Set up Hireex with a local agent

Source repository: https://github.com/sipyourdrink-ltd/hireex.

Hireex exposes MCP tools for setup, discovery and reading saved results.
We recommend Claude Code for setup. You can also use another local client that can start an MCP process. A browser-only assistant on the
web cannot install or operate the Hireex installation on your computer.

Hireex is independent. It is not affiliated with or endorsed by Anthropic, OpenAI, job boards or employers, and is not paid for this recommendation. Other local MCP clients can be set up too; [assistant compatibility](assistant-compatibility.md) records what has been checked, and much of it is still unknown. Hireex also runs with AI turned off.

## Find openings before installing Lite

When the person wants jobs, use [the first search](live-search.md) first.
A local agent can use Node or the browser without an MCP server. Docker, an
AI provider and a paid account are unnecessary for that path. The MCP steps
below apply to the persistent workspace only.

## Start Hireex

Follow the [Docker source-build quickstart](../README.md#start-with-docker).
Git and Docker with Compose are required. Check
[local readiness](http://localhost:8080/api/healthz) before connecting an agent.
Ollama is optional; you can keep AI off or configure another supported model
in **Settings → AI and models**.

The two connection paths below serve different installation layouts. Choose
one; starting both is unnecessary.

## Connect to the running app over local HTTP

This path expects Hireex's local single-user mode, including an app running
in Docker. The MCP process uses the loopback API without an authenticated
hosting session and does not need database credentials. With Python 3.12+
and uv available, install the locked dependencies from the reviewed checkout:

```sh
uv sync --frozen
```

Add this entry to a local client's MCP configuration, replacing the absolute
checkout path:

```json
{
  "mcpServers": {
    "hireex": {
      "command": "/absolute/path/to/hireex/.venv/bin/hireex-mcp",
      "env": {
        "HIREEX_MCP_API_URL": "http://127.0.0.1:8080/api"
      }
    }
  }
}
```

The executable starts Hireex's own `mcp.__main__` entry point. In that checkout,
`uv run --frozen hireex-mcp` and `.venv/bin/python -m mcp` use the same entry
point. The repository-root Claude plugin uses this current HTTP connection
with its `hireex-setup` and `job-search` skills. An unrelated package named `mcp` is not a substitute.

| Variable | Default | Meaning |
| --- | --- | --- |
| `HIREEX_MCP_API_URL` | `http://127.0.0.1:8080/api` | Running app; only loopback HTTP destinations are accepted |
| `HIREEX_MCP_CV_ROOT` | Unset | The one directory from which `extract_cv` may read relative file paths; otherwise paste text |

Ollama's address comes from the app's saved model configuration. The standalone
entry point does not read `HIREEX_MCP_OLLAMA_URL`.

**Troubleshooting on Windows**

Native Windows Python lacks the `fcntl` module Hireex uses for POSIX file
locking. If `hireex-mcp.exe` reports missing `fcntl`, run the Linux setup
above in WSL 2 or use your running [Lite container](../README.md#start-with-docker).
For a quick check in PowerShell, send one initialization request to the container.

```powershell
$hello = '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"example-client","version":"1.0"}}}'
$hello | docker exec -i hireex /app/.venv/bin/hireex-mcp --review-only
$LASTEXITCODE
```

Expect a JSON reply with `id` 1, `result.protocolVersion` set to `2025-06-18`
and exit code `0`. This checks startup only. For a review-only connection,
use `docker` as the client command and `["exec", "-i", "hireex", "/app/.venv/bin/hireex-mcp", "--review-only"]`
as its arguments. Keep shell scripts in LF format as specified by `.gitattributes`.

Stdio is the default transport. `hireex-mcp --http` exposes the same tools at
`http://127.0.0.1:8765/mcp`; `--port` changes that loopback port.

## Return to collected roles

For just one tool, add `"args": ["--review-only"]` alongside `"command"`
in the configuration above. Restart the connection and verify that only
`find_jobs_to_review` is listed. Disable any separate full-access connection
if you want this limit across Hireex tools. The bundled plugin still launches
the full server. See [job review](job-review.md) for examples and limitations.

## Use the Claude Code source plugin

The plugin supplies the `hireex:job-search` skill and launches
`${CLAUDE_PLUGIN_ROOT}/scripts/launch.py` with `python3`. It resolves the app
through `HIREEX_APP_ROOT`; it does not install or start the app.

This path directly uses an existing local source installation's PostgreSQL
runtime role, data directory and owner identity. Set `HIREEX_APP_ROOT` to its
absolute checkout containing `.venv`, and supply `HIREEX_DATA_DIR` and
`HIREEX_DATABASE_URL` through the existing approved environment/helper.
Keep credentials out of plugin JSON, arguments, shell history and logs.
Authenticated remote mode is not supported by this launcher.

For the exact load command, isolated checks and tested client boundaries, use
the [plugin guide](../plugins/hireex/README.md#load-locally). Its skill is
`job-search`, and its launcher calls `mcp.server.main` for the direct database
connection. The root `hireex-setup` skill uses the HTTP connection above.
The plugin has no model puller, so its confirmed `pull_model` returns
`not_configured`. Use the app to download/configure a model in that layout.
A container-only app needs the HTTP connection above or a separately tested
plugin environment integration.

## Setup prompt

Use this prompt after connecting one of the servers above:

```text
Help me set up my local Hireex installation using the MCP server named
"hireex". If it is not connected, explain the missing connection and stop.
If the plugin's job-search skill is available, follow its current contract.
Never claim a tool ran unless you have its result.

Ask one question at a time. Use the client's AskUserQuestion tool for selectable
answers when it is available; otherwise ask in plain text. Start with status
and resume completed setup instead of repeating it.
Cover these four topics:

1. Experience: Guided, Standard or Power. Default to Standard, and explain
   each proposed change before making it.
2. AI: keep the saved provider, configure a model in Hireex Settings, or use
   no AI. For Ollama, call hardware_check and recommend_model. Report the
   measured machine/container and the returned advice. Explain any known
   download or provider cost before a call; do not invent a price.
3. CV: offer pasted text or a path relative to HIREEX_MCP_CV_ROOT. Send exactly
   one of text or path to extract_cv. A remote provider receives the CV text:
   show the provider, model and any endpoint or account in remote_cv_consent_for
   from read_settings. Ask for explicit permission for this request and send
   confirm_remote_cv=true with that exact object. If the settings change, read
   them again and ask for fresh permission. Show the returned profile for review.
   stored:false means the result has not been committed to the profile.
   The loopback app saves a temporary onboarding draft and can return recovery
   text to its client. The tool returns only the review result.
   setup_cv currently requires a saved local or Apple provider. If that
   requirement is met, call it with the exact reviewed profile only after I
   approve. Otherwise use Hireex's review/save UI; do not switch my provider
   or silently alter the profile to get around a refusal.
4. Sources: use read_settings to show actual sources and current selections.
   New sources start off. Enable exactly those I choose with choose_sources;
   explain any employer-board fields still needed in the app. Ask before
   start_discovery, and distinguish a queued run from a completed search.

Downloads require a clear yes and pull_model(confirm=true). If this connection
reports not_configured, explain how to use the app instead. A download never
means the model was saved or tested. Use read_history to check the actual run
status and read_shortlist for stored results; do not invent jobs or scores.

Finish with the local URL, selected mode/provider/sources, actual run_id and
any failed, pending or skipped steps. Keep secrets out of this conversation
and all logs. Never send a CV for diagnostics or replay a refused request
through another provider.
```

## Tool behavior

| Tool | Result and boundary |
| --- | --- |
| [`check_job`](job-check.md) | Compares public observations offline, including conflicts and expiry. Use a posting ID or a public URL, never both. No employer request or profile lookup for a pasted example. |
| `status` | App readiness and setup progress |
| `hardware_check` | Platform, CPU count and memory visible to the MCP process; this may differ from the app or Ollama host |
| `recommend_model` | Advisory model choice; the HTTP path uses the running app's recommendation |
| `pull_model` | Explicit download confirmation; HTTP path delegates to the app, direct plugin has no puller |
| `extract_cv` | Sanitized profile for review, `stored: false`; remote extraction needs `confirm_remote_cv: true` and the confirmed `remote_cv_consent_for` |
| `setup_cv` | Saves the reviewed structured profile; currently requires provider `local` or `apple_local` |
| `read_settings` | Actual source metadata and saved selections |
| `choose_sources` | Updates only the chosen source enable flags |
| `start_discovery` | Starts or queues a run; returned status is not a promise of completion |
| `find_jobs_to_review` | Up to three collected roles and one next check, with coverage counts |
| `read_shortlist` | Bounded pages of stored jobs and existing scores; no source/model call |
| `read_history` | Bounded pages of the owner's discovery runs |

Candidate-profile validation removes unsupported psychological, personality
and health fields. Review the remaining fields before saving.

## Local models and CV files

The current suggested Ollama choices are `qwen2.5:1.5b-instruct`,
`qwen3:4b-instruct`, `qwen2.5:7b-instruct` and `qwen2.5:14b-instruct`, alongside
installed models and custom IDs in Settings. Recommendations are conservative
memory advice, not a quality or speed benchmark. The HTTP connection recommends
4B when the memory visible to the Hireex server is at least 7.5 GiB, otherwise
1.5B, including when memory is unknown. The direct plugin applies the same rule
to its own process's memory. These measurements need not describe the Ollama
host; 7B and 14B remain picker choices, not automatic recommendations.
See [Local models](local-models.md)
for download sizes, Docker addressing and Apple Foundation Models setup.

`extract_cv` accepts a relative path under `HIREEX_MCP_CV_ROOT`, never an
absolute path or URL. Symlinks and parent-directory escapes are refused. With
no root configured, paste text. Upload parsing happens locally; remote model
extraction sends text to the saved provider only with explicit confirmation.

## Privacy and network activity

The MCP transport stays on this computer. The running app can contact enabled
job sources, download a model after confirmation, and use the selected model.
Remote CV providers include OpenRouter, Hugging Face, Cloudflare Workers AI and
explicit OpenAI-compatible or Anthropic-compatible endpoints. Local/private
model servers may be a different machine on your network. A local MCP
connection does not by itself make all downstream processing local.

Keys are configured in Hireex Settings and are not returned by the MCP tools.
Use the [privacy policy](legal/privacy.md) and the app's current confirmation
before submitting personal data.
