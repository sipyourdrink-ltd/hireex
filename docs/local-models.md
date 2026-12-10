# Local models in Hireex

Choose a provider in **Settings → AI and models**. Changes to the provider,
model and address take effect only after **Save**. **Test model** checks the
saved configuration. Switching the draft provider keeps each draft's model
separate; an OpenRouter model name is never used as the Apple model.

## Ollama

Enter the address reachable **from the Hireex server**. `localhost` inside a
container means that container. For Ollama running on a Mac host with Docker
Desktop, use `http://host.docker.internal:11434` and configure Ollama to accept
the container connection according to its [network documentation](https://docs.ollama.com/faq).

The picker combines four suggested models with the models reported by that
endpoint's [`GET /api/tags`](https://docs.ollama.com/api/tags). A custom model ID
can also be entered. Refresh the list after changing the address.

| Model | Approximate download | Suggested use |
| --- | ---: | --- |
| [`qwen2.5:1.5b-instruct`](https://ollama.com/library/qwen2.5:1.5b-instruct) | 986 MB | Smallest option; conservative starting point when memory is limited or unknown |
| [`qwen3:4b-instruct`](https://ollama.com/library/qwen3:4b-instruct) | 2.5 GB | Balanced starting point, approximately 8 GB or more on the Ollama host |
| [`qwen2.5:7b-instruct`](https://ollama.com/library/qwen2.5:7b-instruct) | 4.7 GB | Optional larger model, approximately 16 GB host memory |
| [`qwen2.5:14b-instruct`](https://ollama.com/library/qwen2.5:14b-instruct) | 9 GB | Optional larger model, approximately 24–32 GB host memory |

These are practical starting points, not performance guarantees. Download size
is not runtime memory use. Context length and concurrent applications matter.
Hireex measures the memory visible to **its server/container**, which can differ
from both the browser computer and the Ollama computer. It keeps all options
visible and never chooses the largest model just because memory is available.

The exact `qwen3:4b-instruct` tag selects Qwen's non-thinking Instruct-2507
variant. The plain `qwen3:4b` tag selects a different variant. All four curated
tags list Apache 2.0 metadata in the registry; details were checked on
2026-12-09. No quality ranking on Hireex CV/job data has been measured.

**Download selected model** downloads onto the Ollama server at the address
currently shown in the form. It does not save settings or change the active
provider. A download may take several minutes; after it finishes, click
**Save**, then **Test model**. If the request times out, refresh the list before
retrying: Ollama may have continued the download.

Scoring requests use Ollama JSON mode and a bounded output budget; application
validation still checks the returned scoring/extraction fields. The local
server address remains restricted to local/private destinations. No cloud key
is sent to Ollama. "Local" identifies the configured server: it may be the
Hireex host or another private-network machine, rather than the browser device.

## Apple Foundation Models

Apple uses the fixed `apple-foundation-model` identifier. A supported Mac with
Apple Intelligence enabled and downloaded model assets is required. The
settings panel probes actual readiness and shows the reason if unavailable.
Selecting Apple never makes a Linux container itself an Apple runtime.

The repository includes a native Swift adapter and an optional Mac companion
for a Hireex server running in Docker. See
[the Apple adapter setup](../native/apple-foundation/README.md). The companion
address and token are explicit server environment settings, not browser
credentials. Cloud keys remain private and are not sent to Apple.

CI compiles the native adapter for ARM and Intel against the real Apple SDK,
then runs the readiness protocol on Intel. It does not execute the ARM binary
or prove live generation on an Apple Intelligence ready Mac. A successful
readiness probe is also separate from a successful CV or scoring request. Long
inputs can exceed the native context window; the adapter reports that failure
without silently truncating the source or falling back to a cloud model.

## Reading a CV

The onboarding wizard reads the actual model saved in Settings. It names that
destination before extraction; changing an unsaved form does not redirect it.
Only a confirmed Ollama or Apple selection permits automatic reading on the
upload step. An unknown, failed or incomplete settings read does not send the CV.

A remote provider requires a fresh consent check and an explicit **Read my CV**
action. Consent is consumed when that attempt starts, including on failure, and
is cleared when leaving the step. **Continue** and **Skip** save entered fields
without starting extraction. Explicit **No model** keeps this workflow manual;
it does not erase a separately saved model or key. See the
[privacy policy](legal/privacy.md) for the distinction between local processing
and the selected provider's own data policies.

## Selection decision

The 2026-12-09 `/decide` fast-path comparison favored a short curated list plus
installed/custom models over installed-only choices, benchmarking before
shipping, or keeping a single recommendation. The installed list describes the
configured server, while presets make a fresh installation usable. Memory is
advisory. A model that fails the application's structured-output checks should
lose its recommendation until corrected; the picker must never overwrite a
saved custom choice or save a provider as a side effect of a download.
