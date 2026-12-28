# Your first useful result

For live openings without installation or a model, start with
[the browser search](live-search.md). Continue below to set up the persistent Lite workspace.

**Goal: collect a job, inspect it, and keep it in Saved.**
AI setup can wait. Start with one source and leave Auto off until one manual run works.

## 1. Open a local workspace

For a new installation from an authorized checkout of this repository:

```sh
docker compose -f compose.lite.yml up --build -d
curl --fail http://127.0.0.1:8080/api/healthz
```

Open <http://localhost:8080> when the health request succeeds.
English, Russian and Hebrew are available at `/`, `/ru` and `/he`.

The build includes the frontend and the database runtime. You do not need to
install Node, Python, PostgreSQL or Redis on your computer.

**Already have Hireex data?** Read the upgrade instructions in the
[root README](../README.md) before replacing a container. The Compose file uses `hireex` and
`hireex-lite-data`; it is a persistent workspace, not a throwaway preview.
Stopping the container preserves that volume. Do not remove the volume to
troubleshoot a page.

The anonymous installer/image namespace is still a release dependency.
This guide uses the source build; it does not claim that an unconfirmed public
download URL works.

**Checkpoint:** the page opens and the readiness request returns HTTP 200.

## 2. Keep setup small

Open onboarding. Each step can be revisited later.

1. **Profile:** enter your target roles, skills and location preferences. If you
   import a CV, review the extracted fields before saving.
2. **Sources:** enable one available source. RemoteOK is a feed and needs no
   employer board token. An ATS source such as Greenhouse needs the exact board
   token from the employer's published careers URL. Leave **Search mode** set
   to **Search manually** for your first run.
3. **AI:** use the model already saved in Settings, configure one when needed,
   or explicitly choose no model and enter your profile manually.

For CV reading, onboarding resolves the actual saved model. You do not need to
re-enter an already configured key. A saved local model can read the CV in the
upload step. For a remote model, the page shows the destination; select the
consent checkbox and press **Read my CV** for that request. Consent is consumed
even if the request fails, so another remote attempt needs a new confirmation.
**Continue**, **Skip** and finishing setup save entered fields without reading
the CV. If the saved model is unknown, unconfigured or still loading, CV reading
is blocked; enter fields manually or correct the configuration in Settings.
Choosing manual entry in onboarding preserves an existing saved model and key.

A source being listed, available, enabled and configured are separate facts.
Unavailable adapters stay visible with a reason. A checkbox alone does not
configure an employer board; the required token or feed URL must also be
present. For URL-feed fields, put each complete URL on its own line. A missing
board, a refused request and a successful empty result mean different things;
keep the reported reason when asking for help. See [job sources](sources.md)
for the registry and supported source types.

Press **Finish**. With **Search manually**, Hireex saves your profile and
sources with Auto off. Start your first search from the header. Choosing
**Auto (scheduled search)** makes the first Lite search due immediately and
repeats it on a schedule, daily by default. Autosave and Skip do not enable Auto.
When you edit an existing setup, **Keep current search settings** preserves
both the Auto switch and the next scheduled run.

You can edit the setup from Settings. Draft answers expire after 24 hours.
A saved profile is separate from the draft.

**Checkpoint:** your profile is saved, one available source is enabled, and its
required board information is present. A successful first run confirms whether
that source can return jobs with the supplied configuration.

## 3. Run one search

Open **Agent → Discover** or use **Search** in the header.

- Start once. Queued means the run exists; Active means execution has begun.
- Stop remains available while the server is working.
- Pause parks the current run; Resume continues that run.
- A network error can mean the response was lost while server work continued.
  **Retry this run** / **Retry search** checks the stored run before retrying it.
- A source can return no jobs. Inspect its result before changing the profile
  or starting another search.

Auto is a separate background switch. With Auto off, explicit manual Search
still runs, including eligible free/local matching after that search. Turning
Auto off prevents future background work; use Stop for a run that is already
executing. The matching policy is described below.

**Checkpoint:** the run reaches a terminal state and its actual result is visible.

## 4. Review and save

Open **Jobs**.

| View | Use it for |
|---|---|
| All | Everything matching the current filters |
| Review | Open, unarchived jobs awaiting a decision |
| Saved | Jobs you saved and have not archived |
| Applied | Jobs you explicitly marked applied |

These four views remain reachable in Guided mode. Standard and Power also
expose the archive and advanced controls.

Open a job. Read its description, source, location and any score explanation.
Use **Save** to keep it in Saved. Opening the original job website does not mark
it applied; mark that status explicitly after you apply.

**Checkpoint:** one useful job is visible in Saved after a reload.

