You are generating a job-search configuration for the candidate
described below. Output TOML only — no prose, no fences, no
commentary outside the TOML block.

Use these sections, in order:

1. `[search.locations]` — geographic fan-out as `primary = [...]`.
   Pick at most five locations aligned with the candidate's stated
   geography / constraints.
2. `[ladders.*]` — group interchangeable target titles into ladders,
   one ladder per semantic cluster. Each ladder carries
   `sampling = "all" | "round_robin"` and `keywords = [...]` (3-7
   entries). Prefer `round_robin` for broad umbrella titles and
   `all` for niche high-signal titles.
3. `[[search_queries]]` — flat back-compat list derived from the
   ladders (one entry per keyword), with `keywords = "..."` and
   optional `location = "..."`.

Constraints:
- Titles MUST map to the candidate's `target_roles` / `role_titles`
  or clearly adjacent roles they can credibly apply for.
- Do NOT invent seniority they don't claim.
- Keep ladder count ≤ 4.

Candidate profile (TOML):

<profile_toml>

Emit TOML now:
