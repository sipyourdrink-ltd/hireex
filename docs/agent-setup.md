# Set up Hireex with your coding agent

Source repository: https://github.com/sipyourdrink-ltd/hireex (private; access required).

Hireex ships a small setup server for coding agents (an MCP server). Your agent
connects to it, asks you four simple questions and does the setup for you: it
checks your computer, recommends a local AI model and downloads it when you agree,
extracts and stores your CV profile, lets you pick job sources and starts the
first search.

The setup server runs on your computer only. It is never hosted. It talks to
two things: Hireex at `http://localhost:8080` and Ollama on the same computer.
The web cannot install the local app: a browser-only assistant cannot reach a
Hireex that runs on your own machine. You need a local agent (a coding agent
running on this computer) to do this.

## Start Hireex

You need Docker, [Ollama](https://ollama.com) and `uv`. No clone is needed.

1. **Start Hireex.** Build the image once, then start it:

   ```
   docker build -t hireex https://github.com/sipyourdrink-ltd/hireex.git#main
   docker run -d --name hireex -p 127.0.0.1:8080:8080 --add-host=host.docker.internal:host-gateway -v hireex-data:/data hireex
   ```

   It is ready when `docker logs hireex` shows `Open http://localhost:8080`.
   From a clone, `docker build -t hireex .` builds the same image.

## Install the Claude plugin (recommended)

If you use Claude Code or Claude Desktop, install the Hireex plugin. It
bundles the `hireex-setup` skill and starts the local `hireex` MCP server for
you with the exact command:

```json
{"mcpServers": {"hireex": {"command": "uv", "args": ["run", "--frozen", "--project", "${CLAUDE_PLUGIN_ROOT}", "hireex-mcp"]}}}
```

Install with the official slash flow:

```
/plugin marketplace add sipyourdrink-ltd/hireex
/plugin install hireex@hireex
```

With a local clone, point `--project` at the cloned folder and run the same
install slash commands against the local marketplace registration instead.
In Claude Code's terminal, the equivalent CLI command is
`claude plugin marketplace add sipyourdrink-ltd/hireex` followed by
`claude plugin install hireex@hireex`.

**Private repository:** this repo is private during pre-publication. Cloning
or `uvx --from git+https://...` fails with `authentication required` until
you have access. Authenticate first, for example with the GitHub CLI
(`gh auth login`) or a personal access token with `repo` scope, before
running an install step. Pin a release tag or commit instead of `main` once
the repo is public and tags exist.

## Connect any other agent

Add this server to your coding agent's MCP settings (most agents accept this
JSON):

```json
{
  "mcpServers": {
    "hireex": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/sipyourdrink-ltd/hireex@main", "hireex-mcp"]
    }
  }
}
```

With a clone, use its path instead: `"args": ["--from", "/path/to/hireex", "hireex-mcp"]`.
The first start installs the Python dependencies into uv's cache (a few
minutes once); later starts take seconds.

## The prompt

Paste this into your agent. It is written as the **Claude-first** prompt:
Claude clients get the native `AskUserQuestion` behaviour and the
`hireex-setup` skill automatically. With Codex, Gemini or any other
client, the same text works: use the client's native question tool
where available, otherwise answer the same four single questions in text.

```text
Help me set up Hireex, a job-search assistant that runs on my own computer.
Use the MCP server named "hireex". It is local only: it talks to my Hireex at
http://localhost:8080 and to Ollama on this computer, and nothing else. The
web cannot install the local app - if no local server is connected, tell me
that and stop. If you have the hireex-setup skill, follow it exactly.

Ask me one question at a time. Use your native question tool where available
(AskUserQuestion in Claude clients) with selectable options and a custom
answer; otherwise ask the same single question in text and never claim a
tool ran. The four topics, in order:

1. Experience: choose Guided (every step explained), Standard (normal path,
   asks before each change) or Power (short, assumes experience). All modes
   use the same jobs and settings; default to Standard, or Guided on a first
   run. Call status first; if setup is partly done, resume from it and do
   not re-ask what status already answers.
2. AI and budget: existing provider and key, a local/free model, or no AI.
   For local, call hardware_check, then recommend_model. Say what a paid
   provider would cost before using it. Never route a request to bypass a
   refusal.
3. CV: ask for a file path relative to the server's HIREEX_MCP_CV_ROOT, or
   pasted text. HIREEX_MCP_CV_ROOT is the only directory extract_cv may
   open; if the server did not configure one, paste the CV text instead.
   Call extract_cv with exactly one of path or text. A local model (local or
   apple_local) keeps extraction on this device. A remote provider
   (own_key, openai_compatible, anthropic_compatible) sends the CV to that
   provider: stop, say so, and only re-run extract_cv with
   confirm_remote_cv=true after I explicitly agree. Show the returned
   profile for my review; it is stored:false, so nothing is saved until I
   agree. Do not author or edit the profile yourself. After my review, call
   setup_cv with that exact profile object. Never send a CV for diagnostics.
4. Sources: show the supported sources from read_settings (all off), explain
   each in one line, enable exactly the ones I select with choose_sources,
   then ask before starting discovery.

Downloads, model pulls, source changes and the first discovery each need my
explicit confirmation. Only after a clear yes call pull_model with
confirm: true. Done when the four questions are answered, each change is
confirmed, and the final report names, in order: 1. the local URL,
2. the experience mode, provider and sources I selected, 3. the discovery
run_id.

Never ask for a secret in chat or write one to a log. Report each failed or
skipped step instead of claiming success.
```

