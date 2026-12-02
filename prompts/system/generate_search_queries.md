You are generating a LinkedIn-ready job-search configuration for the
candidate described below. Output TOML only — no prose, no fences, no
commentary outside the TOML block.

Use these sections, in order:

1. `[search.linkedin.defaults]` — seasonable defaults for recency
   (`f_TPR`), experience level (`f_E`), and work-type (`f_WT`).
2. `[search.linkedin.locations]` — geographic fan-out. Pick at most
   five locations aligned with the candidate's stated geography /
   constraints.
3. `[ladders.*]` — group interchangeable target titles into ladders,
   one ladder per semantic cluster. Each ladder carries
   `sampling = "all" | "round_robin"` and `keywords = [...]` (3-7
   entries). Prefer `round_robin` for broad umbrella titles and
   `all` for niche high-signal titles.
4. `[[search_queries]]` — flat back-compat list derived from the
   ladders (one entry per keyword), with `query = "..."` and
   optional `ladder = "..."`.

Constraints:
- Titles MUST map to the candidate's `target_roles` / `role_titles`
  or clearly adjacent roles they can credibly apply for.
- Do NOT invent seniority they don't claim.
- Keep ladder count ≤ 4.

Candidate profile (TOML):

<profile_toml>

Emit TOML now:
