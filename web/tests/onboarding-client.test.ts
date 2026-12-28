import { afterEach, describe, expect, it, vi } from "vitest";

import {
  OnboardingRequestError,
  commitOnboarding,
  extractOnboarding,
  getOnboardingStatus,
  getStoredModel,
  parseStoredModel,
  resetOnboarding,
  skipOnboarding,
} from "@/lib/onboarding";

function hangingFetch() {
  return vi.fn(
    (_input: RequestInfo | URL, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () =>
          reject(new DOMException("aborted", "AbortError")),
        );
      }),
  );
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("bounded onboarding requests", () => {
  it("test_status_commit_skip_and_reset_time_out_at_fifteen_seconds", async () => {
    vi.useFakeTimers();
    const fetchMock = hangingFetch();
    vi.stubGlobal("fetch", fetchMock);

    const status = getOnboardingStatus().catch((error: unknown) => error);
    const commit = commitOnboarding({ complete: false }).catch((error: unknown) => error);
    const skip = skipOnboarding(["sources"]).catch((error: unknown) => error);
    const reset = resetOnboarding().catch((error: unknown) => error);

    await vi.advanceTimersByTimeAsync(14_999);
    expect(fetchMock).toHaveBeenCalledTimes(4);

    await vi.advanceTimersByTimeAsync(1);
    for (const result of await Promise.all([status, commit, skip, reset])) {
      expect(result).toBeInstanceOf(OnboardingRequestError);
      expect((result as OnboardingRequestError).status).toBe(0);
      expect((result as OnboardingRequestError).code).toBe("timeout");
    }
  });

  it("test_external_abort_is_not_reported_as_a_timeout", async () => {
    const fetchMock = hangingFetch();
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();

    const result = getOnboardingStatus(controller.signal).catch((error: unknown) => error);
    controller.abort();

    const error = (await result) as Error;
    expect(error.name).toBe("AbortError");
    expect(error).not.toBeInstanceOf(OnboardingRequestError);
  });

  it("test_loc_shaped_422_field_errors_are_preserved", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            detail: {
              error: "onboarding_invalid",
              errors: [
                {
                  loc: ["skills", 0],
                  msg: "String should have at most 200 characters",
                  type: "string_too_long",
                },
              ],
            },
          }),
          { status: 422, headers: { "content-type": "application/json" } },
        ),
      ),
    );

    const error = (await commitOnboarding({ complete: false }).catch(
      (caught: unknown) => caught,
    )) as OnboardingRequestError;
    expect(error.fieldErrors).toEqual([
      {
        loc: ["skills", 0],
        msg: "String should have at most 200 characters",
        type: "string_too_long",
      },
    ]);
    expect(error.errors).toEqual([]);
  });

  it("test_422_detail_errors_are_preserved_for_specific_messages", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            detail: {
              error: "onboarding_limits",
              errors: [
                {
                  code: "text_too_large",
                  message: "Pasted text must be 10 MiB or smaller.",
                  file: null,
                },
              ],
            },
          }),
          { status: 422, headers: { "content-type": "application/json" } },
        ),
      ),
    );

    const error = (await extractOnboarding({ text: "x" }).catch(
      (caught: unknown) => caught,
    )) as OnboardingRequestError;
    expect(error).toBeInstanceOf(OnboardingRequestError);
    expect(error.status).toBe(422);
    expect(error.errors).toEqual([
      {
        code: "text_too_large",
        message: "Pasted text must be 10 MiB or smaller.",
        file: null,
      },
    ]);
  });
});

describe("remote CV consent error", () => {
  it("test_remote_cv_consent_required_422_surfaces_code_without_retry", async () => {
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        calls += 1;
        return new Response(
          JSON.stringify({
            detail: {
              error: "remote_cv_consent_required",
              detail: "consent required",
            },
          }),
          { status: 422, headers: { "content-type": "application/json" } },
        );
      }),
    );

    const error = (await extractOnboarding({ text: "x" }).catch(
      (caught: unknown) => caught,
    )) as OnboardingRequestError;
    expect(error).toBeInstanceOf(OnboardingRequestError);
    expect(error.status).toBe(422);
    expect(error.code).toBe("remote_cv_consent_required");
    expect(calls).toBe(1);
  });
});

