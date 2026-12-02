// MT-06 ships, MT-08 owns, MT-18 moved copy into locale catalogs
// MT-25 Lever 4+5: adds match_index_low + post_apply_* keys → 14 total.
//
// 14 approved upsell-anchor *keys* — the canonical list of scenarios
// that may receive an `<UpgradeAnchor>`. Strings now live in
// `web/messages/<lang>/app.json` under the `anchors` namespace; this
// module stays the single source of truth for the *scenario keys* so
// every consumer (MT-06, MT-08, snapshot tests) can refer to a stable,
// typed identifier without depending on the catalog itself.
//
// Hard rules for the catalog strings (audited by
// `tests/snapshot/test_anchor_copy_locales.py`):
//
//   1. ≤120 characters per string (English baseline; localised copy may
//      drift up to ~150 to accommodate inflection in RU/ES).
//   2. No exclamation marks.
//   3. No imperative leads ("Try …" / "Get …" / "Buy …").
//   4. Future-positive framing — never threats, never FOMO, never
//      "AI is taking your job".

/** Anchor scenario keys. Each value indexes into the
 *  `app.anchors` namespace in `web/messages/<lang>/app.json`. */
export type AnchorScenario =
  | "cap_hit_free_to_plus"
  | "cap_hit_plus_to_pro"
  | "cap_hit_free_to_plus_late"
  | "disabled_field_free_to_plus"
  | "disabled_field_plus_to_pro_weights"
  | "disabled_field_plus_to_pro_save"
  | "scroll_end_free_to_plus"
  | "scroll_end_plus_to_pro"
  | "pro_taster_remaining"
  | "pro_taster_exhausted"
  | "post_onboarding_free_to_plus"
  | "post_onboarding_plus_to_pro"
  | "match_index_free_to_plus"
  | "post_apply_free_to_plus";

/** Stable iteration order for snapshot tests + UI fixtures.
 *  Count must equal 14 (audited by test_upsell_copy_set.py). */
export const ANCHOR_KEYS: readonly AnchorScenario[] = [
  "cap_hit_free_to_plus",
  "cap_hit_plus_to_pro",
  "cap_hit_free_to_plus_late",
  "disabled_field_free_to_plus",
  "disabled_field_plus_to_pro_weights",
  "disabled_field_plus_to_pro_save",
  "scroll_end_free_to_plus",
  "scroll_end_plus_to_pro",
  "pro_taster_remaining",
  "pro_taster_exhausted",
  "post_onboarding_free_to_plus",
  "post_onboarding_plus_to_pro",
  "match_index_free_to_plus",
  "post_apply_free_to_plus",
] as const;

// Human-readable copy indexed by scenario key. Strings are kept here so
// the Python snapshot test (test_upsell_copy_set.py) can audit them
// without spinning up Node. Rules: ≤120 chars, no "!", no imperative leads.
export const UPSELL_COPY: Record<AnchorScenario, string> = {
  cap_hit_free_to_plus: "You've seen today's 3. Plus shows you 30 with the same effort.",
  cap_hit_plus_to_pro: "Your 30-a-day shortlist is solid. Pro removes the cap so you don't miss the one.",
  cap_hit_free_to_plus_late: "The role you'd take is in the 4th result. Plus shows it tomorrow at 06:00.",
  disabled_field_free_to_plus: "Plus owners pick which boards to scan.",
  disabled_field_plus_to_pro_weights: "Pro owners shape the scoring weights — that's how niche roles surface.",
  disabled_field_plus_to_pro_save: "Pro lets you save the search profile that finally clicked.",
  scroll_end_free_to_plus: "Plus members already filtered the next 30.",
  scroll_end_plus_to_pro: "Pro members are reading the 30 you'll see tomorrow — already scored deeper.",
  pro_taster_remaining: "You've used {used} of {total} Pro tastings this cycle. Pro removes the limit.",
  pro_taster_exhausted: "Pro tastings reset on your renewal. Pro removes the limit entirely.",
  post_onboarding_free_to_plus: "Plus runs your search twice a day so mornings start with a sharper list.",
  post_onboarding_plus_to_pro: "Pro runs the deep-stack agent overnight — most users find their best role in the first week.",
  match_index_free_to_plus: "Your Match Index is lower than typical Plus users. Plus brings ten more daily.",
  post_apply_free_to_plus: "That role scored well. Plus surfaces ten more like it tomorrow at 06:00.",
} as const;
