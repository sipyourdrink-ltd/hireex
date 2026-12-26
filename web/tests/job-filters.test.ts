import { afterEach, describe, expect, it, vi } from "vitest";

import type { JobFilter, JobPostingDTO } from "@/lib/jobs-api";
import {
  JobsRequestError,
  applyJobs,
  createJobSelection,
  listJobs,
  listRunJobs,
  undoJobs,
} from "@/lib/jobs-api";
import {
  DEFAULT_JOB_SORT,
  JOB_ACTIONS,
  WORK_TYPES,
  isJobAction,
  isWorkType,
  jobFilterFromSearchParams,
  jobFilterFromUrl,
  jobFilterToSearchParams,
} from "@/lib/job-filters";

const MATRIX_FILTER: JobFilter = {
  q: "100% remote",
  role: "backend",
  company: "Acme",
  source: "greenhouse",
  work_type: "remote",
  location: "Berlin",
  posted_from: "2026-11-01T00:00:00Z",
  posted_to: "2026-12-01T00:00:00Z",
  collected_from: "2026-11-10T00:00:00Z",
  collected_to: "2026-12-08T00:00:00Z",
  action: "saved",
  archived: false,
  min_score: 60,
  max_score: 80,
  sort: "adjusted",
  page: 2,
  page_size: 50,
};

const JOB: JobPostingDTO = {
  id: "8f2c6f55-1c26-4b3e-9e1e-0d9f4f0f2a11",
  url: "https://example.test/jobs/42",
  attribution: "Example Board",
  source: "greenhouse",
  source_job_id: "42",
  title: "Backend Engineer",
  company: "Acme",
  location: "Berlin",
  work_type: "remote",
  salary_min: 90000,
  salary_max: 120000,
  salary_currency: "EUR",
  salary_period: "year",
  keywords: ["python", "postgres"],
  description: "Build the job platform.",
  posted_at: "2026-11-20T10:00:00Z",
  collected_at: "2026-11-21T10:00:00Z",
  first_seen_at: "2026-11-21T10:00:00Z",
  last_seen_at: "2026-11-22T10:00:00Z",
  action: "saved",
  archived: false,
  score: null,
  duplicate: null,
};

