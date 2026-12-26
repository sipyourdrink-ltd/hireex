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
  SortDirection,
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
  raw_score?: number | null;
  score_origin?: "unscored" | "saved" | "reused";
  duplicate: DuplicateInfo | null;
  /** The source's own deadline passed; kept because the user has a record. */
  closed?: boolean;
};

/** One model criterion as the backend persists it. */
export type ScoreCriterionDTO = {
  name: string;
  requirement_id?: string | null;
  evidence_ids?: string[];
  met: boolean | null;
  kind?: "requirement" | "preference" | null;
  note: string;
};

/** One verbatim quote the model cited, with the source it came from. */
export type ScoreEvidenceDTO = {
  source: "posting" | "profile";
  quote: string;
};

export type ScoreUsageDTO = {
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  cost_usd: number | string | null;
  measured: boolean;
};

/** The complete nine-field v2 assessment (match/negatives 0..100, axes 0..10). */
export type ScoreAssessmentDTO = {
  match_score: number;
  penalty: number;
  risk: number;
  friction: number;
  role_fit: number;
  stack_match: number;
  ai_depth: number;
  salary_potential: number;
  growth: number;
};

/** The complete `POST /api/jobs/{id}/score` result. */
export type ScoreResult = {
  posting_id: string;
  score: number;
  raw_score: number;
  model_fit: number;
  freshness: number;
  criteria: ScoreCriterionDTO[];
  evidence: ScoreEvidenceDTO[];
  missing_requirements: string[];
  reasoning: string;
  tailoring: string;
  model: string;
  provider: string;
  profile_version: number;
  usage: ScoreUsageDTO;
  cost_usd: number | string | null;
  created_at: string;
  updated_at: string;
  formula_version?: number;
  assessment?: ScoreAssessmentDTO | Record<string, never>;
  haircut_multiplier?: number | null;
  age_multiplier?: number | null;
  tier?: string | null;
  recommendation?: string | null;
};

/** The persisted evaluation embedded in a job detail (no usage receipt). */
export type JobEvaluation = Omit<
  ScoreResult,
  "usage" | "cost_usd" | "created_at"
>;

export type BulkScoreFailure = {
  posting_id: string;
  status: number;
  detail: string;
};

export type BulkScoreResult = {
  results: ScoreResult[];
  errors: BulkScoreFailure[];
};

export type PublicJobCard = {
  status: "open" | "closed" | "unknown";
  last_checked: string | null;
  fields: Record<string, string>;
  conflicts: Record<string, string[]>;
  sources: { field: string; quote: string; source: string; observed_at: string;
    kind: "employer" | "listing" | "syndicated"; fresh: boolean }[];
};

export type JobDetailDTO = {
  public_check?: PublicJobCard | null;
  item: JobPostingDTO;
  previous_id: string | null;
  next_id: string | null;
  evaluation: JobEvaluation | null;
};

export type JobSelectionTokenDTO = {
  token: string;
  expires_at: string;
};

const runResultStates = [
  "automation_disabled", "queued", "active", "stalled", "partial", "paused",
  "failed", "stopped_by_user", "limit_reached", "empty", "ok", "untracked",
] as const;
type RunResultState = (typeof runResultStates)[number];

export type RunJobPage = JobPageDTO & {
  scope: "run";
  run: { id: string; state: RunResultState; status: string; observed_count: number };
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
export type ReviewedJobState = { updated_at: string | null; expires_at: string };

export type JobSelection =
  | { kind: "ids"; ids: readonly string[]; expected?: ReviewedJobState }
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

/** The full per-user state of one posting, including private note and reason. */
export type JobStateDTO = {
  action: JobAction;
  archived: boolean;
  note: string | null;
  reason: string | null;
  updated_at: string | null;
};

/** One named, per-user saved filter. */
export type SavedViewDTO = {
  id: string;
  name: string;
  query: string;
};

export type SavedViewListDTO = {
  views: SavedViewDTO[];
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
const SAVED_VIEWS_PATH = "/saved-views";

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
    (value.closed === undefined || typeof value.closed === "boolean") &&
    (value.score === null || typeof value.score === "number") &&
    (value.raw_score === undefined ||
      value.raw_score === null ||
      typeof value.raw_score === "number") &&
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

function isFiniteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isOptionalCount(value: unknown): boolean {
  return value === null || (typeof value === "number" && Number.isInteger(value) && value >= 0);
}

function isCost(value: unknown): boolean {
  return value === null || isFiniteNumber(value) || typeof value === "string";
}

function isScoreCriterion(value: unknown): value is ScoreCriterionDTO {
  return (
    isRecord(value) &&
    typeof value.name === "string" &&
    value.name.length > 0 &&
    (value.requirement_id == null || typeof value.requirement_id === "string") &&
    (value.evidence_ids === undefined || (Array.isArray(value.evidence_ids) &&
      value.evidence_ids.every((id) => typeof id === "string"))) &&
    (value.met === null || typeof value.met === "boolean") &&
    (value.kind === undefined || value.kind === null ||
      value.kind === "requirement" || value.kind === "preference") &&
    typeof value.note === "string"
  );
}

function isScoreEvidence(value: unknown): value is ScoreEvidenceDTO {
  return (
    isRecord(value) &&
    (value.source === "posting" || value.source === "profile") &&
    typeof value.quote === "string" &&
    value.quote.length > 0
  );
}

const ASSESSMENT_FIELDS = [
  "match_score",
  "penalty",
  "risk",
  "friction",
  "role_fit",
  "stack_match",
  "ai_depth",
  "salary_potential",
  "growth",
] as const;

function parseAssessment(value: unknown): ScoreAssessmentDTO | Record<string, never> {
  if (!isRecord(value) || Object.keys(value).length === 0) {
    return {};
  }
  const assessment: Record<string, number> = {};
  for (const field of ASSESSMENT_FIELDS) {
    const fieldValue = value[field];
    if (!isFiniteNumber(fieldValue)) {
      throw new JobsRequestError(502, "invalid_payload", value);
    }
    assessment[field] = fieldValue;
  }
  return assessment as ScoreAssessmentDTO;
}

function parseOptionalNumber(value: unknown): number | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (!isFiniteNumber(value)) {
    throw new JobsRequestError(502, "invalid_payload", value);
  }
  return value;
}

function parseOptionalString(value: unknown): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value !== "string") {
    throw new JobsRequestError(502, "invalid_payload", value);
  }
  return value;
}

function parseEvaluationFields(value: Record<string, unknown>): JobEvaluation {
  if (
    typeof value.posting_id !== "string" ||
    !isFiniteNumber(value.score) ||
    !isFiniteNumber(value.raw_score) ||
    !isFiniteNumber(value.model_fit) ||
    !isFiniteNumber(value.freshness) ||
    !Array.isArray(value.criteria) ||
    !value.criteria.every(isScoreCriterion) ||
    !Array.isArray(value.evidence) ||
    !value.evidence.every(isScoreEvidence) ||
    !Array.isArray(value.missing_requirements) ||
    !value.missing_requirements.every((entry) => typeof entry === "string") ||
    typeof value.reasoning !== "string" ||
    typeof value.tailoring !== "string" ||
    typeof value.model !== "string" ||
    typeof value.provider !== "string" ||
    !isNonNegativeInteger(value.profile_version) ||
    typeof value.updated_at !== "string"
  ) {
    throw new JobsRequestError(502, "invalid_payload", value);
  }
  const formulaVersion =
    value.formula_version === undefined ? 1 : value.formula_version;
  if (
    typeof formulaVersion !== "number" ||
    !Number.isInteger(formulaVersion) ||
    formulaVersion < 1
  ) {
    throw new JobsRequestError(502, "invalid_payload", value);
  }
  return {
    posting_id: value.posting_id,
    score: value.score,
    raw_score: value.raw_score,
    model_fit: value.model_fit,
    freshness: value.freshness,
    criteria: value.criteria,
    evidence: value.evidence,
    missing_requirements: value.missing_requirements as string[],
    reasoning: value.reasoning,
    tailoring: value.tailoring,
    model: value.model,
    provider: value.provider,
    profile_version: value.profile_version,
    updated_at: value.updated_at,
    formula_version: formulaVersion,
    assessment: parseAssessment(value.assessment),
    haircut_multiplier: parseOptionalNumber(value.haircut_multiplier),
    age_multiplier: parseOptionalNumber(value.age_multiplier),
    tier: parseOptionalString(value.tier),
    recommendation: parseOptionalString(value.recommendation),
  };
}

