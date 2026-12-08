import { API_BASE } from "@/lib/api-base";
import {
  type JobAction,
  type JobFilter,
  type WorkType,
  isJobAction,
  isWorkType,
  jobFilterToSearchParams,
} from "@/lib/job-filters";

export type {
  JobAction,
  JobFilter,
  JobSort,
  WorkType,
} from "@/lib/job-filters";

export type DuplicateInfo = {
  duplicate_of: string;
  similarity: number;
};

/** One posting as returned by the backend `JobItem` DTO. */
export type JobPostingDTO = {
  id: string;
  url: string;
  attribution: string;
  source: string;
  source_job_id: string | null;
  title: string;
  company: string;
  location: string | null;
  work_type: WorkType | null;
  salary_min: number | string | null;
  salary_max: number | string | null;
  salary_currency: string | null;
  salary_period: string | null;
  keywords: string[];
  description: string;
  posted_at: string | null;
  collected_at: string;
  first_seen_at: string;
  last_seen_at: string;
  action: JobAction;
  archived: boolean;
  score: number | null;
  duplicate: DuplicateInfo | null;
};

export type JobPageDTO = {
  items: JobPostingDTO[];
  total: number;
  page: number;
  page_size: number;
  has_next: boolean;
};

/**
 * A selection to act on. `ids` covers visible rows; `all_matching` carries a
 * server-issued selection token so the action affects every matching row.
 */
export type JobSelection =
  | { kind: "ids"; ids: readonly string[] }
  | { kind: "all_matching"; token: string };

export type JobActionState = {
  action: JobAction;
  archived: boolean;
  note?: string | null;
  reason?: string | null;
  updated_at?: string | null;
  [key: string]: unknown;
};

/** Prior and resulting states plus the server-issued Undo token. */
export type JobActionResult = {
  previous: JobActionState[];
  current: JobActionState[];
  undo_token: string | null;
  affected: number;
  [key: string]: unknown;
};

export class JobsRequestError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly detail: unknown;

  constructor(status: number, code: string | null, detail: unknown) {
    super(code ?? `jobs request failed with ${status}`);
    this.name = "JobsRequestError";
    this.status = status;
    this.code = code;
    this.detail = detail;
  }
}

type RequestOptions = {
  signal?: AbortSignal | null;
};

const JOBS_PATH = "/jobs";
const ACTIONS_PATH = "/jobs/actions";
const UNDO_PATH = "/jobs/undo";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isDuplicate(value: unknown): value is DuplicateInfo | null {
  return (
    value === null ||
    (isRecord(value) &&
      typeof value.duplicate_of === "string" &&
      typeof value.similarity === "number")
  );
}

function isSalary(value: unknown): value is number | string | null {
  return value === null || typeof value === "number" || typeof value === "string";
}

function isPosting(value: unknown): value is JobPostingDTO {
  if (!isRecord(value)) {
    return false;
  }
  return (
    typeof value.id === "string" &&
    typeof value.url === "string" &&
    typeof value.attribution === "string" &&
    typeof value.source === "string" &&
    (value.source_job_id === null || typeof value.source_job_id === "string") &&
    typeof value.title === "string" &&
    typeof value.company === "string" &&
    (value.location === null || typeof value.location === "string") &&
    (value.work_type === null || isWorkType(value.work_type)) &&
    isSalary(value.salary_min) &&
    isSalary(value.salary_max) &&
    (value.salary_currency === null ||
      typeof value.salary_currency === "string") &&
    (value.salary_period === null || typeof value.salary_period === "string") &&
    Array.isArray(value.keywords) &&
    value.keywords.every((keyword) => typeof keyword === "string") &&
    typeof value.description === "string" &&
    (value.posted_at === null || typeof value.posted_at === "string") &&
    typeof value.collected_at === "string" &&
    typeof value.first_seen_at === "string" &&
    typeof value.last_seen_at === "string" &&
    isJobAction(value.action) &&
    typeof value.archived === "boolean" &&
    (value.score === null || typeof value.score === "number") &&
    isDuplicate(value.duplicate)
  );
}

function isNonNegativeInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

function isPositiveInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 1;
}