const PAGE = {
  items: [JOB],
  total: 1,
  page: 2,
  page_size: 50,
  has_next: false,
};

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function requestedUrl(fetchMock: ReturnType<typeof vi.fn>): URL {
  const input = fetchMock.mock.calls[0][0] as RequestInfo | URL;
  const raw = input instanceof Request ? input.url : String(input);
  return new URL(raw, "http://localhost");
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("job filter URL state", () => {
  it("requests active jobs before pagination and uses the same scope for bulk selection", async () => {
    const closed = { ...JOB, action: "open", closed: true };
    const fetchMock = vi.fn(async () => jsonResponse({ ...PAGE, items: [closed] }));
    vi.stubGlobal("fetch", fetchMock);
    const page = await listJobs({ action: "open", page: 2 });
    expect(requestedUrl(fetchMock).searchParams.get("closed")).toBe("false");
    expect(page.items).toEqual([]);

    fetchMock.mockResolvedValueOnce(jsonResponse({ token: "test", expires_at: "2026-12-30" }));
    await createJobSelection({ action: "open", page: 2 });
    const [, init] = fetchMock.mock.calls[1] as unknown as [string, RequestInit];
    expect(JSON.parse(String(init.body))).toEqual({ filter: { action: "open", closed: false } });
  });

  it("keeps closed roles visible for history and explicit closure filters", async () => {
    const closed = { ...JOB, closed: true };
    const fetchMock = vi.fn(async () => jsonResponse({ ...PAGE, items: [closed] }));
    vi.stubGlobal("fetch", fetchMock);
    expect((await listJobs({ action: "saved" })).items).toEqual([closed]);
    expect(requestedUrl(fetchMock).searchParams.has("closed")).toBe(false);
    const history = jobFilterFromUrl("/jobs?action=open&closed=true");
    expect(jobFilterToSearchParams(history).get("closed")).toBe("true");
    expect((await listJobs(history)).items).toEqual([closed]);
  });

  it("requests only active run members, retaining the run scope and page", async () => {
    const fetchMock = vi.fn(async () => jsonResponse({
      ...PAGE, scope: "run", run: { id: "latest", state: "ok", status: "completed", observed_count: 2 },
      items: [{ ...JOB, closed: true }],
    }));
    vi.stubGlobal("fetch", fetchMock);
    const run = await listRunJobs("latest", 2);
    expect(Object.fromEntries(requestedUrl(fetchMock).searchParams)).toMatchObject({
      action: "open", archived: "false", closed: "false", run_id: "latest", page: "2",
    });
    expect(run.items).toEqual([]);
  });

  it("test_filter_round_trip_and_max_score", async () => {
    const query = jobFilterToSearchParams(MATRIX_FILTER);
    const url = `https://hireex.test/jobs?${query.toString()}`;

    const state = jobFilterFromUrl(url);
    // The default sort is represented by omission, so it is not echoed back.
    expect(state).toEqual({ ...MATRIX_FILTER, sort: undefined });

    const fetchMock = vi.fn(async () => jsonResponse(PAGE));
    vi.stubGlobal("fetch", fetchMock);

    const page = await listJobs(state);
    expect(page.items).toHaveLength(1);
    expect(page.items[0]).toEqual(JOB);

    const requested = requestedUrl(fetchMock);
    expect(requested.pathname).toBe("/api/jobs");
    for (const [key, value] of query) {
      expect(requested.searchParams.get(key)).toBe(value);
    }
    expect(requested.searchParams.get("max_score")).toBe("80");
    expect(requested.searchParams.get("min_score")).toBe("60");
    expect(requested.searchParams.get("q")).toBe("100% remote");
  });

  it("test_literal_percent_is_encoded_not_wildcarded", () => {
    const query = jobFilterToSearchParams({ q: "100%" });
    expect(query.toString()).toBe("q=100%25");
    expect(jobFilterFromSearchParams(query).q).toBe("100%");
  });

  it("test_default_and_cleared_sort_are_identical", () => {
    expect(jobFilterToSearchParams({}).toString()).toBe(
      jobFilterToSearchParams({ sort: DEFAULT_JOB_SORT }).toString(),
    );
    expect(jobFilterToSearchParams({}).has("sort")).toBe(false);

    const cleared = jobFilterFromSearchParams(new URLSearchParams("sort="));
    expect(cleared.sort).toBe(DEFAULT_JOB_SORT);
    expect(jobFilterToSearchParams(cleared).toString()).toBe(
      jobFilterToSearchParams({}).toString(),
    );
  });

  it("test_direction_round_trips_and_is_omitted_when_default_or_cleared", () => {
    const withDirection = { ...MATRIX_FILTER, sort: "posted" as const, direction: "asc" as const };
    const query = jobFilterToSearchParams(withDirection);
    expect(query.get("sort")).toBe("posted");
    expect(query.get("direction")).toBe("asc");
    expect(jobFilterFromSearchParams(query)).toEqual(withDirection);

    const descending = jobFilterFromSearchParams(
      new URLSearchParams("sort=adjusted&direction=desc"),
    );
    expect(descending).toEqual({ sort: "adjusted", direction: "desc" });

    expect(jobFilterToSearchParams({}).has("direction")).toBe(false);
    expect(jobFilterToSearchParams({ direction: null }).has("direction")).toBe(false);
    expect(jobFilterToSearchParams({ direction: null }).toString()).toBe(
      jobFilterToSearchParams({}).toString(),
    );
  });

  it("test_invalid_direction_parses_safely_without_dropping_other_params", () => {
    const parsed = jobFilterFromSearchParams(
      new URLSearchParams("sort=posted&direction=sideways&q=backend&page=2"),
    );
    expect(parsed).toEqual({ sort: "posted", q: "backend", page: 2 });
    expect(parsed.direction).toBeUndefined();
  });

  it("test_recent_direction_is_sent_and_backend_error_stays_visible", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse(
          { detail: "query: direction applies only to posted, adjusted, or raw sort" },
          400,
        ),
      ),
    );

    const rejected = await listJobs({ sort: "recent", direction: "asc" }).catch(
      (error: unknown) => error,
    );
    expect(rejected).toBeInstanceOf(JobsRequestError);
    expect((rejected as JobsRequestError).status).toBe(400);
    expect(requestedUrl(vi.mocked(fetch)).searchParams.get("direction")).toBe(
      "asc",
    );
  });

  it("test_legacy_status_paths_map_to_filter_state", () => {
    expect(jobFilterFromUrl("/applied")).toEqual({ action: "applied" });
    expect(jobFilterFromUrl("/skipped")).toEqual({ action: "skipped" });
    expect(jobFilterFromUrl("/rejected")).toEqual({ action: "rejected" });
    expect(jobFilterFromUrl("/archived")).toEqual({ archived: true });
    expect(jobFilterFromUrl("/archived").action).toBeUndefined();

    expect(jobFilterFromUrl("/history?status=applied")).toEqual({
      action: "applied",
    });
    expect(jobFilterFromUrl("/history?status=archived")).toEqual({
      archived: true,
    });
    expect(jobFilterFromUrl("/ru/applied?sort=posted&page=2")).toEqual({
      action: "applied",
      sort: "posted",
      page: 2,
    });
    expect(jobFilterFromUrl("/triage")).toMatchObject({
      action: "open",
      archived: false,
    });
    expect(jobFilterFromUrl("/jobs")).toEqual({});
  });

  it("test_empty_values_are_not_sent", () => {
    const query = jobFilterToSearchParams({
      q: "",
      role: null,
      company: undefined,
      action: null,
      archived: null,
      min_score: null,
      max_score: null,
      page: 1,
      page_size: 20,
    });
    expect(query.toString()).toBe("");
  });

  it("test_outbound_paging_requires_positive_integers", () => {
    expect(
      jobFilterToSearchParams({ page: 0, page_size: 0 }).toString(),
    ).toBe("");
    expect(
      jobFilterToSearchParams({ page: 1.5, page_size: 2.5 }).toString(),
    ).toBe("");
    expect(
      jobFilterToSearchParams({ page: Number.NaN, page_size: -3 }).toString(),
    ).toBe("");
    expect(
      jobFilterToSearchParams({ page: 2, page_size: 25 }).toString(),
    ).toBe("page=2&page_size=25");
  });

  it("test_vocabulary_guards_and_client_accept_every_exported_value", async () => {
    for (const action of JOB_ACTIONS) {
      expect(isJobAction(action)).toBe(true);
    }
    for (const workType of WORK_TYPES) {
      expect(isWorkType(workType)).toBe(true);
    }
    expect(isJobAction("bogus")).toBe(false);
    expect(isJobAction(1)).toBe(false);
    expect(isWorkType("bogus")).toBe(false);
    expect(isWorkType(null)).toBe(false);

    const fetchMock = vi.fn(async () =>
      jsonResponse({
        previous: [],
        current: [],
        undo_token: null,
        affected: 0,
      }),
    );
    vi.stubGlobal("fetch", fetchMock);
    for (const action of JOB_ACTIONS) {
      await applyJobs({ kind: "ids", ids: [JOB.id] }, action);
      const call = fetchMock.mock.calls.at(-1) as unknown as [
        string,
        RequestInit,
      ];
      expect(JSON.parse(String(call[1].body)).action).toBe(action);
    }

    for (const workType of WORK_TYPES) {
      const params = jobFilterToSearchParams({ work_type: workType });
      expect(jobFilterFromSearchParams(params).work_type).toBe(workType);
    }
  });
});

