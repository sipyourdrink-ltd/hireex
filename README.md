# HireEx

<!-- Project stance: placeholder, to be finalised before publication. -->
Archived project, published as is. No hosted service, no support, no roadmap.

HireEx is a self-hosted job-search assistant. It collects postings from public job-board APIs, filters and de-duplicates them, scores each one against a candidate profile with a language model, and shows the results in a web dashboard.

Sip Your Drink is the studio name of Alex Chernysh. It is not a registered company.

## What it does

| Step | Stage | Description |
|:--|:--|:--|
| 1 | Ingest | Pulls postings from the Greenhouse, Lever, Ashby and Workable public job-board APIs for the company slugs you configure, the Remote OK public JSON feed (each job links back to Remote OK, as its terms ask) and the We Work Remotely RSS feeds. |
| 2 | Stoplist | Drops companies and titles you have excluded. |
| 3 | Pre-filter | A small model rejects obvious mismatches. |
| 4 | Dedup | Local embedding similarity (no external call) collapses near-duplicate postings. |
| 5 | Score | A stronger model scores the remaining postings against your profile and explains the score. |
| 6 | Triage | Review, archive and track postings in the dashboard. |
| 7 | Agent *(optional)* | A background scheduler watches a few public signal channels (funding news RSS, Hacker News "Who is hiring" via the public Algolia API, and Tavily search when you supply a Tavily key) and proposes companies to add. |

## Requirements

- Docker with Compose, or Python 3.11+ with [uv](https://docs.astral.sh/uv/) and Node 20+ with pnpm.
- An API key for a language-model provider (OpenRouter by default). Every user brings their own key and enters it in settings; a language-model call made for a user runs only on that user's key and fails with a request to add one when it is missing. The operator's `OPENROUTER_API_KEY` is used only by background jobs that run without a user, such as the free-model pool refresh.

## Quick start

```bash
cp .env.example .env
cp config/candidate_profile.example.toml config/candidate_profile.toml
cp config/search_queries.example.toml     config/search_queries.toml
cp prompts/score_job.example.md           prompts/score_job.md
cp prompts/filter_job.example.md          prompts/filter_job.md
docker compose up --build
```

Edit `.env` and the copied files before the first run. Field reference: [docs/configuration.md](docs/configuration.md).

## Configuration files

| File | Contents |
|:---|:---|
| `.env` | Model-provider key, database and Redis URLs, optional mail and billing settings. |
| `config/candidate_profile.toml` | Skills, preferences, deal-breakers and salary floor used by the scorer. |
| `config/settings.toml` | Stoplists, thresholds, pre-filter and agent settings. |
| `config/search_queries.toml` | Search terms and locations. |
| `config/ats_companies.toml` | Company slugs for the job-board APIs. Empty by default. |
| `prompts/*.md` | Prompts for the pre-filter and the scorer. |

The real files are ignored by git; the repository ships `.example` templates only.

## Billing

Billing is an optional module and is off by default (`HIREEX_BILLING__PROVIDER=none`). With it off, every user runs on their own model-provider key and nothing is charged.

If you enable the Lemon Squeezy module, you, the operator, are the merchant: you supply your own store, products, API key and webhook secret. The module ships with no store, product or price of its own, and the author of this code receives nothing from any deployment.

## Stack

| Layer | Technology |
|:---|:---|
| API | FastAPI, Pydantic v2, Prefect 3 flows |
| Dashboard | Next.js, React, Tailwind CSS, TanStack Query and Table, shadcn/ui |
| Storage | PostgreSQL with pgvector, Redis |
| Embeddings | `BAAI/bge-small-en-v1.5` via `fastembed` (local ONNX) |
| Models | OpenRouter by default; other OpenAI-compatible backends are configurable |

## Privacy

Postings, profiles and scores stay in your own database. The configured model provider receives the job descriptions and the profile text it scores. Details: [docs/privacy-and-data.md](docs/privacy-and-data.md).

## Licence

The LICENSE and NOTICE files are pending.
