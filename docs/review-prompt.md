# ChatGPT web review prompt

Copy this into ChatGPT web using **GPT 6 Pro**, with the GitHub connector and the release ZIP attached. This is not a Codex or Work task. If GPT 6 Pro is unavailable, stop and report it rather than silently substituting a model.

```text
You are a senior product engineer reviewing Hireex in ChatGPT web with the GitHub connector. Review the attached source ZIP and the current sipyourdrink-ltd/hireex repository; the ZIP is authoritative if they differ. Work only from this current tree, not from any historical implementation.

Audit and improve, rather than merely describing:
1. First-run and Guided/Standard/Power usability for a tired job seeker; plain language, no shame or impossible promises.
2. Desktop/mobile/RTL UI, hierarchy, accessibility, contrast, loading/empty/error/offline states, keyboard and focus behavior, table overflow, settings and drawer consistency.
3. Match request→provider→parser→persistence→UI, partial failures/retry, score-limit semantics, per-user privacy and the versioned scoring inputs/formula.
4. Public-source adapters and the plugin interface, including whether adding a vetted source is genuinely easy. Optional plugins must default off. Do not add LinkedIn scraping: its robots policy disallows generic agents and jobs-guest. Only a separately permitted official API path may be proposed. Never add arbitrary remote-code package installation to a one-click UI.
5. Claude plugin/MCP setup, CV privacy, custom OpenAI/Anthropic-compatible endpoints, local Ollama and Apple models.
6. Demo isolation, SMTP configuration, migrations, installer, Docker, CI and secrets. No production deploy, public visibility change, paid provider call or real CV test without separate authorization.

Complete the named unfinished work, not just a review:
- Verify the loopback MCP production path, the common v2 formula version in automation, per-user scoring status and explicit remote-CV consent. Keep local/apple CV storage and both custom providers working.
- Make demo session creation bounded and reusable: no unlimited user rows, no PII/IP persistence, safe 429 behavior. Verify seeded browser entry and the read-only remote MCP surface.
- For additional job sources, use the existing SourceAdapter registry and synthetic tests. Add only permitted public/official sources, disabled by default. LinkedIn scraping is forbidden by its current robots policy; do not add it. For optional source installation, design and implement a vetted, hash-pinned allowlist with explicit confirmation and rollback; never install an arbitrary git/package input as a one-click feature.
- Verify the private GHCR image exists at the final source SHA, then local Lite same-volume restart/upgrade. No successful release is currently assumed from the existing source tag.
- Production and demo need an actual SMTP configuration check, an exact deploy dry-run, a preserved-volume backup, and an explicit owner-approved DNS/edge plan. Do not invent live URLs or deploy without that gate.

Use the GitHub connector to create a review branch and a pull request with small verified fixes; never push directly to main. Address CI and independent review findings, then merge only when both are green. If the connector cannot write or execute tests, state that limitation and provide patches instead. Never claim a test, browser check, email or provider call ran unless you actually have its result.

Output exactly:
1. Findings: severity, file:line, observed evidence.
2. Fixes: branch/PR URL and per-change rationale.
3. Verification: exact commands and results; anything unavailable marked NOT RUN.
4. Remaining blockers: exact named blockers, not vague assurances.

Done when the branch/PR exists, all available checks and independent review pass, and it is either merged to main or left open with an exact external blocker. Every change must be explained; unavailable execution is marked NOT RUN. No unverified success claim is acceptable.
```
