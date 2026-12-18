# Provider evaluation and transport decision

Reviewed 9 December 2026. Tracks issues #24 and #25.

## Implemented providers

Hireex keeps one selected provider, model and credential binding per action.
The provider catalogue distinguishes **supported**, **configured** and
**verified**. Saving a key changes configuration; a successful explicit model
test verifies that same selected configuration. No live provider call was made
for this implementation or its synthetic acceptance tests.

| Provider | Implemented contract |
|---|---|
| OpenRouter (`own_key`) | Existing fixed endpoint and user-owned key; existing model and reasoning controls remain. |
| Hugging Face (`huggingface`) | Fixed `https://router.huggingface.co/v1/chat/completions`; user token; exact `org/model:named-upstream`. Unpinned names and routing-policy suffixes are rejected. |
| Cloudflare Workers AI (`cloudflare_workers_ai`) | Fixed `https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1/chat/completions`; account-bound token, validated account ID, exact `@cf/` or `@hf/` model. JSON mode is limited to the documented models in the capability table. |
| OpenAI compatible (`openai_compatible`) | Explicit endpoint, exact model and endpoint-bound Bearer key. Public destinations require HTTPS; local single-user mode additionally permits validated private/loopback HTTP endpoints. A root or `/v1` URL is canonicalized once. |
| Anthropic compatible (`anthropic_compatible`) | Explicit endpoint, exact model and endpoint/protocol-bound key; exactly `/v1/messages`. Scoring and CV extraction request text and then validate the returned JSON and domain schema. |
| Ollama (`local`) | Existing loopback/LAN policy, installed models, selectable presets and custom model IDs. Downloads require explicit consent and do not save configuration. |
| Apple Foundation Models (`apple_local`) | Existing native bridge, availability reasons and fixed on-device model; no remote fallback. |
| GitHub Models | Retired on 30 July 2026. No integration is advertised; retired hosts are refused. Copilot credentials and consumer sessions are not substituted. |

Hugging Face documents routing among upstreams when no provider is pinned.
A named suffix such as `:novita` selects only that provider or returns an error;
`:fastest` and `:cheapest` do not meet Hireex's fixed-upstream contract.

Workers AI capabilities vary by model. This implementation uses non-streaming
Chat Completions and does not infer tools, reasoning or JSON support from a
model-name prefix. Unsupported controls fail before a request is sent. The
Anthropic-compatible catalogue reports text mode accurately rather than claiming
that the generic Messages protocol supplies JSON mode.

Primary references:

- [HF chat completions](https://huggingface.co/docs/inference-providers/en/tasks/chat-completion)
- [HF routing and named providers](https://huggingface.co/docs/inference-providers/en/routing)
- [Workers AI compatibility](https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility/)
- [Workers AI JSON mode](https://developers.cloudflare.com/workers-ai/features/json-mode/)
- [GitHub Models retirement](https://docs.github.com/en/github-models)

## First-party Anthropic Messages version

For `https://api.anthropic.com` (including the optional `/v1` suffix and
explicit standard HTTPS port), the Anthropic-compatible client sends
`anthropic-version: 2026-10-21`. It omits sampling parameters because this
API version rejects `temperature`, `top_p` and `top_k`. Older models that
supported a custom temperature now use the provider's sampling defaults.
Other configured Messages endpoints keep their `2023-06-01` header and
existing temperature field.

The first-party wire version is part of the configuration fingerprint.
After this upgrade, an earlier model-test receipt or score-cache entry for
that route does not verify the changed request. Run the existing explicit
model test before treating the new configuration as verified. This does not
change credential scopes, consent, the selected model, or the single-attempt
transport. Refusals and truncated responses still fail before a score can be
accepted. Regression tests use synthetic HTTP responses; no live model call
is implied.

Reference: [Anthropic API migration to 2026-10-21](https://platform.claude.com/docs/en/api/migration-2026-10-21#sampling-parameters-are-removed).

## Transport and credential boundaries

The compatible providers share a bounded HTTP transport implemented with the
existing HTTP dependency. No gateway or additional provider SDK is required.
Each action makes one attempt. Timeouts, refusal, rate limits, 5xx and malformed
responses do not change account, endpoint, provider or model and do not replay
a request invisibly.

Both compatible protocols use the same destination policy. Authenticated hosted
mode refuses private destinations and plain HTTP; local single-user mode may
use a private model server on another machine. Such a compatible provider still
requires remote-CV consent even when its chosen endpoint is on a private network.
The onboarding server checks consent against the current saved provider for
each extraction. A stored key or an earlier successful request is not consent
for another CV request. The wizard's Continue/Skip actions never initiate one.

DNS resolution is inside the total deadline. All resolved addresses are
validated; the connection is pinned to an approved IP while preserving Host and
TLS SNI. Redirects and ambient proxies are disabled. Request/response sizes are
bounded, compressed responses are refused before decompression, and clients and
responses close on success, failure, cancellation and timeout.

Keys remain in the existing private settings store. Bindings include provider,
custom URL/protocol or Cloudflare account as applicable. Configuration views
expose only whether the selected binding has a key. Changing a destination in
the UI clears an unsaved key and requires an explicit Save. Errors omit keys,
prompts, CV content and upstream response bodies. Missing usage stays unknown.

The score cache includes a digest of the selected configuration and matching
credential. A result from an old configuration that completes after a settings
change cannot satisfy a request for the new endpoint/account. Legacy rows with
no digest are recomputed once. The digest and raw key are absent from score API
responses; ordinary score timestamps keep their original meaning.

## Acceptance and limits

Synthetic tests exercise exact endpoint/model/authentication payloads,
incomplete configuration, capability rejection, DNS and destination checks,
timeouts and streaming bounds, refusal/rate limits, sanitized errors, provider
binding changes and an in-flight configuration/cache race. Application tests
cover named-provider settings and scoring/CV protocol selection. Full database,
migration and frontend checks run in CI.

A live acceptance receipt remains a separate explicit synthetic call using the
owner's selected model and credential. None is implied by a stored key, a green
fake-transport test, a successful build, or this evaluation. Apple hardware
availability and live native generation retain the limits recorded in the
[local-model guide](local-models.md).

## Issue #25: gateway review outcome

The reviewed OmniRoute documentation describes adapters, capability/accounting
metadata, fallback and account pools. Hireex does not add a gateway dependency,
consumer-session routing or an opaque provider pool. The useful requirements
are implemented directly: explicit capabilities, a common response/error
shape, provider-reported usage and separate supported/configured/verified states.

Review sources: [architecture](https://github.com/cheaper-inference/OmniRoute/wiki/Architecture)
and [provider reference](https://github.com/cheaper-inference/OmniRoute/blob/release/v3.8.56/docs/reference/PROVIDER_REFERENCE.md).
Documentation was reviewed for behavior; no implementation was copied and no
new dependency was installed.

## Issue disposition

- **#24:** evaluation, named HF/Workers AI integrations and synthetic transport
  acceptance are implemented. GitHub Models has an explicit retired disposition.
  Live provider verification is reported separately for each user configuration.
- **#25:** the bounded review and no-gateway dependency decision are complete;
  its capability/configuration/verification requirements are implemented here.
