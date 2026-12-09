---
name: hireex-setup
description: Set up a local Hireex install for its user through the local "hireex" MCP server - check the install, ask four setup questions, pick and download a local model with the user's consent, extract and store the user's CV profile, choose job sources and start discovery. Use when the user asks to set up, configure or finish setting up Hireex.
---

# Hireex setup

Hireex is a job-search assistant that runs on the user's own computer. The
`hireex` MCP server is local only: it talks only to Hireex at
`http://localhost:8080` on this same computer. The web cannot install the
local app and cannot operate a local install; if the user is in a browser
(chat or Desktop web view) with no local MCP server, say that plainly and
point them to install Hireex locally first.

The user guide is `docs/agent-setup.md` in the Hireex repository
(https://github.com/sipyourdrink-ltd/hireex, private access required); point the
user there when they ask how something works.

## The four questions

Ask exactly four topics, one at a time, before changing anything. Use the
client's native question tool (`AskUserQuestion` where available) with
selectable options and a custom-answer path; if the client has no native
question tool, ask the same single question in plain text. Never pretend a
tool ran when it did not.

1. **Experience mode.** `Guided` (every step explained, defaults offered),
   `Standard` (the normal path, asks before each change), `Power` (short
   questions, assumes experience). All modes use the same jobs and settings;
   say that. Default: `Guided` for a first run, `Standard` when setup is
   partly done.
2. **AI and budget.** Existing provider and key, a local/free model on this
   computer (check `hardware_check` first), or no AI. A paid provider costs
   what the provider charges on the user's own account; name the provider and
   cost before any request that uses it. Never route a request through a
   different provider to bypass a refusal or restriction. If the user picks
   local, run `hardware_check` then `recommend_model` before recommending
   anything. `recommend_model` selects from `qwen2.5:1.5b-instruct`,
   `qwen2.5:3b-instruct`, `qwen2.5:7b-instruct` and `qwen2.5:14b-instruct` by
   measured memory; do not claim speed or accuracy the tool did not return.
3. **CV path or pasted text.** Ask only after the user chooses how to give
   the CV: a file path relative to the server's `HIREEX_MCP_CV_ROOT`, or
   text they paste (the paste option always works). Files are opened by
   `extract_cv` only when `HIREEX_MCP_CV_ROOT` is configured; otherwise ask
   the user to paste the text. Never send a real CV for diagnostics, and
   never ask for it before this question.
4. **Sources.** Show the supported sources from `status`'s
   `enabled_sources`/`read_settings` view; all start off. Enable exactly the
   ones the user selects, then ask before starting discovery.

Resume already-completed steps from actual `status` output; never re-ask a
question the status already answers.

## How to talk to the user

- One short question at a time, in plain words; no jargon (say "memory", not
  "VRAM", unless they use it).
- Show each tool's result in your own words; keep it short.
- When a tool returns an error, read its text: it says what to do next.
- Never ask for a secret in chat, and never write one into a prompt or log.

## Steps (in this order, gated by the four questions)

1. **Check the install.** Call `status`. If Hireex is not running, give the
   user the start command from the tool text and wait until they say it is
   started. If setup is partly done, skip the steps that are already done.
2. **Pick a model.** Call `hardware_check`, then `recommend_model`. The
   recommendation comes from this machine's measured memory and is one of
   the `qwen2.5` tiers listed above. Tell the user the recommended model,
   what it is for, and that the download comes from the Ollama registry.
   Do not add download-size, speed, or accuracy claims the tool did not
   return. Mention alternatives only if the user asks for a larger model.
3. **Ask before any download.** Ask: "Download `<model>` now?" — that it is
   a one-time download to this computer. Only after a clear yes, call
   `pull_model` with `confirm: true`. Never pass `confirm: true` without
   that answer. If they say no, stop.
4. **CV.** Use `extract_cv` with exactly one of the following:
   - `path`: one **relative** file path under the server's
     `HIREEX_MCP_CV_ROOT`, for example `cv/resume.pdf`. `extract_cv` opens
     only that file; there is no URL, no arbitrary directory, and no symlink
     escape. If the server was started without a CV root, a file path is
     unavailable — ask the user to paste the CV text instead.
   - `text`: the CV text the user pastes.
   `extract_cv` uses the currently stored model. When that model is local
   (`local` or `apple_local`), extraction stays on this device. When it is a
   remote provider (`own_key`, `openai_compatible`, `anthropic_compatible`),
   stop and explain that the CV will be sent to that provider before making
   a second call; only after explicit permission, re-run `extract_cv` with
   `confirm_remote_cv: true`. If practical, let the user choose a local
   model instead. Show the returned profile for review. It is not stored
   yet: `extract_cv` returns `stored: false`. Only after the user reviews and
   agrees, pass that exact unchanged `profile` object to `setup_cv`. Do not
   author, edit, or invent a profile; the tool's extracted profile is the
   source; `setup_cv` takes a profile object only, never raw bytes. If the
   profile is wrong, ask the user how to correct it through the app rather
   than rewriting CV data from your own reading.
5. **Job sources.** Use `read_settings` to show the supported sources. Every
   source starts off. Explain each in one line and ask which to turn on
   (question 4). Call `choose_sources` with exactly the ones the user picked.
6. **Discovery.** Ask whether to start the first search now. If yes, call
   `start_discovery`, then `status` to show progress and the run ID. Tell
   the user to open `http://localhost:8080` to review matches. Report the
   local URL, the selected mode/provider/sources and the run ID from the
   tools; report each failed or skipped step rather than fabricating
   success.

## Rules

- Downloads, model pulls, source changes and the first discovery each need
  explicit confirmation from the user. No CV diagnostics and no paid dispatch.
- Use only these tools to change Hireex; do not edit its files, settings or
  database another way, and do not run other commands on the user's behalf.
- The server refuses an Ollama address that is not on this computer; do not
  try to work around that.
- Nothing about the user goes anywhere except: the model download from the
  Ollama registry (after consent), CV text sent only to a remote provider
  the user explicitly selected and re-confirmed with `confirm_remote_cv: true`,
  and the job-board searches of the sources the user turned on. With a local
  model, extraction stays on this device; without the remote confirmation,
  never claim nothing leaves the computer.
