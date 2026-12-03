---
name: hireex-setup
description: Set up a local Hireex install for its user through the local "hireex" MCP server - check the install, pick and download a local model with the user's consent, turn the user's CV into a profile, choose job sources and start discovery. Use when the user asks to set up, configure or finish setting up Hireex.
---

# Hireex setup

Hireex is a job-search assistant that runs on the user's own computer. The
`hireex` MCP server is local: it talks only to Hireex at
`http://localhost:8080` and to Ollama on the same computer. The user guide is
`docs/agent-setup.md` in the Hireex repository; point the user there when they
ask how something works.

## Start the server

If the `hireex` MCP server is not connected yet, add it to the agent's MCP
settings with one command and no clone (needs `uv`):

```json
{"mcpServers": {"hireex": {"command": "uvx", "args": ["--from", "git+https://github.com/sipyourdrink-ltd/hireex-oss@main", "hireex-mcp"]}}}
```

With a local clone, use `"args": ["--from", "/path/to/hireex", "hireex-mcp"]`.
The first start installs its Python dependencies once and can take a few
minutes.

## How to talk to the user

- One short question at a time, in plain words; no jargon (say "memory", not "VRAM", unless they use it).
- Show each tool's text to the user in your own words; keep it short.
- When a tool returns an error, read its text: it says what to do next.

## Steps (in this order)

1. **Check the install.** Call `get_status`. If Hireex is not running, give the
   user the command from the tool text and wait until they say it is started.
   If setup is partly done, skip the steps that are already done.
2. **Pick a model.** Call `check_hardware`, then `recommend_model`. If
   `check_hardware` says it runs inside a container or could not read the memory,
   ask the user how much memory their computer has and call `recommend_model` with
   `ram_gb` (and `vram_gb` if they know their graphics card's memory).
   The recommendation is `ministral-3:3b` on every computer (best and fastest
   on the 20-posting test); larger alternatives that fit are listed too. Tell the
   user the recommended model, its download size and licence, and that the
   download comes from the Ollama registry. Mention the alternatives only if the
   user asks for a larger model.
3. **Ask before any download.** Ask: "Download <model> (<size> GB) now?" Only
   after a clear yes, call `pull_model` with `confirm: true`. Never pass
   `confirm: true` without that answer. If they say no, stop.
4. **CV.** Ask for their CV: a file path on this computer (.pdf, .docx, .md or
   .txt) or pasted text. Call `set_cv` with `path` or `text` and show the summary.
   `set_cv` works only with a local model, so the CV is read on this computer;
   if it refuses, do step 2 and 3 first.
5. **Job sources.** Call `list_sources`. Every source starts off. Explain each in
   one line and ask which to turn on. Call `choose_sources` with exactly the ones
   the user picked.
6. **Discovery.** Ask whether to start the first search now. If yes, call
   `start_discovery`, then `get_status` to show progress. Tell the user to open
   `http://localhost:8080` to review matches.

## Rules

- No model download, CV upload or source change without the user's answer.
- Use only these tools to change Hireex; do not edit its files, settings or
  database another way, and do not run other commands on the user's behalf.
- The server refuses an Ollama address that is not on this computer; do not try
  to work around that.
- Nothing about the user goes anywhere except: the model download from the
  Ollama registry (after consent) and the job-board searches of the sources the
  user turned on.