describe("typed jobs client", () => {
  it("test_list_jobs_propagates_external_abort", async () => {
    const fetchMock = vi.fn(
      (_input: RequestInfo | URL, init?: RequestInit) =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () =>
            reject(new DOMException("aborted", "AbortError")),
          );
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const controller = new AbortController();

    const pending = listJobs({}, { signal: controller.signal });
    controller.abort();

    await expect(pending).rejects.toMatchObject({ name: "AbortError" });
    await expect(pending).rejects.not.toBeInstanceOf(JobsRequestError);
    expect(fetchMock.mock.calls[0][1]?.signal).toBeDefined();
  });

  it("test_non_2xx_and_malformed_payload_errors_are_visible", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse({ detail: "sort: invalid job sort" }, 400),
      ),
    );
    const rejected = await listJobs({ sort: "bogus" as never }).catch(
      (error: unknown) => error,
    );
    expect(rejected).toBeInstanceOf(JobsRequestError);
    expect((rejected as JobsRequestError).status).toBe(400);
    expect((rejected as JobsRequestError).code).toBe("sort: invalid job sort");

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => jsonResponse({ items: [{ title: "missing id" }] })),
    );
    const malformed = await listJobs({}).catch((error: unknown) => error);
    expect(malformed).toBeInstanceOf(JobsRequestError);
    expect((malformed as JobsRequestError).code).toBe("invalid_payload");

    for (const invalidPage of [
      { ...PAGE, total: -1 },
      { ...PAGE, total: 1.5 },
      { ...PAGE, page: 0 },
      { ...PAGE, page_size: 0 },
      { ...PAGE, page_size: 2.5 },
    ]) {
      vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(invalidPage)));
      const rejectedPage = await listJobs({}).catch((error: unknown) => error);
      expect(rejectedPage).toBeInstanceOf(JobsRequestError);
      expect((rejectedPage as JobsRequestError).code).toBe("invalid_payload");
    }

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    const offline = await listJobs({}).catch((error: unknown) => error);
    expect(offline).toBeInstanceOf(JobsRequestError);
    expect((offline as JobsRequestError).status).toBe(0);
    expect((offline as JobsRequestError).code).toBe("network");
  });

  it("test_apply_and_undo_are_real_http_calls_and_never_fake_success", async () => {
    const result = {
      previous: [{ action: "open", archived: false }],
      current: [{ action: "applied", archived: false }],
      undo_token: "undo-123",
      affected: 1,
    };
    const fetchMock = vi.fn(async () => jsonResponse(result));
    vi.stubGlobal("fetch", fetchMock);

    const applied = await applyJobs(
      { kind: "ids", ids: [JOB.id] },
      "applied",
    );
    expect(applied.undo_token).toBe("undo-123");
    const applyCall = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(requestedUrl(fetchMock).pathname).toBe("/api/jobs/actions");
    expect(applyCall[1].method).toBe("POST");
    expect(JSON.parse(String(applyCall[1].body))).toEqual({
      selection: { kind: "ids", ids: [JOB.id] },
      action: "applied",
    });

    fetchMock.mockClear();
    fetchMock.mockImplementation(async () => jsonResponse(result));
    await undoJobs("undo-123");
    const undoCall = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(requestedUrl(fetchMock).pathname).toBe("/api/jobs/undo");
    expect(undoCall[1].method).toBe("POST");
    expect(JSON.parse(String(undoCall[1].body))).toEqual({
      token: "undo-123",
    });

    fetchMock.mockClear();
    fetchMock.mockImplementation(async () =>
      jsonResponse({ detail: "undo expired" }, 410),
    );
    const failed = await undoJobs("undo-123").catch((error: unknown) => error);
    expect(failed).toBeInstanceOf(JobsRequestError);
    expect((failed as JobsRequestError).status).toBe(410);
    expect((failed as JobsRequestError).code).toBe("undo expired");
  });

  it("test_action_result_requires_complete_state", async () => {
    const cases: unknown[] = [
      {},
      { affected: 1 },
      { previous: [], current: [], affected: 1 },
      {
        previous: [{ action: "open" }],
        current: [],
        undo_token: "undo-1",
        affected: 1,
      },
      {
        previous: [],
        current: [{ action: "applied", archived: false }],
        undo_token: 7,
        affected: 1,
      },
      {
        previous: [],
        current: [],
        undo_token: null,
        affected: -1,
      },
      {
        previous: [
          { action: "open", archived: false, note: 5 },
        ],
        current: [],
        undo_token: null,
        affected: 1,
      },
    ];

    for (const body of cases) {
      vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(body)));
      const rejected = await applyJobs(
        { kind: "ids", ids: [JOB.id] },
        "applied",
      ).catch((error: unknown) => error);
      expect(rejected).toBeInstanceOf(JobsRequestError);
      expect((rejected as JobsRequestError).code).toBe("invalid_response");
    }

    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse({
          previous: [{ action: "open", archived: false }],
          current: [{ action: "applied", archived: false }],
          undo_token: null,
          affected: 1,
        }),
      ),
    );
    const applied = await applyJobs(
      { kind: "ids", ids: [JOB.id] },
      "applied",
    );
    expect(applied.undo_token).toBeNull();
    expect(applied.previous).toEqual([{ action: "open", archived: false }]);
    expect(applied.current).toEqual([{ action: "applied", archived: false }]);

    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        jsonResponse({
          previous: [
            {
              action: "open",
              archived: false,
              note: "follow up",
              reason: null,
              updated_at: "2026-12-08T00:00:00Z",
            },
          ],
          current: [
            {
              action: "applied",
              archived: false,
              note: null,
              reason: "applied",
              updated_at: "2026-12-08T00:00:00Z",
            },
          ],
          undo_token: "undo-2",
          affected: 1,
        }),
      ),
    );
    const withMetadata = await applyJobs(
      { kind: "ids", ids: [JOB.id] },
      "applied",
    );
    expect(withMetadata.previous[0]?.note).toBe("follow up");
    expect(withMetadata.current[0]?.reason).toBe("applied");
    expect(withMetadata.current[0]?.updated_at).toBe(
      "2026-12-08T00:00:00Z",
    );
  });

  it("test_body_read_abort_is_rethrown_unchanged", async () => {
    const controller = new AbortController();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        controller.abort();
        return {
          ok: true,
          status: 200,
          json: () => Promise.reject(new DOMException("aborted", "AbortError")),
        } as unknown as Response;
      }),
    );

    const rejected = await listJobs({}, { signal: controller.signal }).catch(
      (error: unknown) => error,
    );
    expect(rejected).toMatchObject({ name: "AbortError" });
    expect(rejected).not.toBeInstanceOf(JobsRequestError);
  });

  it("test_all_matching_selection_sends_server_token", async () => {
    const fetchMock = vi.fn(async () =>
      jsonResponse({ previous: [], current: [], undo_token: "undo-9", affected: 0 }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await applyJobs({ kind: "all_matching", token: "selection-abc" }, "skipped");

    const call = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(String(call[1].body))).toEqual({
      selection: { kind: "all_matching", token: "selection-abc" },
      action: "skipped",
    });
  });
});
