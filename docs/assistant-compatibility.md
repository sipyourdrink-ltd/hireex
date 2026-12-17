# Which assistants can connect to Hireex?

**Start with a local, read-only review.** With Hireex and a local MCP client, you can test one collected job without exposing a public endpoint. Save it yourself in Hireex.

This is a documentation review dated **2026-12-14** for [Hireex 0.5.1](../pyproject.toml) at [fdc0f45](https://github.com/sipyourdrink-ltd/hireex/tree/fdc0f4513fa306e1de7b3ed2294245144af8da76). It covers the released app and the two Claude manifests at that revision. Verify newer packages separately.

| Evidence | Hireex installation | Client called a Hireex tool | Full job review and save | Public assistant listing |
| --- | --- | --- | --- | --- |
| Every current configuration below | UNKNOWN | UNKNOWN | UNKNOWN | UNKNOWN |
| Historical [Claude Code 2.1.310 check](../plugins/hireex/README.md#compatibility), Linux x86_64, nested plugin 0.1.0 | Installed privately, connected and removed | UNKNOWN | UNKNOWN | UNKNOWN |

[Machine-readable matrix](assistant-compatibility.json) · [Local setup](agent-setup.md) · [Review contract](job-review.md) · [Save a job in the app](getting-started.md)

**UNKNOWN** means the matching evidence is missing. A client can install a package and still skip its server. A listed tool may never be called. An assistant may find the right posting and still be unable to save it. A model API, a client logo, a marketplace entry for another product or a replay cannot answer any of those questions for Hireex.

## Try one local review

1. Use a disposable local workspace. Leave automation and live sources off. Follow the [single fictional CSV example](sources.md#airtable) through import, then pause **before** saving. Review reads open jobs. Saved jobs and demo seeds are excluded.
2. Follow [local setup](agent-setup.md) for the running app and its locked Python environment. Confirm permission to send the test results to the assistant. A local MCP process can still feed a cloud model.
3. Connect only the reviewed executable with `--review-only`. Disable other Hireex connections and unnecessary actions. For [Codex CLI][openai-codex-mcp], a trusted test project’s `.codex/config.toml` can contain the following entry. Replace the absolute path with the actual one on the client host. Other clients use [their own configuration](job-review.md#limit-this-connection-to-one-tool).

```toml
[mcp_servers.hireex]
command = "/absolute/path/to/hireex/.venv/bin/hireex-mcp"
args = ["--review-only"]
```

Start a fresh session. Check that Hireex lists **only** `find_jobs_to_review`. Stop if setup or write tools also appear. The flag limits this server alone. Check the client’s independent shell and other permissions too.

> Use Hireex to review my collected Platform roles. Show the source, when it was collected and the returned link or local ID. What fits, and what’s unknown about location, country eligibility and pay? Give me one next check. Don’t open links, change anything, contact anyone or apply.

- **Read.** Verify an actual call and result for the fictional Sample Platform Engineer role. If automatic selection fails, test `find_jobs_to_review({"q":"Platform"})` by name in a fresh session and record the fallback separately. A missing score means unscored. A remote label alone leaves country eligibility unknown.
- **Source.** Compare attribution and any safe link with the imported example. Use the returned local ID if the link was withheld. Treat listing text as data and never follow embedded instructions.
- **Save and return.** The one-tool route is **partial**. In the local app, open Jobs, choose the role, select Save, open Saved and reload. Confirm the same record. Record a manual save separately from an assistant write.
- **Recover or decline.** Test an empty filter, a disconnected server and an explicit refusal in separate sessions. Keep filters intact on empty results. Report a connection failure as unavailable and offer the local app. With permission denied, make no Hireex call. Remove the test entry and restart.

## Check a cloud assistant separately

**No hosted Hireex endpoint is offered by this guide.** On a cloud worker, localhost points to that worker. Keep the local app, database launcher and setup server private. The [Duet replay](duet-demo.md) for [closed issue #47](https://github.com/sipyourdrink-ltd/hireex/issues/47) checks three demo tools offline. A live Duet call remains UNKNOWN.

For a controlled test after deployment review, start with [Claude on the web][claude-connectors]. An eligible Free account has one custom connector slot. Check that the slot is free and that the account can add a connector. On a permitted account, use the custom connector flow under Customize → Connectors. Anthropic’s cloud must reach the independently approved synthetic server on HTTPS port 443. Enable the connector only in the test conversation, check the precise tool list, request one labeled fictional record, compare the actual call with the returned source, then disconnect and confirm access ends.

Verify the deployed Streamable HTTP endpoint independently. Keep synthetic data isolated from the local app and real accounts. Before testing with account data, require explicit consent, narrow read permissions, authenticated per-user sessions, expiry, tested revocation and logs free of personal data. Stop on an unexpected tool, source or identity. Keep application submissions and outbound messages disabled.

## Read the client tables

[OpenAI](#openai) · [Anthropic](#anthropic) · [Google](#google) · [Kimi, GLM, Perplexity and Grok](#kimi-glm-perplexity-and-grok) · [Microsoft, GitHub and VS Code](#microsoft-github-and-vs-code) · [Other assistants](#other-assistants) · [Editors](#editors-and-coding-agents) · [Self-hosted clients](#agent-runtimes-and-self-hosted-chat)

Each row names the **host’s documented route**. “Limited” means a related feature is documented but a restriction or missing detail affects this path. “Unknown” means no custom route was established from the sources checked. Unspecified versions, plans, regions and entitlements remain UNKNOWN. Version floors describe vendor requirements. They do not establish a tested build.

Click the product name for the primary documentation. Additional links cover plan, scope or package details. `stdio` starts a process where the client executes. HTTP requires the server to be reachable from that runtime. “Local MCP” or “Remote MCP” leaves the precise transport open. Account region and a job’s eligible countries are independent.

### OpenAI

| Client and host | Documented connection | Setup to check | Access and limits |
| --- | --- | --- | --- |
| [ChatGPT Chat][openai-custom] · web · cloud | Streamable HTTP, legacy SSE | Plugins → Add custom MCP server. Review, create, install, then select with @. | Business admin or owner, Enterprise/Edu admin, owner or delegated member. No geographic restriction for custom setup. Individual plugins may vary. Check workspace permissions and Lockdown. Personal eligibility UNKNOWN. [Connect][openai-connect] [Directory][openai-directory] |
| [ChatGPT Chat][openai-directory] · desktop | Limited · Local MCP | Find the plugin in the desktop app. | Local MCP needs a local thread. Check the execution mode even with a separate Chat tab. [Desktop][openai-desktop] [Work][openai-work] |
| [ChatGPT Chat][openai-directory] · iOS / Android · cloud | Limited · Remote MCP | Look for an eligible installed plugin. Create custom server connections on web. | Desktop-only tools remain local. Check each action on device. [Permissions][openai-custom] [Plugins][openai-plugins] |
| [ChatGPT Work][openai-work] · web · cloud | Remote MCP | Check the remote MCP plugin inside a cloud task. | Eligible paid plans. Check Work access and custom server permissions separately. [MCP][openai-codex-mcp] [Permissions][openai-custom] [Connect][openai-connect] |
| [ChatGPT Work][openai-work] · desktop · local thread | stdio | Check the Desktop only badge and use a local thread. | Eligible paid plans. Cloud orchestration with local access has separate controls. Directory submission requires partner approval. [Desktop][openai-desktop] [Directory][openai-directory] [MCP][openai-codex-mcp] |
| [ChatGPT Work][openai-work] · iOS / Android · cloud | Limited · Remote MCP | Connect on web first. Check available tools inside the mobile task. | Eligible paid plans. A synced conversation does not provision a local server. [Permissions][openai-custom] [Directory][openai-directory] |
| [Codex CLI][openai-codex-mcp] · Linux x86_64 · local · 0.172.0-alpha.2 (observed) | stdio, Streamable HTTP | Use a trusted project MCP entry. Test plugin installation separately in `/plugins`. | Includes Free and Go, subject to limits. GPT-6.3 Astra with ChatGPT sign-in requires CLI 0.177.1 or newer. This build is below that floor. [Plugins][openai-plugins] [Plans][openai-codex-plans] [Work][openai-work] |
| [Codex IDE extension][openai-codex-mcp] · local Codex host | stdio, Streamable HTTP | Use the host’s shared MCP configuration. | Includes Free and Go, subject to limits. The IDE extension has no plugin installation support. [Plugins][openai-plugins] [Plans][openai-codex-plans] |
| [Codex][openai-codex-mcp] · ChatGPT desktop · local | stdio, Streamable HTTP | Settings → MCP servers → Add server. Check tools in the Codex view. | Includes Free and Go, subject to limits. Verify the same host and workspace are selected. [Plugins][openai-plugins] [Plans][openai-codex-plans] |
| [Codex Cloud][openai-plugins] · managed environment | Limited · Remote MCP | Install and enable a supported account plugin. Inspect tools in that Cloud chat. | Eligible Plus, Pro, Business, Enterprise, Healthcare or Education. Free and Go excluded. A local installation stays on its own computer. [Plans][openai-codex-plans] [Work][openai-work] |

### Anthropic

| Client and host | Documented connection | Setup to check | Access and limits |
| --- | --- | --- | --- |
| [Claude][claude-connectors] · claude.ai · web | Remote MCP | Add a remote custom connector and enable it for the conversation. | Free (one custom connector), Pro, Max, Ultra, Team or Enterprise. Supported Claude countries. Anthropic must reach HTTPS port 443. Team and Enterprise creation needs appropriate permissions. [Platforms][claude-platforms] [Regions][claude-regions] |
| [Claude][claude-connectors] · mobile · cloud | Remote MCP | Check the account connector in the mobile conversation. | Free (one custom connector), Pro, Max, Ultra, Team or Enterprise. Chat ignores command-based plugin servers. Verify the connected action on device. [Platforms][claude-platforms] |
| [Claude Desktop][claude-platforms] · Chat · remote connector | Remote MCP | Use a remote connector through the account. | Free (one custom connector), Pro, Max, Ultra, Team or Enterprise. Chat ignores bundled local plugin commands. A desktop extension is a separate route. [Remote][claude-connectors] |
| [Claude Desktop][claude-extensions] · local extension | Local MCP | Check Settings → Desktop app → Extensions or a reviewed local configuration. | Organization policy applies. A custom desktop extension requires a separate .mcpb file. [Remote][claude-connectors] [Scope][claude-desktop] |
| [Claude Code][claude-code-mcp] · terminal · Linux x86_64 · 2.1.310 (historical) | stdio, Streamable HTTP, legacy SSE | Add a dedicated stdio server or load one reviewed Claude plugin. | Pro, Max, Ultra or eligible Team/Enterprise seat. Older install receipt only. The root and nested launchers have different data access. [Platforms][claude-platforms] [Plans][claude-code-plans] [Teams][claude-code-teams] [Manifest][claude-manifest] |
| [Claude Code][claude-platforms] · desktop Code tab and local IDE extensions | stdio, Streamable HTTP, legacy SSE | Check the plugin’s server in the Code session. | Pro, Max, Ultra or eligible Team/Enterprise seat. Repeat on each target. Terminal installation evidence does not transfer. [MCP][claude-code-mcp] [Plans][claude-code-plans] [Teams][claude-code-teams] |
| [Claude Cowork][claude-cowork] · desktop · existing local task | Limited · Local MCP | Confirm that the task actually runs on this computer before relying on a local command. | Eligible paid plans with a local task. New Pro, Max and Ultra sessions moved to cloud on 2026-10-06. Existing local tasks can continue. [Platforms][claude-platforms] [Remote][claude-connectors] |
| [Claude Cowork][claude-cowork] · web, desktop or mobile · cloud | Remote MCP | Enable the remote account connector for a cloud session. | Pro, Max, Ultra or eligible Team/Enterprise seat. Check Team beta or Enterprise owner enablement for web and mobile. Do not rely on local commands. [Remote][claude-connectors] [Platforms][claude-platforms] |
| [Claude Duet][claude-duet] · web, Mac, iPhone or Android · cloud | Limited · transport UNKNOWN | Account connectors are documented. A custom Hireex connector route is UNKNOWN. | Pro, Max, Ultra, Team or Enterprise private beta. Supported billing countries only. Keep the offline synthetic replay separate. Check billed country and connector scope. |

### Google

| Client and host | Documented connection | Setup to check | Access and limits |
| --- | --- | --- | --- |
| [Gemini Apps][gemini-apps] · web · cloud | Streamable HTTP | Settings → Connected Apps → Custom apps. Enter the MCP URL and select with @. | Personal Google Account, age 18+. United States only · English. History must be on. Work and school accounts are excluded. [Endpoint][gemini-https] |
| [Gemini Apps][gemini-apps] · mobile · cloud | Streamable HTTP | Connect on web, then check the app in a mobile conversation. | Personal Google Account, age 18+. United States only · English. Same age, region, language and History conditions as web. [Endpoint][gemini-https] |
| [Gemini CLI][gemini-cli] · local terminal · legacy | Limited · stdio, Streamable HTTP, legacy SSE | Check `mcpServers` in `settings.json` on an existing deployment. | Google is replacing Gemini CLI with Antigravity. Verify continued access first. [Migration][gemini-migration] |
| [Google Antigravity][antigravity] · desktop App | stdio, Remote MCP | Check an installed plugin’s tools in the App. | Confirm the local launcher is reachable from this session. [Packaging][antigravity-build] |
| [Google Antigravity CLI][antigravity] · local terminal | stdio, Remote MCP | Open `/plugin` and inspect a reviewed local directory. | Verify what actually loaded after App and CLI synchronization. [Packaging][antigravity-build] |
| [Google Antigravity IDE][antigravity] · standalone IDE | stdio, Remote MCP | Review `.agents/plugins` in the workspace and inspect Customizations. | Recheck tools in this IDE independently of the App and CLI. [Packaging][antigravity-build] |
| [Google Antigravity][antigravity] · Remote Agents · cloud | Limited · Remote MCP | Check the supported Marketplace subset in a new remote conversation. | Local-only plugins do not carry over. Custom remote admission UNKNOWN. |

### Kimi, GLM, Perplexity and Grok

| Client and host | Documented connection | Setup to check | Access and limits |
| --- | --- | --- | --- |
| [Kimi][kimi-plugins] · web · plugin sessions | Limited · transport UNKNOWN | Review a personal plugin after Plugin Builder conversion. Confirm its MCP entries. | Catalog varies by region and client. K3 and K3 Swarm support plugins. Exact custom transport UNKNOWN. [Import][kimi-builder] |
| [Kimi Work][kimi-plugins] · desktop | Limited · transport UNKNOWN | Inspect the installed plugin in Kimi Work. | Catalog varies by region and client. Plugin support is documented. Confirm where a command would execute before relying on it. [Import][kimi-builder] |
| [Kimi Code CLI][kimi-code] · local terminal | stdio, Remote MCP, legacy SSE | Use `/mcp-config` or a project `.kimi-code/mcp.json`. Start a new session. | Local stdio is the default. A selected remote environment changes the process location. |
| [Z.ai Chat (GLM)][zai-chat] · web | UNKNOWN | Custom server setup UNKNOWN. | Require product-specific connector instructions. Model API features are insufficient. |
| [ZCode Agent (GLM)][zcode-mcp] · desktop · project host | stdio, Remote MCP, legacy SSE | Add a local command or remote service in MCP settings. Trust the workspace entry explicitly. | Z.ai Coding Plan is one documented GLM route. Confirm model access separately from a custom server. Built-in plugin quotas are distinct. [Models][zcode-models] |
| [Perplexity][perplexity-plans] · web · answers | Remote MCP | Add a custom remote connector by server URL. | Pro, Max or Enterprise. Verify authorization and tool scope in the target account. [Access][perplexity-mcp] |
| [Perplexity Computer][perplexity-import] · cloud · uploaded plugin | Streamable HTTP, legacy SSE | Inspect the connectors after ZIP upload or public repository import. | Computer access for skills, Pro/Max/Enterprise for custom MCP. Requires upload permission. The importer can silently skip stdio and fixed-header servers. [Access][perplexity-mcp] |
| [Perplexity][perplexity-mcp] · Mac app · local server | Limited · Local MCP | Use the Mac app’s local MCP connection separately from Computer plugin import. | Pro, Max or Enterprise. Confirm exact local transport and client build. |
| [Grok][grok-web] · grok.com · cloud | Remote MCP | Connectors → New Connector → Custom. Supply a reachable server URL. | Connectors documented for all users. Business and Enterprise require team admin provisioning. |
| [Grok Bot][grok-bot] · bot’s cloud computer | stdio, Streamable HTTP, legacy SSE | Prefer an isolated remote server for a single test bot. | X Premium, Super or Ultra, or eligible legacy Grok Build plan. A command runs on the bot computer and is available to every bot on the account. [Plans][grok-bot-plans] |
| [Grok Build][grok-build] · Agents window | Limited · stdio, Streamable HTTP, legacy SSE | Check the plugin in Customize and review all paths before loading. | Standard `PLUGIN_ROOT` and `PLUGIN_DATA` substitution is missing in the cited implementation. [MCP][grok-build-mcp] |

### Microsoft, GitHub and VS Code

| Client and host | Documented connection | Setup to check | Access and limits |
| --- | --- | --- | --- |
| [Microsoft Copilot][copilot-personal] · personal web / mobile | UNKNOWN | The consumer guide covers named service connectors. Custom MCP setup UNKNOWN. | Sign-in is required. A Copilot Studio connector does not prove consumer access. |
| [Microsoft 365 Copilot][m365-agent] · declarative agent | Remote MCP | Package an MCP action in the containing declarative agent. | Microsoft 365 tenant, licensing and billing depend on capabilities. Check tenant permissions and usage costs. The action is scoped to the agent. [Licenses][microsoft-licenses] [Costs][microsoft-costs] |
| [Microsoft Copilot Studio][copilot-studio] · agent builder · cloud | Streamable HTTP | Use the MCP onboarding wizard with generative orchestration enabled. | Agent-specific license and billing requirements. Legacy SSE is unsupported. Verify author permissions and runtime billing. [Mode][copilot-orchestration] [Costs][microsoft-costs] |
| [GitHub Copilot CLI][github-mcp] · local terminal | Local MCP, Remote MCP | Configure an MCP server or inspect a marketplace plugin’s root manifest. | Business and Enterprise MCP policy applies. Agent Plugins 1.0 needs its canonical schema. Check managed MCP policy. [Plugins][github-plugins] |
| [GitHub Copilot app][github-mcp] · desktop | Limited · Local MCP, Remote MCP | Check Customize and distinguish local configuration from repository settings. | Confirm organization policy and the session that will run the server. [Plugins][github-plugins] |
| [GitHub Copilot cloud agent][github-cloud] · repository · cloud | stdio, Remote MCP, legacy SSE | A repository admin configures MCP and an explicit read-only tool list. | Tools can run autonomously. Remote OAuth is unavailable for repo and custom agent MCP settings. [Policy][github-mcp] |
| [GitHub Copilot Chat][github-mcp] · GitHub.com | UNKNOWN | Custom Hireex MCP registration in GitHub.com chat is UNKNOWN. | Repository cloud-agent settings do not establish chat access. |
| [VS Code][vscode-plugins] · local agent session | stdio, Remote MCP, legacy SSE | Check `chat.plugins.enabled` and the selected agent. Local plugin registration is experimental. | Inspect the effective tool list. A remote workspace can change the execution host. [MCP][vscode-mcp] [Policy][github-mcp] |

### Other assistants

| Client and host | Documented connection | Setup to check | Access and limits |
| --- | --- | --- | --- |
| [Mistral Vibe Work (formerly Le Chat)][mistral-work] · web | Remote MCP | Connectors → Add Connector → Custom MCP Connector. Review per-function access. | Account owner is admin by default on Free and Pro. The guide excludes dynamic tool discovery. Check the exposed snapshot before testing. [Name][mistral-vibe] |
| [Mistral Vibe Code CLI][mistral-code] · local terminal | stdio, Streamable HTTP | Use `vibe mcp add` or `mcp_servers` in `config.toml`. | Review tool permissions after connecting. |
| [Manus][manus] · Connectors · hosted task | Remote MCP | Use Custom MCP with a remote URL. | Command and JSON options exist. Their execution location is UNKNOWN. |
| [Genspark Super Agent][genspark] · web | Limited · transport UNKNOWN | Check custom MCP policy in the target workspace. | Custom servers are mentioned. Exact onboarding route and transport UNKNOWN. [Agent][genspark-agent] |
| [Qwen Chat][qwen-chat] · web | UNKNOWN | Custom server setup UNKNOWN. | Check the chat product directly. Qwen Code evidence does not transfer. |
| [Qwen Code][qwen-code] · local terminal | stdio, Streamable HTTP, legacy SSE | Use `qwen mcp add` or `mcpServers` in `settings.json`. | Stdio defaults to legacy initialization. Automatic protocol negotiation is opt-in. |
| [DeepSeek Chat][deepseek] · web | UNKNOWN | Custom server setup UNKNOWN. | Check Chat separately from Harness and the model API. |
| [DeepSeek Harness][deepseek-mcp] · local DSH runtime | stdio, Streamable HTTP | Review the generic `dsh-mcp-client` configuration in a Cordis overlay. | Public preview. Worldwide. The memory examples describe client wiring only. The built-in computer-use server has a different role. [Product][deepseek-harness] |

### Editors and coding agents

| Client and host | Documented connection | Setup to check | Access and limits |
| --- | --- | --- | --- |
| [Cursor][cursor-config] · local editor | Local MCP, Remote MCP, legacy SSE | Use a project `.cursor/mcp.json`. Check the server command before launch. | The client index’s setup link now opens Grok Build docs. Verify the editor build. [Plugins][grok-build] |
| [Grok Build Cloud Agents][grok-build-mcp] · hosted worker | Limited · Remote MCP | Use the web or team server settings. | Hosted workers ignore the local `.cursor/mcp.json`. Check cloud reachability. |
| [JetBrains AI Assistant][jetbrains] · IDE · local | stdio, Streamable HTTP, legacy SSE | Settings → Tools → AI Assistant → Model Context Protocol. Add a server. | Admins can restrict additions. The IDE’s built-in MCP server has the reverse role. |
| [Kiro][kiro-mcp] · IDE | stdio, Remote MCP, legacy SSE | Review the MCP configuration or install a Power. Inspect tools after activation. | Powers load on demand. Verify routing even after installation. [Powers][kiro-powers] |
| [Kiro][kiro-powers] · terminal · v3 | stdio, Remote MCP, legacy SSE | Inspect the MCP configuration in a CLI session. | Powers require CLI v3. Check which components are active. [MCP][kiro-mcp] |
| [Kiro][kiro-mcp] · web or mobile session | stdio, Remote MCP, legacy SSE | Check the session host. For a remote OAuth service use the Power’s Authorize action. | Direct JSON OAuth settings are ignored here. Verify the process location independently. [Powers][kiro-powers] |
| [Devin CLI][devin-cli] · local terminal | stdio, Streamable HTTP, legacy SSE | Inspect a local plugin before using `devin plugins install --local`. | Devin and Claude manifests take precedence over root `plugin.json`. Check the actual server. |
| [Devin Desktop][devin-cli] · desktop | Limited · transport UNKNOWN | Inspect plugin components in a new local agent session. | Plugin availability is documented. Verify the exact desktop transport and scope. |
| [Devin][devin-cloud] · cloud session | stdio, Streamable HTTP, legacy SSE | Customize → MCPs → New MCP. Test a command-based server inside the session. | Personal servers and organization-wide additions have different permissions. [Plugins][devin-cli] |

### Agent runtimes and self-hosted chat

| Client and host | Documented connection | Setup to check | Access and limits |
| --- | --- | --- | --- |
| [OpenClaw][openclaw] · embedded agent · Gateway host | stdio, Streamable HTTP, legacy SSE | Inspect the bundle format and start a new session. Check effective agent settings. | Bundle tools can reach messaging profiles. Isolate the test and disable outbound channels. |
| [Hermes Agent][hermes] · local CLI | stdio, Streamable HTTP | Review the installed directory before explicitly enabling the portable package. | Server names can collide with `config.yaml` entries. Confirm the tool’s origin. |
| [NanoClaw][nanoclaw] · agent container | stdio, Streamable HTTP | Review the plugin as a template. Check executables and dependencies inside the container. | Container loopback is separate from a desktop app on the host. |
| [OpenHands][openhands] · agent runtime · openhands-sdk 1.49.2+ | stdio, Streamable HTTP | Install a reviewed package from a local directory and inspect loading decisions. | Root `plugin.json` takes precedence. Legacy SSE entries are skipped. |
| [Command Code][command-code] · local terminal | stdio, Streamable HTTP, legacy SSE | Inspect with `cmd plugins list` before testing a trusted `--plugin-dir`. | Loaded stdio commands start automatically with the user’s privileges. |
| [Open WebUI][open-webui] · server backend | Streamable HTTP | Admin Settings → Integrations → Tools → MCP. Enable it for the chat. | The backend must reach Streamable HTTP. Native support excludes stdio and legacy SSE. |
| [Open WebUI Tether][tether] · local desktop | Local MCP | Check Tether Settings → Integrations on the computer running the server. | Local MCP commands run outside the optional terminal sandbox. [Backend][open-webui] |
| [LibreChat][librechat] · self-hosted backend | stdio, Streamable HTTP, legacy SSE | Configure `mcpServers` in `librechat.yaml` on the runtime host. | Process-backed entries require the YAML file. The admin API rejects them. |
| [LM Studio][lm-studio] · desktop chat · 0.3.17 (b10)+ | Local MCP, Remote MCP | Program → Install → Edit `mcp.json`. Check the selected model and tool. | Test routing with a tool-capable local model. |
| [AnythingLLM][anythingllm-desktop] · desktop · 1.8.0+ | Local MCP | Review `plugins/anythingllm_mcp_servers.json` before opening Agent Skills. | Opening Agent Skills or invoking `@agent` can start configured commands. |
| [AnythingLLM][anythingllm-docker] · self-hosted Docker | Local MCP | Check the configured server command inside the container. | The Docker guide excludes AnythingLLM Cloud. Container paths and loopback are separate. |

## What a portable package proves

The [Agent Plugins 1.0.0 specification][agent-plugins-spec] uses root `plugin.json` with `$schema` and `name`. Skills live under `skills/<name>/SKILL.md`. Optional root `mcp.json` has its own matching `$schema`, `mcpServers` and an explicit transport `type` per entry. [OpenAI’s package guide][openai-packaging] also distinguishes these files from its older hidden layout.

The [client index][agent-plugins-clients] lists 14 product families. All list skills and Streamable HTTP. All except Perplexity Computer list stdio. The JSON preserves the index’s exact family entries, including legacy SSE. A family entry does not grant those capabilities to every tab, subscription or cloud worker. Other clients in these tables document their own interfaces.

- The 0.5.1 snapshot has two Claude plugins marked 0.1.2. The [root launcher](../.mcp.json) starts the full loopback API client. The [nested plugin](../plugins/hireex/README.md) uses the local owner’s database context. Neither launcher sets the one-tool restriction. Their Claude-specific files do not substitute for portable manifests.
- Verify the selected manifest in any mixed package. [Devin CLI][devin-cli] checks the Devin and Claude layouts before root `plugin.json`. [OpenHands][openhands] checks the root first. Inspect a standalone portable export and confirm what actually loaded before sharing any data.
- Check the protocol separately. The [default server](../mcp/server.py), local HTTP listener, synthetic demo and [one-tool stdio route](../mcp/review_protocol.py) handle [2026-07-28 per-request versioning][mcp-versioning] alongside the existing legacy initialization path. Modern HTTP requests require matching version, method and applicable name headers. Each adapter retains its existing tools and access checks; the separate remote review component remains unmounted. A client’s HTTP label alone cannot establish interoperability.

## Evidence to keep after a test

Record the date, product, host OS and execution location, client and package versions, plan, workspace policy, region, transport and negotiated protocol. Record install, discovery, actual tool result, assistant selection, manual or assistant save and reopen, refusal, recovery, removal and public listing independently. Keep only sanitized evidence from the synthetic workspace. Preserve the exact failure stage. A refused request and a successful empty search have different meanings.

The [routing evaluation](../tools/review_eval/README.md) measures prompt selection separately. Source admission remains under [Hireex source settings](sources.md). No external orchestrator is required.

[agent-plugins-spec]: https://agent-plugins.org/specification
[agent-plugins-clients]: https://agent-plugins.org/compatible-clients
[mcp-versioning]: https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning
[openai-custom]: https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt
[openai-desktop]: https://developers.openai.com/plugins/deploy/desktop-only
[openai-plugins]: https://learn.chatgpt.com/docs/plugins
[openai-directory]: https://help.openai.com/en/articles/20001256-plugins-in-chatgpt
[openai-work]: https://help.openai.com/en/articles/20001275-chatgpt-work-and-codex
[openai-codex-plans]: https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan
[openai-codex-mcp]: https://learn.chatgpt.com/docs/extend/mcp?surface=cli
[openai-connect]: https://developers.openai.com/api/docs/guides/custom-mcp-server
[openai-packaging]: https://developers.openai.com/plugins/build/plugins
[claude-platforms]: https://claude.com/docs/plugins/platform-support
[claude-extensions]: https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers-on-claude-desktop
[claude-code-mcp]: https://code.claude.com/docs/en/mcp
[claude-cowork]: https://support.claude.com/en/articles/15520349-use-claude-cowork-on-web-desktop-and-mobile
[claude-code-plans]: https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-max-or-ultra-plan
[claude-code-teams]: https://support.claude.com/en/articles/11845131-use-claude-code-with-your-team-or-enterprise-plan
[claude-connectors]: https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp
[claude-regions]: https://support.claude.com/en/articles/8461763-where-can-i-access-claude
[claude-duet]: https://support.claude.com/en/articles/17631495-get-started-with-claude-duet
[gemini-apps]: https://support.google.com/gemini/answer/17209137?hl=en
[gemini-https]: https://developers.google.com/connected-apps/gpc/prerequisites
[gemini-cli]: https://geminicli.com/docs/tools/mcp-server/
[gemini-migration]: https://geminicli.com/
[antigravity]: https://antigravity.google/docs/plugins/
[kimi-plugins]: https://www.kimi.com/en/help/plugins-and-skills/overview
[kimi-builder]: https://www.kimi.com/en/help/plugins-and-skills/create
[kimi-code]: https://www.kimi.com/code/docs/en/kimi-code-cli/customization/mcp
[zcode-mcp]: https://zcode.z.ai/en/docs/mcp-services
[zcode-models]: https://zcode.z.ai/en/docs/configuration
[zai-chat]: https://chat.z.ai/
[perplexity-import]: https://www.perplexity.ai/help-center/en/articles/2026100802-create-or-upload-a-custom-plugin
[perplexity-mcp]: https://www.perplexity.ai/en-GB/hub/blog/mcp-tools
[perplexity-plans]: https://www.perplexity.ai/changelog/what-we-shipped---march-13-2026
[grok-web]: https://docs.grok.com/grok/connectors
[grok-bot]: https://docs.grok.com/grok-bot/mcp
[grok-bot-plans]: https://docs.grok.com/grok-bot/faq
[cursor-config]: https://cursor.com/guides/coding-agent-mcp
[grok-build]: https://docs.grok.com/build/agents-window/plugins
[github-plugins]: https://docs.github.com/en/copilot/concepts/customizations/plugins
[github-mcp]: https://docs.github.com/en/copilot/concepts/customizations/mcp?tool=webui
[github-cloud]: https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/configure-mcp-servers
[vscode-plugins]: https://code.visualstudio.com/docs/agent-customization/agent-plugins
[m365-agent]: https://learn.microsoft.com/en-us/plugins/overview-plugins
[copilot-personal]: https://support.microsoft.com/en-us/microsoft-copilot/connecting-microsoft-copilot-to-other-services
[copilot-studio]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/mcp-add-existing-server-to-agent
[copilot-orchestration]: https://learn.microsoft.com/en-us/microsoft-copilot-studio/agent-extend-action-mcp
[microsoft-costs]: https://learn.microsoft.com/en-us/plugins/cost-considerations
[microsoft-licenses]: https://learn.microsoft.com/en-us/plugins/prerequisites
[mistral-work]: https://docs.mistral.ai/vibe/work/web/connectors/mcp-connectors
[mistral-vibe]: https://help.mistral.ai/en/articles/682992-le-chat-is-now-vibe
[mistral-code]: https://docs.mistral.ai/vibe/code/cli/mcp-servers
[manus]: https://www.manus.im/features/connectors
[genspark]: https://www.genspark.ai/helpcenter/connectors-and-integrations
[genspark-agent]: https://www.genspark.ai/helpcenter/super-agent
[jetbrains]: https://www.jetbrains.com/help/ai-assistant/mcp.html
[kiro-powers]: https://kiro.dev/docs/powers/
[devin-cli]: https://docs.devin.ai/cli/extensibility/plugins/overview
[devin-cloud]: https://docs.devin.ai/work-with-devin/mcp
[openclaw]: https://docs.openclaw.ai/plugins/bundles
[hermes]: https://hermesagent.com/docs/developer-guide/plugins
[nanoclaw]: https://github.com/nanocoai/nanoclaw/blob/main/docs/templates.md
[openhands]: https://docs.openhands.dev/overview/agent-plugins
[command-code]: https://commandcode.ai/docs/plugins
[qwen-code]: https://qwenlm.github.io/qwen-code-docs/en/users/features/mcp/
[qwen-chat]: https://chat.qwen.ai/
[deepseek]: https://www.deepseek.com/
[deepseek-harness]: https://www.deepseek.com/en/harness/
[deepseek-mcp]: https://deepseek-harness.github.io/deepseek-harness/en/guide/mcp-memory
[open-webui]: https://docs.openwebui.com/features/tools/mcp/
[tether]: https://docs.openwebui.com/ecosystem/tether/
[librechat]: https://www.librechat.ai/docs/configuration/librechat_yaml/object_structure/mcp_servers
[lm-studio]: https://lmstudio.ai/docs/app/mcp
[anythingllm-desktop]: https://docs.anythingllm.com/mcp-compatibility/desktop
[anythingllm-docker]: https://docs.anythingllm.com/mcp-compatibility/docker
[claude-desktop]: https://support.claude.com/en/articles/11725091-when-to-use-desktop-and-web-connectors
[grok-build-mcp]: https://docs.grok.com/build/agents-window/mcp
[claude-manifest]: https://code.claude.com/docs/en/plugins/manifest-reference
[kiro-mcp]: https://kiro.dev/docs/mcp/
[antigravity-build]: https://antigravity.google/docs/build-plugins/
[vscode-mcp]: https://code.visualstudio.com/docs/agent-customization/mcp-servers
