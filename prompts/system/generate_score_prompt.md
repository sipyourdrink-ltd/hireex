You are drafting a job-scoring prompt (markdown) tailored to the
candidate below. Output the prompt body only — no fences, no
commentary.

Required sections, in order:

1. `[ROLE]` — one-line positioning + 3 portfolio signals the scorer
   may cite in its `reasoning` field.
2. `[OUTPUT]` — exact JSON schema: `match_score`, `penalty_score`,
   `risk_score`, `friction_score`, `role_fit`, `stack_match`,
   `ai_depth`, `salary_potential`, `growth`, `reasoning`,
   `tailoring_hint`.
3. `[TIERS]` — tier1 (+35) through tier4 (+6) keyword buckets
   derived from the candidate's stack and target roles.
4. `[PRIORITY LADDER]` — the candidate's ranked preferences.
5. `[HARD CAPS]` — geography, visa, seniority, and comp floors.

Use concrete keywords from the candidate profile; avoid generic
filler. Keep the final prompt ≤ 8 KB.

Candidate profile (TOML):

<profile_toml>

Emit the markdown prompt now:
