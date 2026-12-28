<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hireex-header-dark.svg">
  <img src="docs/assets/hireex-header-light.svg" width="820" alt="Hireex: A local workspace for your job search.">
</picture>

# Hireex

[![Release v0.8.0](https://img.shields.io/badge/release-v0.8.0-206455)](https://github.com/sipyourdrink-ltd/hireex/releases/tag/v0.8.0)

**A local workspace for your job search.**

For people who want to collect vacancies, compare them with their profile, and keep applications and notes in one place.
You choose the AI model, or leave AI off. Your installation holds your data.

**License:** free for job seekers and not sold, with custom terms: the [Hireex Job Seeker License 1.0](LICENSE). Source-available, not open source.

## Find real openings first

Open **[web/public/find/index.html](web/public/find/index.html)** in your browser
from the extracted project, or open **[/find/](http://localhost:8080/find/)**
on a running local installation. On GitHub, download and extract the source
ZIP first. No account, Docker, model, key or package install is required for
this search. Internet access is needed to check the public job boards.

Paste a role, location and skills in English, or choose a text or JSON Resume
file. Check the detected criteria, then choose **Search jobs**. The browser
reads five public employer boards on Greenhouse. Your CV stays on your device.
Open the posting to check requirements, or save it here to revisit. Remember
the criteria only on a private device. Browser saves are separate from Lite.

[Coverage, ranking, privacy and recovery](docs/live-search.md)

**In the 0.8.0 source checkout.** [Ask your own assistant to assess up to five openings](docs/assistant-review.md) from the public search or your local Lite collection. It uses your existing client and may count against your plan. Review the data before sharing. No separate key is required. The one-time chat preview and optional bounded daily checks are separate from the tagged Docker image.

## Set up with Claude Code

<a href="https://claude.com/#gh-light-mode-only"><img src="docs/assets/hireex-recommends-claude-light.svg?v=editorial-2#gh-light-mode-only" width="157" height="20" alt="Hireex recommends Claude"></a><a href="https://claude.com/#gh-dark-mode-only"><img src="docs/assets/hireex-recommends-claude-dark.svg?v=editorial-2#gh-dark-mode-only" width="157" height="20" alt="Hireex recommends Claude"></a>

**We recommend Claude Code.** Paste the prompt into Claude Code or another local coding agent on your computer and answer its questions.

Hireex is independent. It is not affiliated with or endorsed by Anthropic, OpenAI, job boards or employers, and is not paid for this recommendation. Other local MCP clients can be set up too; [assistant compatibility](docs/assistant-compatibility.md) records what has been checked, and much of it is still unknown. Hireex also runs with AI turned off.

```text
Find up to five current openings with Hireex from https://github.com/sipyourdrink-ltd/hireex using the CV I provide. Start with the first search in docs/live-search.md in the reviewed checkout. Follow skills/hireex-setup/SKILL.md and docs/agent-setup.md.

Use only my target role, location and skills locally. Ask once if a necessary preference or permission to read public boards is missing. Use the built-in search with Node 22+ or open web/public/find/index.html locally. Do not install Docker, change settings, use a provider, log my CV, apply or contact anyone. Show links, dates, match evidence and what to check. Report unavailable sources separately from zero matches. Never reuse old results as new ones.

Only if I also ask for a persistent Lite installation, follow the Docker and MCP setup instructions, respect all confirmation steps and verify readiness.
```

The agent follows the [hireex-setup skill](skills/hireex-setup/SKILL.md) and [Assisted setup](docs/agent-setup.md).
A browser-only chat cannot reach your computer, so use a local client.

## Already connected in Claude Code?

Try “Claude, please find me a good job.” The [job-search skill](skills/job-search/SKILL.md)
can review up to three previously collected roles and suggest one question to
check. If Claude misses it, ask for `find_jobs_to_review` by name. This requires
a running local app and a compatible connection. The assistant sees the returned
details. [Use only the review tool](docs/job-review.md) to limit this connection.

## One-line install

With Docker running, this pulls the verified **0.8.0** image and starts Hireex at [localhost:8080](http://localhost:8080):

```sh
curl -fsSL https://raw.githubusercontent.com/sipyourdrink-ltd/hireex/a55c690c29869cdc962490ccd9e5cf895675d623/install.sh | HIREEX_VERSION=v0.8.0 HIREEX_IMAGE_DIGEST=sha256:8dc9a7ee064ae83147c23404ff8da49ab6674194358677d22005f1dc81fe7626 sh
```

Prefer to build from source? See [Start with Docker](#start-with-docker).
**First useful result:** collect one job and save it. AI setup can wait.

## Screens

These come from a local install with synthetic postings and a synthetic profile. No real person's search is shown.

**Jobs.** Every collected posting, with source, fit and status.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/hireex-jobs-dark.png">
  <img src="docs/assets/screenshots/hireex-jobs-light.png" width="820" alt="The Hireex Jobs view: a table of synthetic postings with role, company, source, location, posting date, fit score and status columns, plus search, filters and the Review, Saved, Applied and Archived tabs.">
</picture>

**Match.** One posting scored against your profile by the model you chose. The panel shows a fit score, a missing hard requirement and a tailoring hint.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/hireex-job-match-dark.png">
  <img src="docs/assets/screenshots/hireex-job-match-light.png" width="820" alt="The job panel for a synthetic Staff Engineer posting: a fit score of 66 marked maybe, skills match and recency figures, a missing hard requirement, a tailoring hint, and Save, Mark applied and Skip actions.">
</picture>

**Agent and AI settings.** The pipeline from discovery to review, and the model choice: a local Ollama model, your own provider key, or no AI.

<img src="docs/assets/screenshots/hireex-agent-light.png" width="405" alt="The Agent overview: pipeline steps Discover, Collect, Match and Review with counts for collected, scored and open postings."> <img src="docs/assets/screenshots/hireex-settings-ai-light.png" width="405" alt="AI and Models settings: the Local (Ollama) provider, the local model address and an installed 7B model selected for scoring.">

## Start with Docker

For a new installation, you need Git and Docker with Compose.
Already running Hireex? Read [Upgrade and rollback](#upgrade-and-rollback) first.

1. **Start Hireex Lite.** Build the image locally and run it in the background.

   ```sh
   git clone https://github.com/sipyourdrink-ltd/hireex.git
   cd hireex
   docker compose -f compose.lite.yml up --build -d
   ```

2. **Check readiness.** Open [`/api/healthz`](http://127.0.0.1:8080/api/healthz).
   Wait for HTTP 200 and `"ready": true`. If you see 503, refresh after the
   database migrations and web asset checks finish.
3. **Open [localhost:8080](http://localhost:8080).** Try the
   [first search with fictional data](docs/first-search-smoke.md) or continue below.
4. **Stop when finished.** From the `hireex` directory, run
   `docker compose -f compose.lite.yml stop`. Your data stays in the
   `hireex-lite-data` volume. Run `docker compose -f compose.lite.yml start` to resume.

Compose binds to `127.0.0.1`. Local mode has no login, so keep that port private to this computer.

## Your first search

1. Add or edit your profile. If you import a CV, review the extracted fields before saving.
2. Enable **one source** in Settings. Employer boards need their published board identifier; a feed such as RemoteOK does not.
3. Run a search, open a result, and save it. Keep Auto off until this manual path works.

Opening the original posting does not mark it as applied.
Use the explicit application status when you take that step.
See [Your first useful result](docs/getting-started.md) for the full walkthrough.

### Prepare a CV file (optional)

You can prepare a CV in [RegularCV](https://regularcv.com/) using **Plain CV**.
Use its emailed single-use link to download the clean HTML. Open that file locally
and choose **Print → Save as PDF** with A4 paper, no margins and background graphics
enabled. Check that the PDF contains all your text, then upload it in Hireex and
review the extracted profile before saving.

Looking for a specific result from an earlier project? [Andantino](https://getandantino.com/)
can search your notes and PDFs on a Mac. Both tools are optional. You can paste
plain text in Hireex without creating an account elsewhere.

### Review a reply

Open an application in **Jobs**, choose **Review a reply**, and paste the latest
message. The browser checks the text for common phrases in English, Russian and
Hebrew. No mailbox connection or AI setup is required. Check the company and role
before confirming a proposed status. The message stays in the browser.

## What you can do

| Task | Available now |
| --- | --- |
| Review jobs | Cards, list or table; search, filters, saved views and a job-detail drawer |
| Track applications | Saved, applied, interview, offer, rejected and skipped states; notes, history, archive and undo |
| Compare with your profile | Model-generated evidence and criteria, with a deterministic score; review the original posting before acting |
| Run discovery | Manual runs, pause/stop/resume, deduplication and optional schedules |
| Stay informed | In-app notifications, preferences, statistics and optional configured email delivery |
| Work in your language | English, Russian and Hebrew interfaces |

### Recent changes

- **Local models:** Apple Foundation Models readiness and a Docker companion; four suggested Ollama models alongside installed and custom choices.
- **Matching:** the current v2 score separates positive dimensions, penalty, risk, friction and age. Required, preferred and unknown terms stay distinct. [See the calculation and examples](docs/score-explained.md).
- **Setup:** the wizard uses your saved model. Remote CV reading requires an explicit action and consent for that request; Continue and Skip save the step without reading the CV.

## Choose sources

All sources start **off**.
The registry includes Greenhouse, Lever, RemoteOK, Workable, Rippling and the bundled Jobicy adapter. Ashby and SmartRecruiters are listed as unavailable because their `robots.txt` refuses automated reading. Employers can [ask to be left out](docs/employer-requests.md).

- Airtable accepts a CSV you are allowed to use. Live reading of shared views is unavailable.
- Jobicy needs no key and enforces a shared refresh interval; an early retry is shown as deferred.
- LinkedIn is listed as unavailable until an approved read API integration exists. No LinkedIn scraper is included.

Source availability, required board fields and refusals are shown in the app.
Optional adapters are admitted through a reviewed version/hash allowlist; dropping in arbitrary Python files does not install a source.
See [Sources and admission](docs/source-extension-contract.md) and [Share company board lists](docs/packs.md).

## Choose a model when you need matching

Save the selection in **Settings → AI and models**, then use **Test model**.
Saving a key configures a provider; it does not prove that the selected model works.

| Choice | What it needs |
| --- | --- |
| AI off | No provider account; model-based extraction and matching stay off |
| Ollama | A reachable local/private Ollama server; choose an installed model, a suggested model or a custom ID |
| Apple Foundation Models | A compatible Mac with Apple Intelligence ready; Docker needs the separately configured Mac companion |
| OpenRouter | Your own API key and selected model |
| Hugging Face | Your token and an exact model with a named upstream provider |
| Cloudflare Workers AI | Your account ID, token and supported model |
| Compatible API | An explicit OpenAI-compatible or Anthropic-compatible endpoint, model and credentials |

Ollama downloads require confirmation and do not save or change the active provider.
Addresses are resolved from the Hireex server: `localhost` inside Docker means the container.
Local inference does not need a cloud AI key; model downloads and enabled job sources can still use the internet.
Remote providers may charge your account. Hireex does not silently switch providers or models on failure.

See [Local models](docs/local-models.md), [Apple setup](native/apple-foundation/README.md), and [Provider contracts](docs/provider-evaluation.md).
Build and synthetic tests do not prove live provider access or Apple Silicon inference.

## Your data

- The default installation stores profiles, jobs, notes and settings on the machine running Hireex.
- Uploaded CV file bytes are not persisted. Extracted onboarding drafts expire after 24 hours.
- A remote model receives the text needed for its request. Remote CV extraction requires explicit confirmation.
- Model API keys stay in private per-user settings and are not returned in API views or exports.
- Privacy controls provide a redacted export and typed-confirmation deletion of your own data.
- Shared job postings remain after account-data deletion; records the app cannot remove are reported as retained.
- The project does not collect a central copy of your CV or profile. Existing fit feedback stays in your installation.

Read the [Privacy policy](docs/legal/privacy.md) and [Terms](docs/legal/terms.md).

## Upgrade and rollback

1. Record the current source revision and image ID.
2. Stop Hireex and make a consistent backup of the complete `hireex-lite-data` volume, including its generated secrets.
3. Verify that the backup can be restored before updating the source and rebuilding.
4. Keep the original backup and image until the upgraded installation passes readiness and your data checks.

Startup applies database migrations. **Changing back to an older image does not undo them.**
A rollback needs the previous application image paired with its compatible pre-upgrade data backup, restored into a separate volume.
Do not use `docker compose down -v` or delete the data volume as an upgrade step.
See [Data, upgrades and recovery](docs/lite-mode.md#data-upgrades-and-recovery).

## One question without an account

Open [One question](tools/duet/README.md) from a local checkout. Choose a missing
detail about pay, location, office attendance or availability. You can use
the suggested question immediately. To rephrase it in Claude Duet or another
assistant, review the optional draft and copy it yourself. Nothing is sent.

## Local agent setup

The Claude plugin and local MCP server can help configure Hireex.
A browser-only assistant cannot reach your computer's `localhost`; use a connected local client.

The local MCP server supports setup, model controls, source selection, discovery and job review.
Use `tools/list` to see which tools this connection exposes.
For connection instructions and the setup prompt, see [Assisted setup](docs/agent-setup.md).

## Deployment limits

- For a new local install, [pull the released Lite image](#one-line-install) or [build from source](#start-with-docker) with `compose.lite.yml`.
- Keep data from the older `docker-compose.yml` and `compose.public.yml` setups separate. Lite does not migrate their volumes.
  The older source build uses the Dockerfile's `api` target for the API and worker. The `compose.public.yml` setup requires a private API image and a checkout to build the web app.
- Email delivery needs explicit SMTP configuration; a green test does not establish real mail delivery.
- Synthetic demo mode has isolated one-hour identities, session reuse, expiry cleanup and a global 1,000-identity cap. Public demo deployment is a separate step.
  If the hosted demo fails to open, use **Try again** or open the [fictional Job Check](https://hireex.ai/check/) without an account. A retry can reuse a still-valid demo session.
- Remote multi-user hosting requires authenticated mode and operator configuration. Do not expose the passwordless local mode.
- There is no billing: no plans, checkout or payment details. Model calls run on your own provider key or a local model.
- Scores help you review jobs; they do not guarantee suitability or an offer.

## Development and deeper documentation

Python 3.12/FastAPI, PostgreSQL 17 with pgvector, Redis, and a Next.js static export.
The local Docker image runs these services together and serves the UI and API from the same application.

- [Help maintain Hireex](CONTRIBUTING.md#help-maintain-hireex) — reproduce an issue, submit a fix or review a release
- [CI checks](.github/workflows/ci.yml) — backend, frontend, migrations, provenance and native adapter validation
- [Image checks](.github/workflows/image.yml) — AMD64/ARM64 builds and smoke tests, without registry publication
- [Lite release workflow](.github/workflows/release.yml) — publishes `hireex-oss` after release checks.
  The manual `docker.yml` workflow publishes the private `hireex-api` from the `api` target and `hireex-web` from the web Dockerfile for `deploy/vps/compose.yaml`.
- [Score explanation](docs/score-explained.md) — inputs, calculation and interpretation
- [Release plan](docs/release-plan.md) — release and deployment gates

## License

Hireex is source-available under a license with custom terms, the [Hireex Job Seeker License 1.0](LICENSE). It is free for job seekers and not sold.

- Free for your own job search.
- Free to change and extend, including with your own plugins.
- Free to run for other people, under all the conditions in [sections 8 and 9 of the license](LICENSE).
- Commercial use is not permitted. For that reason this is not an open-source license.

[The license in plain words](docs/license-summary.md) · [Maintainer commitment](COMMITMENT.md) · [Use of the name](TRADEMARKS.md)

## Built with

[![built with Bernstein](docs/assets/built-with-bernstein.svg)](https://bernstein.run/)

The team used Bernstein to build early versions of Hireex. It is optional for development.
