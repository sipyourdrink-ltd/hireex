# Tavily integration

Tavily is HireEx's optional web-retrieval tool. The agent uses it as a
fallback when deterministic extraction paths fail and, since T-507, at
two additive call sites behind feature flags. This document covers:

1. What Tavily does for the agent.
2. When and why a Tavily call fires.
3. How to enable the two new call sites.
4. Expected cost per day under default flags.

## What Tavily does

The adapter (`core/agents/adapters/tavily.py`) exposes four Tavily
endpoints on one class:

* **`/search`** — query → ranked results. Default `web` channel for
  `fire_query`.
* **`/extract`** — URL → markdown + raw_content. Used by the extraction
  cascade (Path D) and by `fire_query` to enrich web results with
  real-page markdown instead of a 200-char snippet.
* **`/crawl`** — URL → recursive crawl (depth-limited). Used by Path C
  when every built-in route misses but the company has a canonical
  careers URL.
* **`/map`** — URL → sitemap-like flat URL list. Cheaper than `/crawl`
  when the sitemap is enough.

Every endpoint returns `[]` / `None` on any failure (4xx/5xx, timeout,
rate limit, missing key). Callers degrade silently — Tavily is never
load-bearing.

## When Tavily fires

Call sites, in priority order (top-to-bottom = cheapest-first):

| Site | Flag | Default | Notes |
|---|---|---|---|
| Extraction Path C (`/crawl`) | `tools.tavily_enabled` + key | ON when key present | Fires only when every built-in route (`/jobs`, `/careers`, …) misses. |
| Extraction Path D (`/extract`) | `tools.tavily_enabled` + key | ON when key present | Pre-cleans the careers page for the LLM probe. |
| `fire_query` web channel (`/search` + `/extract`) | `tools.tavily_enabled` + key | ON when key present | Only when the task's `channel` is `google` / `duckduckgo` / `web`. |
| Boot-decomposition fresh-news probe (`/search`) | `AGENT_TAVILY_BOOT_DECOMP` | **OFF** | One call per unfamiliar seed company (no probe row in the last 14 d). |
| `fire_query` augmentation (`/search`) | `AGENT_TAVILY_FIRE_QUERY_AUGMENT` | **OFF** | One call per seed query with historical `yield_count < 2`. |

Every call site emits an `audit.write("tavily.called" | "tavily.skipped", {reason})`
row. The skip reason is one of:

* `no_key` — the user has no Tavily key of their own in settings (there
  is no installation-wide key; `TAVILY_API_KEY` is ignored).
* `cost_cap` — reserved for a future per-dollar cap.
* `budget_exhausted` — the per-tick cap was reached.
* `cache_hit` — a probe row already exists for this company in the
  14 d window.
* `feature_flag_off` — the site's flag is off.
* `rate_limit` — 429 from Tavily or the local token bucket denied.

Grep `agent_audit_entries` for `event IN ('tavily.called', 'tavily.skipped')`
to build a decision tree from the logs.

## How to enable the new call sites

Both are default-off until cost-per-call telemetry is in hand. Set the
env vars (e.g. in `.env`):

```sh
AGENT_TAVILY_BOOT_DECOMP=true
AGENT_TAVILY_FIRE_QUERY_AUGMENT=true
AGENT_TAVILY_TICK_CALL_CAP=20
```

The per-tick cap (`AGENT_TAVILY_TICK_CALL_CAP`) is a hard ceiling
enforced by `TickTavilyBudget` in `core/agents/tavily_gate.py`;
scheduler budgets (wall / tokens / HTTP) remain authoritative — the
per-tick cap is a narrow second gate specific to Tavily's cost.

Restart the API container for env changes to take effect:

```sh
docker compose restart api
```

The coordinator's boot log will emit exactly one
`tavily.ready {source: "user", key_hint}` or
`tavily.unavailable {reason, detail}` event per start so you can confirm
whether the owning user has a key.

## Expected cost under default flags

With both feature flags **off** (the default):

* Path C / Path D only fire when deterministic extraction misses
  (~10–20 % of companies on average).
* `fire_query` web channel only fires when a task's `channel` is
  `google` / `duckduckgo` / `web` — driven by the operator's seed
  query mix.
* Boot decomposition and seed-query augmentation are silent.

Typical daily call count for a candidate-mode hunt (1 session / day,
~200 tasks):

| Site | Calls / day | Unit cost | Daily cost |
|---|---|---|---|
| Path C | 20–40 | $0.005 | $0.10–$0.20 |
| Path D | 10–20 | $0.005 | $0.05–$0.10 |
| `fire_query` web | 0–20 | $0.005 | $0.00–$0.10 |
| **Total** | **30–80** | | **$0.15–$0.40** |

With **both new flags on**:

| Site | Calls / day | Unit cost | Daily cost |
|---|---|---|---|
| Boot fresh-news | 20–50 (one per new company) | $0.005 | $0.10–$0.25 |
| Fire-query augment | up to `AGENT_TAVILY_TICK_CALL_CAP × ticks` | $0.005 | $0.10–$2.00 |
| **Total (including defaults)** | **50–150+** | | **$0.25–$2.40** |

Actual prices vary by Tavily plan. Update `TAVILY_COST_PER_CALL_USD`
in `web/src/components/agent/ToolStatusBlock.tsx` if your plan
differs — the UI computes cost client-side from call count only.

## Telemetry

Live telemetry lives on `/agent` (the Overview tab) in the "Tools
status" block. The backend serves the metrics from a Redis hash:

```
GET /agent/tools/tavily/metrics
→ {
    name: "tavily",
    status: "ready" | "not_configured",
    source: "user" | null,
    detail: null | "Web search is off: add your own Tavily API key ...",
    flags: { tavily_enabled, boot_decomp, fire_query_augment, tick_call_cap },
    metrics: { calls, errors, tokens_out, latency_ms_p50, last_called_at }
  }
```

The hash key is `hireex:tool:tavily.search:metrics`; writes happen via
the `@instrument("tavily.search")` decorator on
`TavilyWebSearch.search`. Mirrors the pattern T-505 introduced for
`hireex:proc:*:metrics`.

## Rollback / kill switch

The tool is always safe to disable:

* Remove the user's key from their settings — every call site emits a
  `tavily.skipped {reason: "no_key"}` event and falls back to
  non-Tavily branches.
* Set `AGENT_TAVILY_BOOT_DECOMP=false` / `AGENT_TAVILY_FIRE_QUERY_AUGMENT=false`
  to turn off just the new sites without affecting Path C / Path D.
* Set `AGENT_TAVILY_TICK_CALL_CAP=0` to reject every Tavily call at the
  per-tick budget gate while leaving the adapter constructible (useful
  for a kill-switch rollout).

The extraction cascade fallback order A → B → C(Tavily) → D is
unaffected by T-507 — the new sites are additive.