describe("stored model for step 1", () => {
  const view = {
    provider: "own_key",
    model: "synthetic-model-1",
    local_base_url: null,
    num_ctx: 4096,
    reasoning: "off",
    api_key_configured: true,
    updated_at: "2026-12-08T08:00:00.123456Z",
  };

  it("reads the public destination and exact settings revision", () => {
    expect(parseStoredModel(view)).toEqual({
      provider: "own_key",
      model: "synthetic-model-1",
      updated_at: view.updated_at,
      remote: true,
    });
    // The result carries no key-shaped field, whatever the view holds.
    expect(Object.keys(parseStoredModel({ ...view, api_key: "synthetic-key" }) ?? {})).toEqual([
      "provider",
      "model",
      "remote",
      "updated_at",
    ]);
    expect(
      parseStoredModel({ ...view, provider: "local", local_base_url: "http://localhost:11434" })
        ?.remote,
    ).toBe(false);
    expect(parseStoredModel({ ...view, provider: "apple_local", model: null })?.remote).toBe(
      false,
    );
    // An own key without a stored key is not a usable model.
    expect(parseStoredModel({ ...view, api_key_configured: false })).toBeNull();
    // Nothing stored: known, and nothing leaves the device.
    expect(parseStoredModel({ ...view, provider: "none", model: null })).toBeNull();
    // Anything that is not the settings view is unknown, never "nothing stored".
    expect(parseStoredModel({ ok: true })).toBeUndefined();
    expect(parseStoredModel(null)).toBeUndefined();
  });

  it("uses the effective OpenRouter model supplied by the server for legacy settings", () => {
    const model = "deepseek/deepseek-v4.1-flash-1017";
    expect(parseStoredModel({ ...view, model })).toEqual({
      provider: "own_key", model, updated_at: view.updated_at, remote: true,
    });
    expect(parseStoredModel({ ...view, model, updated_at: null })).toBeUndefined();
    expect(parseStoredModel({ ...view, model: null })).toBeUndefined();
  });

  it("test_get_stored_model_is_best_effort_and_never_throws", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify(view), { status: 200 })),
    );
    expect((await getStoredModel())?.provider).toBe("own_key");

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("{}", { status: 500 })),
    );
    expect(await getStoredModel()).toBeUndefined();

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("network down");
      }),
    );
    expect(await getStoredModel()).toBeUndefined();
  });

  it.each([
    "own_key",
    "huggingface",
    "cloudflare_workers_ai",
    "openai_compatible",
    "anthropic_compatible",
  ])("classifies the saved %s destination as remote without returning credentials", (provider) => {
    const target = parseStoredModel({
      ...view,
      provider,
      custom_base_url: "https://synthetic-provider.example/v1",
      cloudflare_account_id: "a".repeat(32),
      api_key: "synthetic-key-must-not-escape",
    });
    expect(target).toEqual({
      provider,
      model: "synthetic-model-1",
      updated_at: view.updated_at,
      remote: true,
      ...(provider === "cloudflare_workers_ai" ? { cloudflare_account_id: "a".repeat(32) } : {}),
      ...(["openai_compatible", "anthropic_compatible"].includes(provider)
        ? { custom_base_url: "https://synthetic-provider.example/v1" }
        : {}),
    });
    expect(parseStoredModel({ ...view, provider, api_key_configured: false })).toBeNull();
  });

  it.each(["local", "apple_local"])(
    "recognises only the known local destination %s as local",
    (provider) => {
      expect(parseStoredModel({
        ...view,
        provider,
        local_base_url: "http://localhost:11434",
        api_key_configured: false,
      })).toEqual({ provider, model: "synthetic-model-1", remote: false });
    },
  );

  it.each([
    { provider: "new_cloud_provider" },
    { provider: "openai-ish" },
    { provider: "apple_local_unrecognised" },
    { provider: "ollama" },
    { provider: "on_device" },
    { provider: 7 },
    { api_key_configured: "true" },
    { updated_at: null },
    { updated_at: "invalid" },
  ])("keeps malformed or unrecognised settings unknown: %j", (override) => {
    expect(parseStoredModel({ ...view, ...override })).toBeUndefined();
  });

  it("treats missing local configuration as unconfigured, not a usable local target", () => {
    expect(parseStoredModel({ ...view, provider: "local", model: null })).toBeNull();
    expect(parseStoredModel({ ...view, provider: "local", local_base_url: null })).toBeNull();
    expect(parseStoredModel({ ...view, provider: "local", local_base_url: "" })).toBeNull();
  });

  it("reads settings without writing keys and preserves an aborted read as unknown", async () => {
    const fetchMock = vi.fn<
      (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>
    >(async () => new Response(JSON.stringify(view), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();
    expect(await getStoredModel(controller.signal)).toEqual({
      provider: "own_key", model: "synthetic-model-1", remote: true, updated_at: view.updated_at,
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/llm/settings");
    expect(init?.method ?? "GET").toBe("GET");
    expect(init?.body).toBeUndefined();
    expect(init?.cache).toBe("no-store");
    expect(init?.signal).toBe(controller.signal);

    vi.stubGlobal("fetch", vi.fn(async () => {
      throw new DOMException("aborted", "AbortError");
    }));
    controller.abort();
    expect(await getStoredModel(controller.signal)).toBeUndefined();
  });

  it("test_extract_body_without_a_provider_carries_no_provider_key", async () => {
    const bodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        bodies.push(JSON.parse(String(init?.body)));
        return new Response(JSON.stringify({ initialized: false, needs_onboarding: true }), { status: 200 });
      }),
    );
    await extractOnboarding({ text: "x" });
    expect(bodies).toEqual([{ text: "x" }]);
  });

  it("sends consent only in the explicit extraction request, without provider reset fields", async () => {
    const bodies: Record<string, unknown>[] = [];
    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      bodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      return new Response(JSON.stringify({ initialized: false, needs_onboarding: true }), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = {
      text: "synthetic CV",
      confirm_remote_cv: true as const,
      remote_cv_consent_for: {
        provider: "own_key", model: "synthetic-model-1", updated_at: "2026-12-08T08:00:00.123456Z",
      },
    };
    await extractOnboarding(request);
    expect(bodies).toEqual([request]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
