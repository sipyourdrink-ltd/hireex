/**
 * OpenRouter model price helper (MT-44, MT-135).
 *
 * Server-component fetch with a 5-minute cache via Next.js `revalidate`
 * (was 1h pre-MT-135). Returns `{ modelId: ModelPrice | null }` for the
 * subset of model IDs supplied by the caller. `null` is the explicit
 * "rates unknown" sentinel — distinct from a real $0.0000 — so the
 * calculator can show "estimate paused" during an OR outage instead of
 * pretending the call costs nothing (and reporting bogus 100% margin).
 *
 * The OR `/api/v1/models` response uses `pricing.prompt` /
 * `pricing.completion` in USD per 1 token (e.g. 0.000001 = $0.001/1k).
 * We normalise to $/1k here.
 */

export type ModelPrice = {
  prompt: number; // USD per 1 000 prompt tokens
  completion: number; // USD per 1 000 completion tokens
};

// MT-135: callers must distinguish "rates unknown" from "rates are zero".
export type ModelPriceMap = Record<string, ModelPrice | null>;

export type ModelPricesResult = {
  prices: ModelPriceMap;
  /** ISO-8601 fetch timestamp; `null` when the upstream failed. */
  lastFetchedAt: string | null;
  /** `true` when the upstream returned an error / threw. */
  upstreamFailed: boolean;
};

type ORModel = {
  id: string;
  pricing?: {
    prompt?: string | number | null;
    completion?: string | number | null;
  } | null;
};

type ORResponse = {
  data?: ORModel[];
};

// MT-135: shorter TTL + tag so the admin "Refresh prices" action can
// bust the cache on demand via `revalidateTag(OR_MODELS_TAG)`.
const OR_REVALIDATE_S = 300;
export const OR_MODELS_TAG = "or-models";

const OR_API = "https://openrouter.ai/api/v1/models";

/** Pull the OR catalog; on any failure return `[]` + `upstreamFailed=true`
 *  so the caller can switch listed models to the "rates unknown" sentinel. */
async function fetchOpenRouterCatalog(): Promise<{
  models: ORModel[];
  upstreamFailed: boolean;
}> {
  try {
    const res = await fetch(OR_API, {
      next: { revalidate: OR_REVALIDATE_S, tags: [OR_MODELS_TAG] },
      headers: { Accept: "application/json" },
    });
    if (!res.ok) return { models: [], upstreamFailed: true };
    const json = (await res.json()) as ORResponse;
    return { models: json.data ?? [], upstreamFailed: false };
  } catch {
    return { models: [], upstreamFailed: true };
  }
}

/** Convert OR's per-token USD rate to per-1k tokens; `null`/missing → 0. */
function normalisePrice(raw: string | number | null | undefined): number {
  return raw != null ? Number(raw) * 1000 : 0;
}

/**
 * Fetch current per-token rack rates from OpenRouter for the requested
 * model IDs.
 *
 * @param modelIds - Set of OR model slugs to resolve (e.g.
 *   `"anthropic/claude-sonnet-4-6"`).
 * @returns `{prices, lastFetchedAt, upstreamFailed}` — `prices` maps
 *   each model id to a `{prompt, completion}` pair OR `null` (rates
 *   unknown). The caller renders a paused-estimate banner when any
 *   surfaced model is `null` or `upstreamFailed` is `true`.
 */
export async function fetchModelPrices(
  modelIds: string[],
): Promise<ModelPricesResult> {
  const { models, upstreamFailed } = await fetchOpenRouterCatalog();

  const wanted = new Set(modelIds);
  const out: ModelPriceMap = {};

  for (const m of models) {
    if (!wanted.has(m.id)) continue;
    out[m.id] = {
      prompt: normalisePrice(m.pricing?.prompt),
      completion: normalisePrice(m.pricing?.completion),
    };
  }

  // MT-135: missing models on a successful fetch are zero-rated (we
  // genuinely got the catalog and the model isn't listed), but a fully
  // failed upstream surfaces `null` so the calculator pauses estimates
  // rather than rendering "100% margin" against zero cost.
  const fallback: ModelPrice | null = upstreamFailed
    ? null
    : { prompt: 0, completion: 0 };
  for (const id of modelIds) {
    if (!(id in out)) out[id] = fallback;
  }

  return {
    prices: out,
    lastFetchedAt: upstreamFailed ? null : new Date().toISOString(),
    upstreamFailed,
  };
}