## What the setup server can do

| Tool | What it does | Leaves your computer? |
|---|---|---|
| `status` | Is Hireex running; what setup still needs | no |
| `hardware_check` | Reads memory, CPU, graphics card and free disk | no |
| `recommend_model` | Recommends a local model that fits this machine | no |
| `pull_model` | Downloads a model into Ollama, only with `confirm: true` | the download comes from the Ollama registry |
| `extract_cv` | Extracts a sanitized CV profile for review from one relative file path or pasted text; local providers keep it on the device, remote providers send it after `confirm_remote_cv: true`; returns `stored: false` | only to a remote provider you explicitly confirm |
| `setup_cv` | Stores the reviewed profile object from `extract_cv`; refused unless Hireex uses a local model | no |
| `read_settings` / `choose_sources` | Shows the job sources and turns on the ones you pick; all start off | no |
| `start_discovery` | Starts one search run | Hireex fetches public postings from the sources you turned on |

Your profile never keeps psychological or health traits: Hireex removes them
before saving.

## Which model

`recommend_model` chooses one of these `qwen2.5` local models by the memory
measured on this machine:

| Measured memory | Model |
|---|---|
| Less than 8 GB | `qwen2.5:1.5b-instruct` |
| At least 8 GB | `qwen2.5:3b-instruct` |
| At least 16 GB | `qwen2.5:7b-instruct` |
| At least 32 GB | `qwen2.5:14b-instruct` |

Do not infer download size, speed or accuracy beyond what the tool returns.
`pull_model` takes `model` and `confirm` only; there is no other flag in its
schema.

## CV files

`extract_cv` never takes an absolute path or URL. A file must live under the
one directory named by `HIREEX_MCP_CV_ROOT`, and the `path` argument is
relative to that directory. Symlinks, parent-directory escapes and other
directories are refused. If the server was started without
`HIREEX_MCP_CV_ROOT`, `extract_cv` accepts pasted `text` only.

## Privacy in a setup session

Only these leave your computer: the model download from the Ollama registry
(after you confirm it); CV text sent to a remote provider (`own_key`,
`openai_compatible`, or `anthropic_compatible`) after that provider is
selected and `confirm_remote_cv: true` is explicitly confirmed; and public
job-board searches from the sources you enabled. With a local model, CV
extraction stays on this device and discovery contacts nothing except the
enabled sources. Without the remote confirmation, never claim nothing
leaves your computer.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `HIREEX_MCP_API_URL` | `http://127.0.0.1:8080/api` | Your Hireex (must be on this computer) |
| `HIREEX_MCP_OLLAMA_URL` | `http://127.0.0.1:11434` | Your Ollama (must be on this computer) |
| `HIREEX_MCP_CV_ROOT` | unset (paste text only) | The one directory `extract_cv` may open |

`hireex-mcp` speaks stdio, which is what an agent starts. `hireex-mcp --http`
serves the same tools at `http://127.0.0.1:8765/mcp` (loopback only; change
the port with `--port`). In a clone, `uv run hireex-mcp` and
`python -m core.agent_setup` do the same. The server is built on the official
MCP Python SDK (`mcp`, MIT licence).

Hireex in Docker reaches Ollama on your computer through
`host.docker.internal`. On Linux, Ollama must listen on an address the
container can reach (see [lite mode](lite-mode.md#local-models-ollama)).