/** Strictly parse one persisted job evaluation (no usage receipt). */
export function parseJobEvaluation(body: unknown): JobEvaluation {
  if (!isRecord(body)) {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  return parseEvaluationFields(body);
}

function parseUsage(value: unknown): ScoreUsageDTO {
  if (
    !isRecord(value) ||
    !isOptionalCount(value.prompt_tokens) ||
    !isOptionalCount(value.completion_tokens) ||
    !isOptionalCount(value.total_tokens) ||
    !isCost(value.cost_usd) ||
    typeof value.measured !== "boolean"
  ) {
    throw new JobsRequestError(502, "invalid_payload", value);
  }
  return {
    prompt_tokens: (value.prompt_tokens as number | null) ?? null,
    completion_tokens: (value.completion_tokens as number | null) ?? null,
    total_tokens: (value.total_tokens as number | null) ?? null,
    cost_usd: (value.cost_usd as number | string | null) ?? null,
    measured: value.measured,
  };
}

/** Strictly parse the complete `POST /api/jobs/{id}/score` result. */
export function parseScoreResult(body: unknown): ScoreResult {
  if (!isRecord(body)) {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  const evaluation = parseEvaluationFields(body);
  if (
    !isCost(body.cost_usd) ||
    typeof body.created_at !== "string"
  ) {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  return {
    ...evaluation,
    usage: parseUsage(body.usage),
    cost_usd: (body.cost_usd as number | string | null) ?? null,
    created_at: body.created_at,
  };
}

function isBulkFailure(value: unknown): value is BulkScoreFailure {
  return (
    isRecord(value) &&
    typeof value.posting_id === "string" &&
    typeof value.status === "number" &&
    Number.isInteger(value.status) &&
    value.status >= 0 &&
    typeof value.detail === "string"
  );
}

function parseBulkScoreResponse(body: unknown, requestedIds: readonly string[]): BulkScoreResult {
  if (
    !isRecord(body) ||
    Object.keys(body).length !== 2 ||
    !Array.isArray(body.results) ||
    !Array.isArray(body.errors) ||
    !body.errors.every(isBulkFailure)
  ) {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  const results = body.results.map((result: unknown) => parseScoreResult(result));
  const resultIds = new Set(results.map((result) => result.posting_id));
  const errorIds = new Set(body.errors.map((failure) => failure.posting_id));
  const requestedIdSet = new Set(requestedIds);
  if (
    resultIds.size !== results.length ||
    errorIds.size !== body.errors.length ||
    body.errors.some((failure) => resultIds.has(failure.posting_id)) ||
    requestedIds.length !== resultIds.size + errorIds.size ||
    requestedIds.some((id) => !resultIds.has(id) && !errorIds.has(id)) ||
    [...resultIds, ...errorIds].some((id) => !requestedIdSet.has(id))
  ) {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  return { results, errors: body.errors as BulkScoreFailure[] };
}

function isPublicJobCard(card: unknown): card is PublicJobCard {
  return isRecord(card) && ["open", "closed", "unknown"].includes(String(card.status))
    && (card.last_checked === null || typeof card.last_checked === "string")
    && isRecord(card.fields) && Object.values(card.fields).every((v) => typeof v === "string")
    && isRecord(card.conflicts) && Object.values(card.conflicts).every((vs) =>
      Array.isArray(vs) && vs.every((v) => typeof v === "string"))
    && Array.isArray(card.sources) && card.sources.every((s) =>
      isRecord(s) && typeof s.field === "string" && typeof s.quote === "string"
      && typeof s.source === "string" && URL.canParse(s.source) && new URL(s.source).protocol === "https:"
      && typeof s.observed_at === "string" && typeof s.fresh === "boolean"
      && ["employer", "listing", "syndicated"].includes(String(s.kind)));
}

function parseDetail(body: unknown): JobDetailDTO {
  if (
    !isRecord(body) ||
    !isPosting(body.item) ||
    !(body.previous_id === null || typeof body.previous_id === "string") ||
    !(body.next_id === null || typeof body.next_id === "string")
  ) {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  const evaluation =
    body.evaluation === undefined || body.evaluation === null
      ? null
      : parseJobEvaluation(body.evaluation);
  return {
    item: body.item,
    ...(isPublicJobCard(body.public_check) ? { public_check: body.public_check } : {}),
    previous_id: body.previous_id as string | null,
    next_id: body.next_id as string | null,
    evaluation,
  };
}

function parseSelectionToken(body: unknown): JobSelectionTokenDTO {
  if (!isRecord(body) || typeof body.token !== "string" || typeof body.expires_at !== "string") {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  return { token: body.token, expires_at: body.expires_at };
}

function withOpenStatus(filter: JobFilter): JobFilter {
  return filter.action === "open" && filter.closed == null ? { ...filter, closed: false } : filter;
}

/**
 * Public filter fields for a server selection token. Page boundaries are
 * server-owned; sending them would only be ignored.
 */
function selectionFilterPayload(filter: JobFilter): Record<string, unknown> {
  const payload: Record<string, unknown> = { ...withOpenStatus(filter) };
  delete payload.page;
  delete payload.page_size;
  return Object.fromEntries(
    Object.entries(payload).filter(([, value]) => value !== undefined && value !== null),
  );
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
  return fetchJobPage(jobFilterToSearchParams(withOpenStatus(filter)), options);
}

/** Fetch only confirmed members. An older API may silently ignore an unknown query parameter. */
export async function listRunJobs(
  runId: string, page: number, options: RequestOptions = {},
): Promise<RunJobPage> {
  const params = jobFilterToSearchParams({
    sort: "adjusted", action: "open", archived: false, closed: false, page, page_size: 5,
  });
  params.set("run_id", runId);
  const result = await fetchJobPage(params, options);
  const run = "run" in result && isRecord(result.run) ? result.run : null;
  if (
    !("scope" in result) || result.scope !== "run" || run?.id !== runId ||
    typeof run.status !== "string" || !isNonNegativeInteger(run.observed_count) ||
    !runResultStates.some((state) => state === run.state)
  ) {
    throw new JobsRequestError(502, "invalid_run_results", null);
  }
  return result as RunJobPage;
}

async function fetchJobPage(params: URLSearchParams, options: RequestOptions): Promise<JobPageDTO> {
  const query = params.toString();
  const url = `${API_BASE}${JOBS_PATH}${query ? `?${query}` : ""}`;
  const body = await send(
    url,
    {
      method: "GET",
      signal: options.signal ?? undefined,
    },
    options,
  );
  const page = parsePage(body);
  // Older servers can ignore the filter. Never surface a known closure as an active role.
  if (params.get("closed") === "false") {
    return { ...page, items: page.items.filter((job) => !job.closed) };
  }
  return page;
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

function isStringOrNull(value: unknown): boolean {
  return value === null || typeof value === "string";
}

function parseJobState(body: unknown): JobStateDTO {
  if (
    !isRecord(body) ||
    !isJobAction(body.action) ||
    typeof body.archived !== "boolean" ||
    !isStringOrNull(body.note) ||
    !isStringOrNull(body.reason) ||
    !isStringOrNull(body.updated_at)
  ) {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  return {
    action: body.action,
    archived: body.archived,
    note: (body.note as string | null) ?? null,
    reason: (body.reason as string | null) ?? null,
    updated_at: (body.updated_at as string | null) ?? null,
  };
}

function isSavedView(value: unknown): value is SavedViewDTO {
  return (
    isRecord(value) &&
    typeof value.id === "string" &&
    typeof value.name === "string" &&
    typeof value.query === "string"
  );
}

function parseSavedViewList(body: unknown): SavedViewListDTO {
  if (!isRecord(body) || !Array.isArray(body.views) || !body.views.every(isSavedView)) {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  return { views: body.views };
}

function parseSavedView(body: unknown): SavedViewDTO {
  if (!isRecord(body) || !isSavedView(body.view)) {
    throw new JobsRequestError(502, "invalid_payload", body);
  }
  return body.view;
}

/**
 * Apply one action to a selection through the server.
 *
 * Accepted Task 18 transport boundary used by the triage queue and the Jobs
 * page; the Task 17 single-item endpoints remain for item-level calls:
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

/** Fetch one posting with its neighbors and any stored evaluation. */
export async function getJobDetail(
  jobId: string,
  filter: JobFilter,
  options: RequestOptions = {},
): Promise<JobDetailDTO> {
  const query = jobFilterToSearchParams(withOpenStatus(filter)).toString();
  const body = await send(
    `${API_BASE}${JOBS_PATH}/${encodeURIComponent(jobId)}${query ? `?${query}` : ""}`,
    { method: "GET", signal: options.signal ?? undefined },
    options,
  );
  return parseDetail(body);
}

/**
 * Score one posting with the caller's configured model and stored profile.
 *
 * `404` means an unknown posting, `422` a missing model or profile, `502` a
 * malformed provider answer and `503` an unreachable provider. Nothing is
 * synthesized from a failure: only a complete 2xx `ScoreResult` is returned.
 */
export async function scoreJob(
  jobId: string,
  options: RequestOptions = {},
): Promise<ScoreResult> {
  const body = await send(
    `${API_BASE}${JOBS_PATH}/${encodeURIComponent(jobId)}/score`,
    {
      method: "POST",
      signal: options.signal ?? undefined,
    },
    options,
  );
  return parseScoreResult(body);
}

export const MAX_SCORE_BATCH = 20;

/** Score a bounded selection of postings in one bulk request. */
export async function scoreJobs(
  ids: readonly string[],
  options: RequestOptions = {},
): Promise<BulkScoreResult> {
  if (
    ids.length === 0 ||
    ids.length > MAX_SCORE_BATCH ||
    ids.some((id) => typeof id !== "string" || id.length === 0) ||
    new Set(ids).size !== ids.length
  ) {
    throw new JobsRequestError(400, "invalid_request", ids);
  }
  const body = await send(
    `${API_BASE}${JOBS_PATH}/score`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ kind: "ids", ids }),
      signal: options.signal ?? undefined,
    },
    options,
  );
  return parseBulkScoreResponse(body, ids);
}

/** Mint a signed all-matching selection token for one filter. */
export async function createJobSelection(
  filter: JobFilter,
  options: RequestOptions = {},
): Promise<JobSelectionTokenDTO> {
  const body = await send(
    `${API_BASE}/jobs/selection`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ filter: selectionFilterPayload(filter) }),
      signal: options.signal ?? undefined,
    },
    options,
  );
  return parseSelectionToken(body);
}

/** Read the full per-user state of one posting. */
export async function getJobState(
  jobId: string,
  options: RequestOptions = {},
): Promise<JobStateDTO> {
  const body = await send(
    `${API_BASE}${JOBS_PATH}/${encodeURIComponent(jobId)}/state`,
    { method: "GET", signal: options.signal ?? undefined },
    options,
  );
  return parseJobState(body);
}

/** Replace the private note (and optional reason) for one posting. */
export async function updateJobNote(
  jobId: string,
  input: { note: string; reason?: string | null },
  options: RequestOptions = {},
): Promise<JobStateDTO> {
  const body = await send(
    `${API_BASE}${JOBS_PATH}/${encodeURIComponent(jobId)}/note`,
    {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ note: input.note, reason: input.reason ?? null }),
      signal: options.signal ?? undefined,
    },
    options,
  );
  return parseJobState(body);
}

/** List the caller's named saved filter views. */
export async function listSavedViews(
  options: RequestOptions = {},
): Promise<SavedViewListDTO> {
  const body = await send(
    `${API_BASE}${SAVED_VIEWS_PATH}`,
    { method: "GET", signal: options.signal ?? undefined },
    options,
  );
  return parseSavedViewList(body);
}

/** Persist a named filter view for the current user. */
export async function createSavedView(
  input: { name: string; query: string },
  options: RequestOptions = {},
): Promise<SavedViewDTO> {
  const body = await send(
    `${API_BASE}${SAVED_VIEWS_PATH}`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ name: input.name, query: input.query }),
      signal: options.signal ?? undefined,
    },
    options,
  );
  return parseSavedView(body);
}

/** Delete one named filter view for the current user. */
export async function deleteSavedView(
  viewId: string,
  options: RequestOptions = {},
): Promise<void> {
  await send(
    `${API_BASE}${SAVED_VIEWS_PATH}/${encodeURIComponent(viewId)}`,
    { method: "DELETE", signal: options.signal ?? undefined },
    options,
  );
}