function parsePage(body: unknown): JobPageDTO {
  if (!isRecord(body) || !Array.isArray(body.items)) {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  if (
    !body.items.every(isPosting) ||
    !isNonNegativeInteger(body.total) ||
    !isPositiveInteger(body.page) ||
    !isPositiveInteger(body.page_size) ||
    typeof body.has_next !== "boolean"
  ) {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  return body as JobPageDTO;
}

function detailCode(detail: unknown): string | null {
  if (typeof detail === "string") {
    return detail;
  }
  if (isRecord(detail) && typeof detail.error === "string") {
    return detail.error;
  }
  return null;
}

async function send(
  url: string,
  init: RequestInit,
  options: RequestOptions = {},
): Promise<unknown> {
  let response: Response;
  try {
    response = await fetch(url, { cache: "no-store", ...init });
  } catch (error) {
    if (options.signal?.aborted) {
      throw error;
    }
    const name = error instanceof Error ? error.name : "";
    if (name === "AbortError") {
      throw error;
    }
    throw new JobsRequestError(0, "network", error);
  }

  let body: unknown = null;
  try {
    body = await response.json();
  } catch (error) {
    if (
      options.signal?.aborted ||
      (error instanceof Error && error.name === "AbortError")
    ) {
      throw error;
    }
    body = null;
  }

  if (!response.ok) {
    const detail = isRecord(body) ? body.detail : null;
    throw new JobsRequestError(response.status, detailCode(detail), detail);
  }
  return body;
}

/** Fetch `/api/jobs` for one filter. Abort signals propagate unchanged. */
export async function listJobs(
  filter: JobFilter,
  options: RequestOptions = {},
): Promise<JobPageDTO> {
  const query = jobFilterToSearchParams(filter).toString();
  const url = `${API_BASE}${JOBS_PATH}${query ? `?${query}` : ""}`;
  const body = await send(
    url,
    {
      method: "GET",
      signal: options.signal ?? undefined,
    },
    options,
  );
  return parsePage(body);
}

function isOptionalString(value: unknown): boolean {
  return value === undefined || value === null || typeof value === "string";
}

function isActionState(value: unknown): value is JobActionState {
  return (
    isRecord(value) &&
    isJobAction(value.action) &&
    typeof value.archived === "boolean" &&
    isOptionalString(value.note) &&
    isOptionalString(value.reason) &&
    isOptionalString(value.updated_at)
  );
}

function parseActionResult(body: unknown): JobActionResult {
  if (!isRecord(body)) {
    throw new JobsRequestError(502, "invalid_response", body);
  }
  const { previous, current, undo_token, affected } = body;
  if (
    !Array.isArray(previous) ||
    !previous.every(isActionState) ||
    !Array.isArray(current) ||
    !current.every(isActionState)
  ) {
    throw new JobsRequestError(502, "invalid_response", body);
  }
  if (undo_token !== null && typeof undo_token !== "string") {
    throw new JobsRequestError(502, "invalid_response", body);
  }
  if (
    typeof affected !== "number" ||
    !Number.isInteger(affected) ||
    affected < 0
  ) {
    throw new JobsRequestError(502, "invalid_response", body);
  }
  return body as JobActionResult;
}

/**
 * Apply one action to a selection through the server.
 *
 * Agreed Task 18 transport boundary (not yet live: Task 17 currently exposes
 * different single/bulk endpoints that will be adapted separately):
 * `POST /api/jobs/actions` with
 * `{ selection: { kind: "ids", ids } | { kind: "all_matching", token }, action }`
 * returns `{ previous: JobActionState[], current: JobActionState[], undo_token:
 * string | null, affected: number }`.
 *
 * Success is only reported when the server answers 2xx with that complete
 * result; there is no local fallback record.
 */
export async function applyJobs(
  selection: JobSelection,
  action: JobAction,
  options: RequestOptions = {},
): Promise<JobActionResult> {
  const body = await send(
    `${API_BASE}${ACTIONS_PATH}`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ selection, action }),
      signal: options.signal ?? undefined,
    },
    options,
  );
  return parseActionResult(body);
}

/**
 * Undo a previous action with the server-issued Undo token.
 *
 * Agreed Task 18 boundary: `POST /api/jobs/undo` with `{ token }` returns the
 * same complete result shape as `applyJobs`. The token is opaque; the previous
 * state is restored by the server, never reconstructed locally.
 */
export async function undoJobs(
  token: string,
  options: RequestOptions = {},
): Promise<JobActionResult> {
  const body = await send(
    `${API_BASE}${UNDO_PATH}`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ token }),
      signal: options.signal ?? undefined,
    },
    options,
  );
  return parseActionResult(body);
}
