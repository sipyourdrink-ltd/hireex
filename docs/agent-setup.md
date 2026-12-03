# Set up Hireex with your coding agent

Hireex ships a small setup server for coding agents (an MCP server). Your agent
connects to it, asks you a few simple questions and does the setup for you:
it checks your computer, recommends a local AI model and downloads it when you
agree, turns your CV into a profile, lets you pick job sources and starts the
first search.

The setup server runs on your computer only. It is never hosted. It talks to
two things: Hireex at `http://localhost:8080` and Ollama on the same computer.

## Quickstart

You need Docker, [Ollama](https://ollama.com) and `uv`. Run every command from
your Hireex folder.

1. **Start Hireex.** Build the image once (`docker build -t hireex .`), then start it:

   ```
   docker run -d --name hireex -p 127.0.0.1:8080:8080 --add-host=host.docker.internal:host-gateway -v hireex-data:/data hireex
   ```

   It is ready when `docker logs hireex` shows `Open http://localhost:8080`.

2. **Connect your agent.** Add this server to your coding agent's MCP settings
   (most agents accept this JSON). Replace the path with your Hireex folder:

   ```json
   {
     "mcpServers": {
       "hireex": {
         "command": "uv",
         "args": ["run", "--directory", "/path/to/hireex", "hireex-mcp"]
       }
     }
   }
   ```

3. **Paste the prompt below into your agent and answer its questions.**

## The prompt

```text
Help me set up Hireex, a job-search assistant that runs on my own computer.
Use the MCP server named "hireex". It is local: it only talks to my Hireex at
http://localhost:8080 and to Ollama on this computer. If you can read files in
my Hireex folder, follow skills/hireex-setup/SKILL.md.

Go step by step and ask me one simple question at a time:
1. Call get_status. If Hireex is not running, show me the command it gives and wait.
2. Call check_hardware and recommend_model. Tell me the recommended model, its
   download size and its licence in two sentences, and ask whether to download it.
   Only after I say yes, call pull_model with confirm: true.
3. Ask for my CV (a file path on this computer, or I paste the text). Call set_cv
   and show me the summary.
4. Call list_sources. They all start off. Explain each in one line, ask which to
   turn on, then call choose_sources with my choice.
5. Ask whether to start the first search. If yes, call start_discovery, then get_status.

Never download a model, send my CV or turn on a source without my answer. Do not
change Hireex in any other way.
```

## What the setup server can do

| Tool | What it does | Leaves your computer? |
|---|---|---|
| `get_status` | Is Hireex running; what setup still needs | no |
| `check_hardware` | Reads memory, CPU, graphics card and free disk | no |
| `recommend_model` | Picks one of three pre-tested models: the strongest that fits ([model tiers](model-tiers.md)) | no |
| `pull_model` | Downloads that model into Ollama, only with `confirm: true`, and selects it in Hireex | the download comes from the Ollama registry |
| `set_cv` | Reads your CV (a file path or pasted text) with the local model and saves your profile | no: refused unless Hireex uses a local model |
| `list_sources` / `choose_sources` | Shows the job sources and turns on the ones you pick; all start off | no |
| `start_discovery` | Starts one search run | Hireex fetches public postings from the sources you turned on |

Your profile never keeps psychological or health traits: Hireex removes them
before saving.

After a download, the model is registered for Hireex as `hireex-<model>`: the
same model with a longer context window (8192 tokens). Ollama's default window
is too short for a scoring prompt. The variant uses the same files, so it
needs no extra disk.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `HIREEX_MCP_API_URL` | `http://127.0.0.1:8080/api` | Your Hireex (must be on this computer) |
| `HIREEX_MCP_OLLAMA_URL` | `http://127.0.0.1:11434` | Your Ollama (must be on this computer) |

`hireex-mcp` speaks stdio, which is what an agent starts. `hireex-mcp --http`
serves the same tools at `http://127.0.0.1:8765/mcp` (loopback only; change
the port with `--port`). `python -m core.agent_setup` is the same as
`hireex-mcp`. The server is built on the official MCP Python SDK (`mcp`, MIT
licence).

Hireex in Docker reaches Ollama on your computer through
`host.docker.internal`. On Linux, Ollama must listen on an address the
container can reach (see [lite mode](lite-mode.md#local-models-ollama)).
