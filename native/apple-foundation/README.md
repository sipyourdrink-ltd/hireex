# Apple Foundation Models for Hireex

This adapter runs Apple's system text model on the Mac. It handles both CV
extraction and job matching through the same completion protocol. No OpenRouter
key is required. Model availability depends on Apple Intelligence being enabled
and its model download finishing, not just on an executable existing.

## 1. Build on the Mac

Use macOS 26 or later, an Apple Intelligence compatible Mac, and Xcode 26 or later
with its command line tools selected. From the Hireex repository root:

```sh
swift build --package-path native/apple-foundation -c release
native/apple-foundation/.build/release/hireex-apple-foundation --check
```

The check returns `{"available":true,"version":1}` when ready. It never generates
text. An unavailable response includes a reason such as `intelligence_disabled`
or `model_not_ready`. Enable Apple Intelligence in System Settings and wait for
the model to finish downloading before retrying.

## 2a. Hireex runs natively on this Mac

The backend discovers this package's release binary automatically. Select **On
device (Apple)** in settings and save. For an installed binary elsewhere, set
`HIREEX_APPLE_LOCAL_BIN` to its absolute path or put `hireex-apple-foundation` on
the backend process's `PATH`.

## 2b. Hireex runs in Docker on this Mac

Foundation Models cannot run inside the Linux container. Run the small companion
on the Mac and configure Hireex to reach it. Install the repository's Python
dependencies first with `uv sync --frozen`.

Choose a random shared token once (for example, `openssl rand -hex 32`), then set
the same value in both processes without committing it to the repository:

```sh
# Mac terminal; HIREEX_APPLE_LOCAL_TOKEN contains your generated token.
export HIREEX_APPLE_LOCAL_TOKEN
uv run python -m app.apple_foundation_bridge --host 0.0.0.0 --port 11435
```

In the Hireex container environment, set:

```text
HIREEX_APPLE_LOCAL_URL=http://host.docker.internal:11435
HIREEX_APPLE_LOCAL_TOKEN=<the same token>
```

The supplied `compose.lite.yml` already passes both variables through to the
backend. Set them in its environment or `.env` file, then recreate the Hireex
service. For a different Compose file, pass both variables explicitly through
the service's `environment`. The bridge
uses loopback by default; the explicit wildcard bind above allows Docker Desktop
to reach it and requires a token of at least 32 characters. Limit network access
to your own machine with the Mac firewall. Do not expose this listener on the
public internet. HTTPS can be used behind a trusted private reverse proxy.

The backend only accepts private or loopback companion destinations, validates
the address immediately before connecting, refuses redirects, and ignores proxy
environment variables. The endpoint is administrator configuration and is not
editable in the per-user settings form. Hosted multiuser Hireex keeps this
provider disabled.

## Model and limitations

The model ID is always `apple-foundation-model`; it refers to the OS supplied
system model. A DeepSeek/Ollama model name does not choose a different Apple
model. Reasoning-depth controls do not apply to this provider.

The native program takes one JSON request on stdin and emits one JSON record on
stdout. The response envelope contains a `content` string, so arbitrary job-score
and profile objects can be returned. JSON mode is validated before returning a
result; the application still validates the task-specific schema. Model refusals,
invalid JSON, unavailable models, context overflow, process errors and timeouts
are reported as failures. The client never falls back to a paid/cloud provider.

Apple models have a relatively small context window. A long CV or posting may
exceed it; shorten the input or explicitly select an Ollama model with a larger
context. Tokens and cost remain unknown when the OS does not report them.

`--check` and HTTP `GET /health` test readiness. `POST /complete` generates text.
The HTTP companion only invokes the native adapter, requires its configured
bearer token on both routes, and accepts one generation at a time. It does not
persist prompts or generated content and disables access logs. An existing
`HIREEX_APPLE_LOCAL_BIN` pointing at an older `auto-extract-swift` program must be
updated to this versioned protocol; a profile-only response is rejected.

## Validation

The Python adapter and companion tests use synthetic executable fixtures and an
in-process HTTP transport. CI uses a macOS 26 Intel runner to compile and link
separate `arm64` and `x86_64` executables against the selected macOS SDK (26 or
later). Both builds require the real Foundation Models framework, and CI verifies
the resulting architectures with `lipo` before running the Intel executable's
`--check` readiness protocol. An unavailable device is a valid readiness result;
the unsupported-platform fallback is not accepted.

This CI gate checks ARM compilation/linking and the native protocol on Intel. It
does not execute the ARM binary, and it does not prove live Foundation Models
generation. Those checks require a supported Apple silicon Mac with Apple
Intelligence ready. The Intel runner avoids the hosted ARM capacity constraint
without removing either architecture's compiler checks.

Primary API references:

- [SystemLanguageModel availability](https://developer.apple.com/documentation/foundationmodels/systemlanguagemodel)
- [LanguageModelSession](https://developer.apple.com/documentation/foundationmodels/languagemodelsession)
- [GenerationOptions](https://developer.apple.com/documentation/foundationmodels/generationoptions)
- [Context window guidance](https://developer.apple.com/documentation/technotes/tn3193-managing-the-on-device-foundation-model-s-context-window)
