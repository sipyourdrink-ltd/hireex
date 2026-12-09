import { afterEach, describe, expect, it, vi } from "vitest";

import {
  OnboardingRequestError,
  commitOnboarding,
  extractOnboarding,
  getOnboardingStatus,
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