## 5. Add matching when you need it

Matching needs a saved profile and a configured model. Open
**Settings → AI and models** to choose one:

| Choice | What you configure |
|---|---|
| No model | Keep collecting and reviewing jobs without model calls |
| Ollama | An address reachable from the Hireex server and a selected installed or downloadable model |
| Apple Foundation Models | The supported Mac runtime, directly or through the Mac companion; the model ID is fixed |
| OpenRouter | Your key and an exact model ID |
| OpenAI compatible | An explicit endpoint, its key and an exact model ID, following the [destination policy](provider-evaluation.md) |
| Anthropic compatible | An explicit compatible endpoint, its key and an exact model ID |
| Hugging Face | A token and a model ID pinned to a named upstream provider |
| Cloudflare Workers AI | An account ID, account-bound token and supported model ID |

Provider support, configuration and a successful model test are separate
states. A provider appearing in the list does not prove that your credentials,
endpoint or model work. Local Ollama and Apple execution are available in local
single-user deployments. The Linux Lite container needs a reachable Ollama
server or supported Mac runtime to use those choices.

Ollama offers several suggested models, models installed at the selected
endpoint, and a custom ID. Its memory recommendation is advisory. **Download
selected model** downloads to that Ollama server; it does not save or switch
your active model. Click **Save**, then **Test model**. Other provider changes
also take effect after Save. See [local model setup](local-models.md) and
[provider configuration](provider-evaluation.md) for endpoint and runtime
requirements.

Match one job before starting a batch. The header Match action handles at most
20 jobs per batch; item failures remain visible and can be retried. Usage and
cost are only shown when reported by the provider. New matches use v2; read
[how the score is calculated](score-explained.md), including the meaning of
older stored scores.

### What automatic matching can run

Automatic matching allows only Ollama, Apple local, or an OpenRouter model
whose saved ID explicitly ends in `:free`. A free quota, trial credit or a
provider name alone does not satisfy that policy. Other providers and paid
model IDs need an explicit matching action.

A `:free` OpenRouter model also needs your permission on the **Data & privacy** page
before anything is sent automatically. Providers of free models may keep what
you send or train on it. Changing the provider or model withdraws the
permission. Every OpenRouter request asks for providers that do not collect
data (`data_collection: "deny"`), so some free models may have no eligible
provider and return an error.

After a completed search, eligible automatic matching considers that run's
collected job IDs that still have no score, up to 20. This also applies to an
explicit manual search while Auto is off. When **Auto is on**, background work
can additionally process previously collected jobs in your own workspace that
have no score, including when no new discovery run finishes. It does not score
the entire shared posting corpus or replace existing scores merely because a
new formula is available.

The saved score limit bounds each background backlog sweep for your user;
`0` means all eligible jobs, processed in batches of at most 20. Empty or failed
sweeps, and attempts that make no progress, back off before trying again. This
setting is not a daily spending budget. Leave Auto off while proving your
manual setup.

**Checkpoint:** one match has a readable explanation and source evidence.

## If you get stuck

| What you see | Next useful action |
|---|---|
| Readiness does not become healthy | Inspect the local container status and its startup error; preserve the data volume |
| Source is listed as unavailable | Read its reason; choose an available source or follow its documented setup/admission requirements |
| Source says no board configured | Copy the exact published board token into source settings |
| Source is refused or rate limited | Respect the refusal; use another explicitly enabled source or wait for its allowed interval |
| Search response is uncertain | Retry the same run; do not assume it stopped |
| No model / missing profile | Save that prerequisite, then retry the same job |
| CV reader cannot resolve the saved model | Check Settings, save a valid configuration and reload it; manual profile entry remains available |
| Remote CV attempt needs confirmation again | Check the displayed destination and confirm that specific request before pressing Read my CV |
| Some matches fail | Review the item errors; retry only the failed jobs |
| Overview looks old after working in another tab | Return to Overview; it reloads stored figures |
| Saved job is absent | Check Saved, archive state and current search filters |

## Later

Enable a schedule only after the manual path works. Keep a cadence appropriate
for your sources. The current scheduler's protections cover the
application's one shared scheduler instance; this guide does not claim
transactional execution across multiple application replicas.

For release and operator work, use the
[documentation map](README.md). Public deployment has a different authentication
and acceptance contract from a local single-user workspace.

## Check a role or prepare selected evidence

For a vacancy with conflicting requirements, try the [offline job check](job-check.md).
It can compare sources without sending a profile. To prepare material for one
reviewer, [preview and export selected evidence](proof-export/README.md).
Keep the review separate from sending the file.
