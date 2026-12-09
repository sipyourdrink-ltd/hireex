# Local model tiers

`recommend_model` (see [agent setup](agent-setup.md)) recommends one
pre-tested local model on every computer and lists the larger tested models
that fit its memory tier as alternatives. The data lives in
`core/llm/model_tiers.json`; this page records how it was chosen.

Tested on 2026-12-03.

## Tiers

`ministral-3:3b` is the default on every tier: it matched the expected fit
best and was the fastest of the three. The larger tested models are offered as
alternatives where they fit.

| Tier | Memory | Default | Alternatives |
|---|---|---|---|
| small | 8 GB or less | `ministral-3:3b` | none |
| medium | 16 GB | `ministral-3:3b` | `ministral-3:8b` |
| large | 32 GB or more | `ministral-3:3b` | `ministral-3:8b`, `ministral-3:14b` |

| Model | Licence | Download | Loaded (8k context) | Valid | Exact band | Within one band | Median per posting |
|---|---|---|---|---|---|---|---|
| `ministral-3:3b` | Apache-2.0 | 3.0 GB | 2.9 GB | 100% | 90% | 100% | 21.0 s |
| `ministral-3:8b` | Apache-2.0 | 6.0 GB | 5.7 GB | 100% | 70% | 100% | 26.7 s |
| `ministral-3:14b` | Apache-2.0 | 9.1 GB | 9.0 GB | 100% | 65% | 100% | 75.7 s |

"Memory" means memory a model can use: on Apple Silicon, the RAM, which the
GPU shares; on a PC, the graphics card's memory when it is at least as large
as the RAM, otherwise the RAM (the model then runs on the CPU, slower). The
licence text was read from each model's Ollama manifest (`ollama show
--license`); Apache-2.0 allows this use.

## All candidates

| Model | Licence | Parameters | Download | Loaded | Valid | First-try valid | Exact band | Within one | Spearman | Median s | Prompt tokens (max) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `qwen3:4b-instruct-2507-q4_K_M` | Apache-2.0 | 4.0B Q4_K_M | 2.5 GB | 3.3 GB | 95% | 95% | 65% | 95% | 0.944 | 12.3 | 2747 |
| `ministral-3:3b` | Apache-2.0 | 3.8B Q4_K_M | 3.0 GB | 2.9 GB | 100% | 100% | 90% | 100% | 0.944 | 21.0 | 3424 |
| `granite4:tiny-h` | Apache-2.0 | 6.9B Q4_K_M | 4.2 GB | 4.5 GB | 100% | 100% | 35% | 70% | -0.258 | 7.2 | 2635 |
| `ministral-3:8b` | Apache-2.0 | 8.9B Q4_K_M | 6.0 GB | 5.7 GB | 100% | 100% | 70% | 100% | 0.944 | 26.7 | 3430 |
| `ministral-3:14b` | Apache-2.0 | 13.9B Q4_K_M | 9.1 GB | 9.0 GB | 100% | 95% | 65% | 100% | 0.944 | 75.7 | 3417 |

Predicted band against the label (strong / medium / weak):

| Model | 7 strong postings | 7 medium postings | 6 weak postings |
|---|---|---|---|
| `qwen3:4b-instruct-2507-q4_K_M` | 7 / 0 / 0 | 6 / 0 / 0, 1 invalid | 0 / 0 / 6 |
| `ministral-3:3b` | 7 / 0 / 0 | 0 / 5 / 2 | 0 / 0 / 6 |
| `granite4:tiny-h` | 7 / 0 / 0 | 7 / 0 / 0 | 6 / 0 / 0 |
| `ministral-3:8b` | 7 / 0 / 0 | 4 / 1 / 2 | 0 / 0 / 6 |
| `ministral-3:14b` | 7 / 0 / 0 | 3 / 0 / 4 | 0 / 0 / 6 |

A Spearman of 0.944 is the ceiling for this label split: these models put
every strong posting above every medium one, and every medium one above
every weak one. The differences are in calibration. The 3B model places the
ambiguous postings in the middle band most often. The larger Ministral models
rank the same but are more decisive, pushing a medium posting up or down.
`granite4:tiny-h` scored every posting as strong, and `qwen3:4b-instruct`
rated six of the seven medium postings as strong and returned one invalid
answer; both were dropped.

Why these three: they are one family (the same prompt behaviour), every
answer was valid and their ordering was perfect. Each alternative is the
largest tested size that leaves room for the operating system and Hireex in
its tier. The default is the small model on every tier because it matched the
labels best and is about 3.5 times faster than the large one. Twenty postings
is a small sample; a larger test can follow and may change the default.

Context window: every candidate failed with Ollama's default context window
(2048 tokens on this version). qwen3 got a 400 "exceeds the available
context size"; the Ministral and Granite models returned answers that did not
match the schema. With an 8192-token window all of them answered. Hireex now
sends that window with every local call (native `/api/chat`,
`options.num_ctx`), so no model change is needed. These numbers were measured
with the window stored in a `hireex-<model>` variant (the same files with
`num_ctx` 8192), which the server applies the same way.

## Method

- **Data.** `tests/fixtures/synthetic_postings/`: 20 fictional postings
  (invented companies, `example.com` links) and one fictional candidate
  profile, a senior Python backend engineer looking for remote work in EU time
  zones. Each posting has an expected fit band: 7 strong, 7 medium, 6 weak.
- **Scoring path.** The product's own path: `JobScorer` with
  `OpenRouterBackend` in local-model mode. This sends the request to Ollama's
  OpenAI-compatible endpoint (`/v1/chat/completions`, `response_format: json_object`,
  temperature 0.1) and parses the answer into the `JobScore` schema. The prompt
  is the shipped default (`prompts/score_job.example.md`). The unified score
  (`final_score_from_job_score`) maps to a band with the product's
  recommendation thresholds: strong at 70 or more (Apply), medium from 50 to 69
  (Consider), weak below 50 (Skip).
- **Context window.** The prompt is about 2,700 to 2,900 tokens. Each model
  was first called once as pulled, with the server's default context. It was
  then registered as `hireex-<model>` with `num_ctx` 8192 and that variant
  was scored. Hireex now sends the same `num_ctx` with every local call.
- **Run.** One posting at a time on the local Ollama, after one untimed
  warm-up call that loads the model. Nothing left the machine. The LLM
  response cache was off.
- **Metrics.**
  - Valid: the answer parsed into the schema, after the backend's one
    retry.
  - First-try valid: parsed with no retry.
  - Exact band and within one band: share of all 20 postings. An invalid
    answer counts as a miss.
  - Spearman: rank correlation between the unified score and the labelled
    band, over valid answers.
  - Median latency: per posting, wall clock through the backend.
  - Loaded: the memory Ollama reports for the loaded model at 8192 tokens
    of context.
  - Download: the size of the model files.
- **Machine.** An Apple Silicon laptop (M1 Pro, 10-core CPU, 32 GB of
  memory shared with the GPU), macOS, Ollama 0.34.4. Latency on other
  machines differs; the memory tiers come from the loaded sizes plus headroom
  for the operating system and Hireex.

Re-run with:

```
uv run python scripts/eval_model_tiers.py --models <model> [<model> ...] --out results.json
```

The script is not part of the test suite (pytest uses mocks only). It talks
only to an Ollama on a loopback address.

## Limits

- 20 postings and one candidate profile: enough to tell a model that tracks
  fit from one that does not. It is not a benchmark.
- One run per model. Temperature 0.1 still varies a little between runs.
- The shipped prompt is a template with placeholders. A user's own prompt and
  profile change the absolute scores.
