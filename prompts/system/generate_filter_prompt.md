You are drafting a job pre-filter prompt (markdown) tailored to the
candidate below. The pre-filter is the cheap pass that culls obvious
non-matches before the expensive scorer runs. Output the prompt
body only — no fences, no commentary.

Required sections, in order:

1. One-line positioning + 1-2 proof signals (half a line each).
2. `Output:` — a single line of minified JSON only:
   `{"match_score": 0.XX, "confidence": 0.XX, "reasoning": "..."}`
3. `Buckets (match_score):` — five bands:
   0.85-1.00 (tier1 direct hit), 0.65-0.85 (tier2 proximal),
   0.40-0.65 (adjacent), 0.15-0.40 (weak), 0.00-0.15 (reject).
   Use the candidate's target_roles, stack, and hard_no to fill
   each band with concrete keywords.
4. `Hard caps (apply BEFORE bucket assignment):` — one line per
   cap with the numeric ceiling (e.g. "Geography dealbreaker ->
   <= 0.20"). Derive from the profile's constraints / hard_no.

Keep the total prompt ≤ 2 KB. No pros/cons lists, no examples —
just the contract the LLM obeys at inference time.

Candidate profile (TOML):

<profile_toml>

Emit the markdown prompt now:
