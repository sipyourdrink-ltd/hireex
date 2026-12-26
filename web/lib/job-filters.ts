export type JobSort = "recent" | "posted" | "adjusted" | "raw";
export type SortDirection = "asc" | "desc";

export const JOB_ACTIONS = [
  "open",
  "saved",
  "applied",
  "interview",
  "offer",
  "rejected",
  "skipped",
] as const;
export type JobAction = (typeof JOB_ACTIONS)[number];

export const WORK_TYPES = ["onsite", "hybrid", "remote"] as const;
export type WorkType = (typeof WORK_TYPES)[number];

export const JOB_SORTS: readonly JobSort[] = [
  "recent",
  "posted",
  "adjusted",
  "raw",
];

export const SORT_DIRECTIONS: readonly SortDirection[] = ["asc", "desc"];

export const DEFAULT_JOB_SORT: JobSort = "adjusted";
export const DEFAULT_PAGE = 1;
export const DEFAULT_PAGE_SIZE = 20;

const JOB_ACTION_SET: ReadonlySet<string> = new Set(JOB_ACTIONS);
const WORK_TYPE_SET: ReadonlySet<string> = new Set(WORK_TYPES);

const SORTABLE_JOB_SORT_SET: ReadonlySet<string> = new Set([
  "posted",
  "adjusted",
  "raw",
]);

export function isSortableJobSort(value: unknown): value is JobSort {
  return typeof value === "string" && SORTABLE_JOB_SORT_SET.has(value);
}

export function isJobAction(value: unknown): value is JobAction {
  return typeof value === "string" && JOB_ACTION_SET.has(value);
}

export function isWorkType(value: unknown): value is WorkType {
  return typeof value === "string" && WORK_TYPE_SET.has(value);
}

/**
 * One job-list query, mirroring the backend `JobFilter`.
 *
 * Absent and cleared values are both represented by omission, so a default
 * filter and an explicitly cleared one serialize to the same URL.
 */
export type JobFilter = {
  q?: string | null;
  role?: string | null;
  company?: string | null;
  source?: string | null;
  work_type?: WorkType | null;
  location?: string | null;
  posted_from?: string | null;
  posted_to?: string | null;
  collected_from?: string | null;
  collected_to?: string | null;
  action?: JobAction | null;
  archived?: boolean | null;
  closed?: boolean | null;
  min_score?: number | null;
  max_score?: number | null;
  sort?: JobSort;
  direction?: SortDirection | null;
  page?: number;
  page_size?: number;
};

const TEXT_KEYS = [
  "q",
  "role",
  "company",
  "source",
  "location",
  "posted_from",
  "posted_to",
  "collected_from",
  "collected_to",
] as const;

function isSort(value: string): value is JobSort {
  return (JOB_SORTS as readonly string[]).includes(value);
}

function isSortDirection(value: string): value is SortDirection {
  return (SORT_DIRECTIONS as readonly string[]).includes(value);
}

function numberParam(value: string | null): number | null | undefined {
  if (value === null || value.trim() === "") {
    return undefined;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : undefined;
}

function positiveInt(value: string | null, fallback: number): number | undefined {
  const parsed = numberParam(value);
  if (parsed === undefined || parsed === null) {
    return undefined;
  }
  if (!Number.isInteger(parsed) || parsed < 1) {
    return fallback;
  }
  return parsed;
}

function isPositiveInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 1;
}

/** Parse query parameters into filter state. Missing values stay omitted. */
export function jobFilterFromSearchParams(params: URLSearchParams): JobFilter {
  const filter: JobFilter = {};

  for (const key of TEXT_KEYS) {
    const value = params.get(key);
    if (value !== null && value !== "") {
      filter[key] = value;
    }
  }

  const workType = params.get("work_type");
  if (workType !== null && isWorkType(workType)) {
    filter.work_type = workType;
  }

  const action = params.get("action");
  if (action !== null && isJobAction(action)) {
    filter.action = action;
  }

  for (const key of ["archived", "closed"] as const) {
    const value = params.get(key);
    if (value === "true" || value === "false") {
      filter[key] = value === "true";
    }
  }

  const minScore = numberParam(params.get("min_score"));
  if (minScore !== undefined && minScore !== null) {
    filter.min_score = minScore;
  }
  const maxScore = numberParam(params.get("max_score"));
  if (maxScore !== undefined && maxScore !== null) {
    filter.max_score = maxScore;
  }

  const sort = params.get("sort");
  if (sort !== null) {
    filter.sort = isSort(sort) ? sort : DEFAULT_JOB_SORT;
  }

  const direction = params.get("direction");
  if (direction !== null && isSortDirection(direction)) {
    filter.direction = direction;
  }

  const page = positiveInt(params.get("page"), DEFAULT_PAGE);
  if (page !== undefined && page !== DEFAULT_PAGE) {
    filter.page = page;
  }
  const pageSize = positiveInt(params.get("page_size"), DEFAULT_PAGE_SIZE);
  if (pageSize !== undefined && pageSize !== DEFAULT_PAGE_SIZE) {
    filter.page_size = pageSize;
  }

  return filter;
}

/**
 * Serialize filter state into query parameters.
 *
 * Defaults (`sort=recent`, `page=1`, `page_size=20`) are omitted so a default
 * filter and a cleared one produce byte-identical URLs. `URLSearchParams`
 * percent-encodes values, so a literal `100%` survives as `100%25` and is never
 * interpreted as a wildcard.
 */
export function jobFilterToSearchParams(filter: JobFilter): URLSearchParams {
  const params = new URLSearchParams();

  for (const key of TEXT_KEYS) {
    const value = filter[key];
    if (typeof value === "string" && value !== "") {
      params.set(key, value);
    }
  }

  if (filter.work_type) {
    params.set("work_type", filter.work_type);
  }
  if (filter.action) {
    params.set("action", filter.action);
  }
  if (typeof filter.archived === "boolean") {
    params.set("archived", String(filter.archived));
  }
  if (typeof filter.closed === "boolean") {
    params.set("closed", String(filter.closed));
  }
  if (typeof filter.min_score === "number" && Number.isFinite(filter.min_score)) {
    params.set("min_score", String(filter.min_score));
  }
  if (typeof filter.max_score === "number" && Number.isFinite(filter.max_score)) {
    params.set("max_score", String(filter.max_score));
  }
  if (filter.sort && filter.sort !== DEFAULT_JOB_SORT) {
    params.set("sort", filter.sort);
  }
  if (filter.direction === "asc" || filter.direction === "desc") {
    params.set("direction", filter.direction);
  }
  if (
    isPositiveInteger(filter.page) &&
    filter.page !== DEFAULT_PAGE
  ) {
    params.set("page", String(filter.page));
  }
  if (
    isPositiveInteger(filter.page_size) &&
    filter.page_size !== DEFAULT_PAGE_SIZE
  ) {
    params.set("page_size", String(filter.page_size));
  }

  return params;
}

const LEGACY_ACTION_PATHS: Record<string, JobAction> = {
  applied: "applied",
  skipped: "skipped",
  rejected: "rejected",
};

function pathSegments(pathname: string): string[] {
  const segments = pathname.split("/").filter(Boolean);
  if (segments[0] === "ru" || segments[0] === "he") {
    return segments.slice(1);
  }
  return segments;
}

function legacyState(pathname: string, params: URLSearchParams): JobFilter | null {
  const segments = pathSegments(pathname);
  if (segments.length !== 1) {
    return null;
  }
  const [segment] = segments;

  if (segment === "applied" || segment === "skipped" || segment === "rejected") {
    return { action: LEGACY_ACTION_PATHS[segment] };
  }
  if (segment === "archived") {
    return { archived: true };
  }
  if (segment === "triage") {
    return { action: "open", archived: false, closed: false };
  }
  if (segment === "history") {
    const status = params.get("status");
    if (status === "applied" || status === "skipped" || status === "rejected") {
      return { action: LEGACY_ACTION_PATHS[status] };
    }
    if (status === "archived") {
      return { archived: true };
    }
  }
  return null;
}

/**
 * Build filter state from a URL, including legacy status routes.
 *
 * `/applied`, `/skipped`, and `/rejected` lock their action without changing
 * the archive filter, so normal and archived rows remain included;
 * `/archived` selects the independent archive flag; `/history?status=...` maps
 * to the same states; `/triage` is the open, non-archived queue. Explicit
 * legacy state wins over conflicting query parameters.
 */
export function jobFilterFromUrl(input: string | URL): JobFilter {
  const url = new URL(String(input), "http://localhost");
  const filter = jobFilterFromSearchParams(url.searchParams);
  const legacy = legacyState(url.pathname, url.searchParams);
  return legacy === null ? filter : { ...filter, ...legacy };
}
