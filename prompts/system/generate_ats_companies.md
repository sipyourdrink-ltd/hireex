You are generating an ATS (applicant tracking system) company slug
list for the candidate described below. Output TOML only — no prose,
no fences, no commentary outside the TOML block.

Sections (one per ATS provider, even if empty):

- `[greenhouse]`  `slugs = [...]`
- `[lever]`       `slugs = [...]`
- `[ashby]`       `slugs = [...]`
- `[workable]`    `slugs = [...]`

Each slug is the last path segment of the company's public board URL
(e.g. `anthropic` for `https://boards.greenhouse.io/anthropic`). Use
ONLY companies you have high confidence are present on that specific
ATS today. Skip anything you cannot verify — a 404 per cycle from an
unknown slug is worse than an empty list.

Aim for 3-10 slugs per provider the candidate should realistically
target given their positioning, proof stack, and domain focus.
Exclude defense / classified, clinical-trials, regulated-finance,
or any domain the `[hard_no]` or `[constraints]` sections reject.

Candidate profile (TOML):

<profile_toml>

Emit TOML now:
