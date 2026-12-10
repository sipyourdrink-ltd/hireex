import { afterEach, describe, expect, it, vi } from "vitest";

import { JobsRequestError, scoreJobs } from "@/lib/jobs-api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function scoreResult(id: string) {
  return {
    posting_id: id,
    score: 84,
    raw_score: 0.84,
    model_fit: 0.9,
    freshness: 0.95,
    criteria: [{ name: "Platform ownership", met: true, note: "Owns the platform." }],
    evidence: [{ source: "posting", quote: "Build the platform." }],
    missing_requirements: [],
    reasoning: "Strong fit.",
    tailoring: "Highlight platform work.",
    model: "deepseek-chat",
    provider: "openai",
    profile_version: 1,
    updated_at: "2026-12-01T00:00:00Z",
    usage: {
      prompt_tokens: 10,
      completion_tokens: 20,
      total_tokens: 30,
      cost_usd: "0.001",
      measured: true,
    },
    cost_usd: "0.001",
    created_at: "2026-12-01T00:00:00Z",
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("bulk scoring", () => {
  it("posts one ids selection and preserves partial failures", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse({
        results: [scoreResult("job-a")],
        errors: [{ posting_id: "job-b", status: 503, detail: "Provider unavailable" }],
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const result = await scoreJobs(["job-a", "job-b"]);

    expect(result.results.map((item) => item.posting_id)).toEqual(["job-a"]);
    expect(result.errors).toEqual([
      { posting_id: "job-b", status: 503, detail: "Provider unavailable" },
    ]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/jobs/score");
    expect(init.method).toBe("POST");
    expect(JSON.parse(String(init.body))).toEqual({ kind: "ids", ids: ["job-a", "job-b"] });
  });

  it("does not fabricate success for malformed or overlapping responses", async () => {
    const invalidBodies: unknown[] = [
      { results: [{ posting_id: "job-a" }], errors: [] },
      { results: [], errors: [{ posting_id: "job-b", status: 503 }] },
      { results: [scoreResult("job-a")], errors: [], extra: true },
      {
        results: [scoreResult("job-a")],
        errors: [{ posting_id: "job-a", status: 503, detail: "duplicate result" }],
      },
      // Dropping job-b entirely would hide it from success and failure handling.
      {
        results: [scoreResult("job-a")],
        errors: [],
      },
      // An unrequested extra result would report work never requested.
      {
        results: [scoreResult("job-a"), scoreResult("job-extra")],
        errors: [{ posting_id: "job-b", status: 503, detail: "Provider unavailable" }],
      },
      // An unrequested extra error would report work never requested.
      {
        results: [scoreResult("job-a")],
        errors: [
          { posting_id: "job-b", status: 503, detail: "Provider unavailable" },
          { posting_id: "job-extra", status: 503, detail: "Provider unavailable" },
        ],
      },
    ];

    for (const body of invalidBodies) {
      vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(body)));
      const rejected = await scoreJobs(["job-a", "job-b"]).catch((error: unknown) => error);
      expect(rejected).toBeInstanceOf(JobsRequestError);
      expect((rejected as JobsRequestError).code).toBe("invalid_payload");
    }
  });

  it("rejects a response that silently drops a requested id", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse({ results: [scoreResult("job-a")], errors: [] }),
      ),
    );

    const rejected = await scoreJobs(["job-a", "job-b"]).catch((error: unknown) => error);
    expect(rejected).toBeInstanceOf(JobsRequestError);
    expect((rejected as JobsRequestError).code).toBe("invalid_payload");
  });

  it("surfaces unreachable and configuration failures without a fake result", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse({ detail: "no model" }, 422)));
    const unavailable = await scoreJobs(["job-a"]).catch((error: unknown) => error);
    expect(unavailable).toBeInstanceOf(JobsRequestError);
    expect((unavailable as JobsRequestError).status).toBe(422);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    const offline = await scoreJobs(["job-a"]).catch((error: unknown) => error);
    expect(offline).toBeInstanceOf(JobsRequestError);
    expect((offline as JobsRequestError).status).toBe(0);
    expect((offline as JobsRequestError).code).toBe("network");
  });

  it("validates bounded, unique ids before touching the network", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ results: [], errors: [] }));
    vi.stubGlobal("fetch", fetchMock);

    for (const ids of [[], Array.from({ length: 21 }, (_, index) => `job-${index}`), ["job-a", "job-a"]]) {
      const rejected = await scoreJobs(ids).catch((error: unknown) => error);
      expect(rejected).toBeInstanceOf(JobsRequestError);
      expect((rejected as JobsRequestError).code).toBe("invalid_request");
    }
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("score criterion decoding", () => {
  it("preserves unknowns, preferences and legacy criteria without inventing blockers", async () => {
    const criteria = [
      {
        name: "Published salary floor", kind: "requirement", met: null,
        note: "The posting does not disclose a salary range.",
      },
      {
        name: "Listed work-mode preference", kind: "preference", met: false,
        note: "The posting lists onsite work.",
      },
      { name: "Platform ownership", met: true, note: "A legacy criterion without kind." },
      { name: "On-call rotation", kind: null, met: null, note: "Ask the hiring team." },
    ];
    const fetchMock = vi.fn(async () => jsonResponse({
      results: [{ ...scoreResult("job-a"), criteria }], errors: [],
    }));
    vi.stubGlobal("fetch", fetchMock);

    const result = await scoreJobs(["job-a"]);

    expect(result.results[0].criteria).toEqual(criteria);
    expect(result.results[0].missing_requirements).toEqual([]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it.each([
    { label: "an omitted met value", value: {} },
    { label: "a string met value", value: { met: "unknown" } },
    { label: "a numeric met value", value: { met: 0 } },
    { label: "an unsupported kind", value: { met: false, kind: "dealbreaker" } },
    { label: "a non-string kind", value: { met: true, kind: 1 } },
    { label: "a non-string note on an unknown criterion", value: { met: null, note: null } },
  ])("rejects $label without retrying or fabricating a result", async ({ value }) => {
    const fetchMock = vi.fn(async () => jsonResponse({
      results: [{
        ...scoreResult("job-a"),
        criteria: [{ name: "Synthetic term", note: "Original note.", ...value }],
      }],
      errors: [],
    }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(scoreJobs(["job-a"])).rejects.toMatchObject({
      status: 502, code: "invalid_payload",
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
