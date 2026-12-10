import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";

const navigation = vi.hoisted(() => ({
  replace: vi.fn(),
  push: vi.fn(),
  params: new URLSearchParams(),
}));

const i18nState = vi.hoisted(() => ({
  calls: [] as string[],
  catalog: {
    "triage.actionOpen": "Open",
    "jobs.filters.searchLabel": "Search",
    "jobs.columns.role": "Role",
    "jobs.columns.company": "Company",
    "jobs.columns.source": "Source",
    "jobs.columns.location": "Location",
    "jobs.columns.posted": "Posted",
    "jobs.columns.score": "Fit",
    "jobs.columns.status": "Status",
    "jobs.columns.actions": "Actions",
    "jobs.columns.label": "Columns",
    "jobs.resizeColumn": "Resize {column} column",
    "jobs.actions.open": "Mark open",
    "jobs.actions.saved": "Save",
    "jobs.actions.applied": "Mark applied",
    "jobs.actions.interview": "Interview",
    "jobs.actions.offer": "Offer",
    "jobs.actions.rejected": "Reject",
    "jobs.actions.skipped": "Skip",
    "jobs.select.row": "Select {title}",
    "jobs.select.all": "Select all rows",
    "jobs.select.matching": "Select all {count} matching",
    "jobs.clearMatching": "Select visible rows only",
    "jobs.bulk.selected": "{count} selected",
    "jobs.density.label": "Density",
    "jobs.density.comfortable": "Comfortable",
    "jobs.density.compact": "Compact",
    "jobs.table.caption": "Job postings",
    "jobs.table.openJob": "Open details for {title}",
    "jobs.source.original": "Open original posting",
    "jobs.drawer.previous": "Previous job",
    "jobs.drawer.next": "Next job",
    "jobs.drawer.close": "Close details",
    "jobs.drawer.criteria": "Fit criteria",
    "jobs.drawer.evidence": "Evidence",
    "jobs.drawer.missingEvidence": "No evidence recorded",
    "jobs.drawer.similar": "Similar postings",
    "jobs.drawer.noSimilar": "None found",
    "jobs.drawer.duplicate": "Possible duplicate, similarity {percent}%",
    "jobs.drawer.duplicateOf": "Duplicate of {id}",
    "jobs.drawer.unscored": "Not scored yet. No criteria or evidence is recorded.",
    "jobs.drawer.tailoring": "Tailoring hint",
    "jobs.drawer.fit": "{score}% fit",
    "jobs.drawer.weight": "{score} of {weight}",
    "jobs.drawer.description": "Posting details",
    "jobs.drawer.detailsUnavailable": "Criteria and evidence are not available for this posting yet.",
    "jobs.drawer.dealbreaker_title": "Dealbreaker",
    "jobs.drawer.dealbreaker_copy": "This role asks for {missing} — outside your declared experience.",
    "jobs.drawer.copy_summary": "Copy summary",
    "jobs.drawer.copy_summary_done": "Summary copied",
    "jobs.drawer.copy_summary_failed": "Could not copy summary",
    "jobs.status.open": "Open",
    "jobs.status.saved": "Saved",
    "jobs.status.applied": "Applied",
    "jobs.status.interview": "Interview",
    "jobs.status.offer": "Offer",
    "jobs.status.rejected": "Rejected",
    "jobs.status.skipped": "Skipped",
    "jobs.criterion.met": "met",
    "jobs.criterion.notMet": "not met",
    "jobs.criterion.unknown": "unknown",
    "jobs.score.action": "Score",
    "jobs.score.rescore": "Rescore",
    "jobs.score.busy": "Scoring…",
    "jobs.score.raw": "Model fit {score}%",
    "jobs.score.freshness": "Freshness {score}%",
    "jobs.score.missing": "Missing requirements",
    "jobs.score.reasoning": "Reasoning",
    "jobs.score.source.posting": "Posting",
    "jobs.score.source.profile": "Profile",
    "jobs.score.error.model": "No model is configured. Add a model provider in settings and try again.",
    "jobs.score.error.profile": "No profile is saved yet. Save a profile before scoring.",
    "jobs.score.error.provider": "The model provider is unavailable. Try again later.",
    "jobs.score.error.malformed": "The model returned an unusable answer, so nothing was saved.",
    "jobs.score.error.notFound": "This posting no longer exists.",
    "jobs.score.error.network": "The API is offline. Check the service and try again.",
    "jobs.score.error.generic": "Scoring failed.",
  } as Record<string, string>,
  ru: {
    "jobs.status.open": "Открыта",
    "jobs.status.saved": "Сохранена",
    "jobs.status.applied": "Отклик",
    "jobs.status.interview": "Собеседование",
    "jobs.status.offer": "Оффер",
    "jobs.status.rejected": "Отклонена",
    "jobs.status.skipped": "Пропущена",
  } as Record<string, string>,
}));

vi.mock("@/i18n", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/i18n")>();
  return {
    ...actual,
    t: (locale: string, key: string, values: Record<string, string | number> = {}) => {
      i18nState.calls.push(key);
      const localized = locale === "ru" ? i18nState.ru[key] : undefined;
      const template = localized ?? i18nState.catalog[key];
      if (template === undefined) {
        throw new Error(`missing test translation ${key} for ${locale}`);
      }
      return template.replace(/\{(\w+)\}/g, (match, name: string) =>
        name in values ? String(values[name]) : match,
      );
    },
  };
});

vi.mock("next/navigation", () => ({
  usePathname: () => "/jobs",
  useRouter: () => navigation,
  useSearchParams: () => navigation.params,
}));

vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}));

// Canonical Task 19 contract: the components consume the backend DTO and
// action/sort/selection vocabulary directly. No second query model.
import type { Locale } from "@/i18n";
import type { JobAction, JobPostingDTO, JobSelection, JobSort, SortDirection } from "@/lib/jobs-api";

// Intentionally the only production component imports. Until Task 20 lands,
// the suite must fail with "Failed to resolve import
// \"@/components/jobs-table\"" — never with fixture or type errors.
import {
  DEFAULT_COLUMN_WIDTHS,
  JobsTable,
  JOBS_PREFERENCES_STORAGE_KEY,
  computeGridWindow,
  computeVirtualWindow,
  loadJobsPreferences,
  saveJobsPreferences,
} from "@/components/jobs-table";
import { JOB_MESSAGE_KEYS, JobDrawer } from "@/components/job-drawer";

/* -------------------------------------------------------------------------
 * Public contract for Task 20.
 *
 * `JobPostingDTO`, `JobAction`, `JobSort` and `JobSelection` come from
 * `@/lib/jobs-api` / `@/lib/job-filters`; none of them are redefined here.
 * The drawer-only fit detail that the posting DTO does not carry is a named
 * extension, `JobDrawerDetails`, and is expected to be exported by
 * `@/components/job-drawer`.
 * ---------------------------------------------------------------------- */

type JobPresentation = "table" | "cards" | "compact";
type JobDensity = "comfortable" | "compact";
type JobColumn = "role" | "company" | "source" | "location" | "posted" | "score" | "status";
type JobsViewPreferences = {
  columns: JobColumn[];
  density: JobDensity;
  widths?: Partial<Record<JobColumn, number>>;
};

interface JobEvidence {
  id: string;
  label: string;
  quote: string;
  section: string | null;
}

interface JobCriterion {
  key: string;
  label: string;
  score: number;
  weight: number;
  met: boolean | null;
  evidence_ids: string[];
}

/** Fit/provenance detail that is not part of the posting list DTO. */
interface JobDrawerDetails {
  criteria: JobCriterion[];
  evidence: JobEvidence[];
  similar: JobPostingDTO[];
  tailoring_hint: string | null;
}

interface JobsTableProps {
  locale: Locale;
  jobs: JobPostingDTO[];
  total: number;
  presentation: JobPresentation;
  sort: JobSort;
  direction: SortDirection | null;
  onSortChange: (sort: JobSort, direction: SortDirection | null) => void;
  selection: string[];
  onSelectionChange: (ids: string[]) => void;
  allMatchingToken: string | null;
  onRequestAllMatching: () => void;
  onClearAllMatching: () => void;
  onRowAction: (action: JobAction, job: JobPostingDTO) => void;
  onBulkAction: (action: JobAction, selection: JobSelection) => void;
  preferences: JobsViewPreferences;
  onPreferencesChange: (next: JobsViewPreferences) => void;
  openJobId: string | null;
  drawerJob: JobPostingDTO | null;
  drawerDetails: JobDrawerDetails | null;
  previousJobId: string | null;
  nextJobId: string | null;
  onOpenJobChange: (id: string | null) => void;
  onOpenSimilarJob?: (id: string) => void;
  onScore?: (id: string) => void;
  scoreBusy?: boolean;
  profileReadiness?: "loading" | "ready" | "missing" | "unavailable";
  onProfileRetry?: () => void;
  scoreError?: string | null;
}

interface JobDrawerProps {
  locale: Locale;
  job: JobPostingDTO | null;
  details: JobDrawerDetails | null;
  previousJobId: string | null;
  nextJobId: string | null;
  onOpenJobChange: (id: string | null) => void;
  onRowAction: (action: JobAction, job: JobPostingDTO) => void;
}

const ALL_COLUMNS: JobColumn[] = [
  "role",
  "company",
  "source",
  "location",
  "posted",
  "score",
  "status",
];

const CANONICAL_ACTIONS: JobAction[] = [
  "open",
  "saved",
  "applied",
  "interview",
  "offer",
  "rejected",
  "skipped",
];

/* -------------------------------------------------------------------------
 * Synthetic, complete DTO fixtures (no network, no personal data).
 * ---------------------------------------------------------------------- */

function posting(
  overrides: Partial<JobPostingDTO> & Pick<JobPostingDTO, "id" | "title">,
): JobPostingDTO {
  return {
    url: "https://boards.example.com/northwind/jobs/1",
    attribution: "Northwind",
    source: "greenhouse",
    source_job_id: "gh-1",
    company: "Northwind",
    location: "Berlin, Germany",
    work_type: "remote",
    salary_min: 90000,
    salary_max: 110000,
    salary_currency: "EUR",
    salary_period: "year",
    keywords: ["typescript", "react"],
    description: "Build the customer-facing workspace.",
    posted_at: "2026-12-01T09:00:00Z",
    collected_at: "2026-12-02T06:30:00Z",
    first_seen_at: "2026-12-02T06:30:00Z",
    last_seen_at: "2026-12-07T06:30:00Z",
    action: "open",
    archived: false,
    score: 80,
    duplicate: null,
    ...overrides,
  };
}

function details(overrides: Partial<JobDrawerDetails> = {}): JobDrawerDetails {
  return {
    criteria: [],
    evidence: [],
    similar: [],
    tailoring_hint: null,
    ...overrides,
  };
}

const seniorReact = posting({
  id: "j-senior-react",
  title: "Senior Frontend Engineer",
  score: 87,
});

const seniorReactDetails = details({
  criteria: [
    { key: "seniority", label: "Seniority", score: 28, weight: 30, met: true, evidence_ids: ["e-1"] },
    {
      key: "stack",
      label: "React and TypeScript",
      score: 31,
      weight: 35,
      met: true,
      evidence_ids: ["e-2", "e-3"],
    },
    {
      key: "location",
      label: "Remote in EU timezones",
      score: 12,
      weight: 20,
      met: null,
      evidence_ids: [],
    },
    {
      key: "comp",
      label: "Compensation range",
      score: 16,
      weight: 15,
      met: true,
      evidence_ids: ["e-4"],
    },
  ],
  evidence: [
    {
      id: "e-1",
      label: "Experience",
      quote: "6+ years building production web applications",
      section: "Requirements",
    },
    {
      id: "e-2",
      label: "Stack",
      quote: "Deep TypeScript and React expertise",
      section: "Requirements",
    },
    {
      id: "e-3",
      label: "Bonus",
      quote: "Design systems and accessibility",
      section: "Nice to have",
    },
    {
      id: "e-4",
      label: "Compensation",
      quote: "EUR 90,000 - EUR 110,000",
      section: "Benefits",
    },
  ],
  similar: [posting({ id: "j-staff-platform", title: "Staff Platform Engineer", company: "Contoso" })],
  tailoring_hint: "Lead with the accessibility work from your last role.",
});

const staffPlatform = posting({
  id: "j-staff-platform",
  title: "Staff Platform Engineer",
  company: "Contoso",
  action: "saved",
  score: 74,
  duplicate: { duplicate_of: "j-senior-react", similarity: 0.93 },
});

const staffPlatformDetails = details({
  criteria: [
    {
      key: "scope",
      label: "Platform scope",
      score: 40,
      weight: 50,
      met: true,
      evidence_ids: ["e-5"],
    },
  ],
  evidence: [
    {
      id: "e-5",
      label: "Scope",
      quote: "Own the internal developer platform",
      section: "About the role",
    },
  ],
});

const productDesigner = posting({
  id: "j-product-designer",
  title: "Product Designer",
  company: "Fabrikam",
  action: "open",
  score: null,
  description: "A posting that has not been scored.",
});

const dataEngineer = posting({
  id: "j-data-engineer",
  title: "Data Engineer",
  company: "Initech",
  action: "applied",
  score: 61,
});

const mlEngineer = posting({
  id: "j-ml-engineer",
  title: "ML Engineer",
  company: "Umbrella",
  action: "skipped",
  archived: true,
  score: 92,
});

const pageJobs: JobPostingDTO[] = [
  seniorReact,
  staffPlatform,
  productDesigner,
  dataEngineer,
  mlEngineer,
];

const titlesById = new Map(pageJobs.map((record) => [record.id, record.title]));

const offPageJob = posting({
  id: "j-off-page",
  title: "Principal Engineer",
  company: "Globex",
  score: 95,
});

const offPageDetails = details({
  criteria: [
    {
      key: "lead",
      label: "Technical leadership",
      score: 45,
      weight: 50,
      met: true,
      evidence_ids: ["e-9"],
    },
  ],
  evidence: [
    { id: "e-9", label: "Leadership", quote: "Lead a group of platform teams", section: "Role" },
  ],
});

const PAGE_TOTAL = 42;
const ALL_MATCHING_TOKEN = "sel_token_42";

/* -------------------------------------------------------------------------
 * Helpers
 * ---------------------------------------------------------------------- */

type Spies = {
  onSortChange: Mock<(sort: JobSort, direction: SortDirection | null) => void>;
  onSelectionChange: Mock<(ids: string[]) => void>;
  onRequestAllMatching: Mock<() => void>;
  onClearAllMatching: Mock<() => void>;
  onRowAction: Mock<(action: JobAction, job: JobPostingDTO) => void>;
  onBulkAction: Mock<(action: JobAction, selection: JobSelection) => void>;
  onPreferencesChange: Mock<(next: JobsViewPreferences) => void>;
  onOpenJobChange: Mock<(id: string | null) => void>;
};

function spies(): Spies {
  return {
    onSortChange: vi.fn<(sort: JobSort, direction: SortDirection | null) => void>(),
    onSelectionChange: vi.fn<(ids: string[]) => void>(),
    onRequestAllMatching: vi.fn<() => void>(),
    onClearAllMatching: vi.fn<() => void>(),
    onRowAction: vi.fn<(action: JobAction, job: JobPostingDTO) => void>(),
    onBulkAction: vi.fn<(action: JobAction, selection: JobSelection) => void>(),
    onPreferencesChange: vi.fn<(next: JobsViewPreferences) => void>(),
    onOpenJobChange: vi.fn<(id: string | null) => void>(),
  };
}

type TableProps = JobsTableProps;

function tableProps(overrides: Partial<TableProps> = {}, s: Spies = spies()): TableProps {
  return {
    locale: "en",
    profileReadiness: "ready",
    jobs: pageJobs,
    total: PAGE_TOTAL,
    presentation: "table",
    sort: "adjusted",
    direction: "desc",
    selection: [],
    allMatchingToken: null,
    preferences: { columns: ALL_COLUMNS, density: "comfortable" },
    openJobId: null,
    drawerJob: null,
    drawerDetails: null,
    previousJobId: null,
    nextJobId: null,
    ...s,
    ...overrides,
  };
}

function renderTable(overrides: Partial<TableProps> = {}) {
  const bound = spies();
  const props = tableProps(overrides, bound);
  const view = render(<JobsTable {...props} />);
  return { ...view, spies: bound, props };
}

function rerenderTable(
  view: ReturnType<typeof renderTable>,
  overrides: Partial<TableProps> = {},
) {
  const props = tableProps({ ...view.props, ...overrides }, view.spies);
  view.rerender(<JobsTable {...props} />);
  return props;
}

function jobIdsIn(container: HTMLElement): string[] {
  return Array.from(container.querySelectorAll<HTMLElement>("[data-job-id]"))
    .map((node) => node.getAttribute("data-job-id"))
    .filter((id): id is string => id !== null);
}

const ROW_ACTIONS: JobAction[] = ["saved", "applied", "skipped", "rejected"];

function actionKeysIn(scope: HTMLElement): string[] {
  return Array.from(scope.querySelectorAll<HTMLElement>("[data-job-action]"))
    .map((node) => node.getAttribute("data-job-action"))
    .filter((action): action is string => action !== null)
    .sort();
}

async function openColumnsMenu(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByTestId("columns-toggle"));
}

async function openRowActions(user: ReturnType<typeof userEvent.setup>, row: HTMLElement) {
  const trigger = within(row).getByRole("button", { name: /^Actions: / });
  await user.click(trigger);
  return screen.getByRole("menu");
}

async function clickRowAction(
  user: ReturnType<typeof userEvent.setup>,
  row: HTMLElement,
  action: JobAction,
) {
  await openRowActions(user, row);
  const item = document.querySelector<HTMLElement>(`[data-job-action="${action}"]`) as HTMLElement;
  await user.click(item);
  return item;
}

const originalMatchMedia = window.matchMedia;

function installBreakpointMedia(initial: boolean) {
  let matches = initial;
  const query = "(min-width: 768px)";
  const listeners = new Set<(event: MediaQueryListEvent) => void>();
  const list = {
    get matches() {
      return matches;
    },
    media: query,
    onchange: null,
    addEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => {
      listeners.add(listener);
    },
    removeEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => {
      listeners.delete(listener);
    },
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => false,
  } as unknown as MediaQueryList;
  window.matchMedia = ((candidate: string) =>
    candidate === query ? list : originalMatchMedia(candidate)) as typeof window.matchMedia;
  return {
    set(next: boolean) {
      matches = next;
      for (const listener of listeners) {
        listener({ matches: next, media: query } as MediaQueryListEvent);
      }
    },
  };
}

function setSearchParams(query: string) {
  navigation.params = new URLSearchParams(query);
}

beforeEach(() => {
  localStorage.clear();
  navigation.replace.mockReset();
  navigation.push.mockReset();
  navigation.params = new URLSearchParams();
  i18nState.calls.length = 0;
});

afterEach(() => {
  window.matchMedia = originalMatchMedia;
  vi.unstubAllGlobals();
});

/* -------------------------------------------------------------------------
 * JOB-01, JOB-05, JOB-12, JOB-16: one query model across presentations and
 * one inspectable drawer.
 * ---------------------------------------------------------------------- */

describe("jobs table, cards and drawer equivalence", () => {
  it("test_table_cards_drawer_are_equivalent_and_accessible", async () => {
    const user = userEvent.setup();
    const view = renderTable();

    const table = screen.getByTestId("jobs-table");
    expect(table).toHaveAttribute("data-presentation", "table");
    expect(screen.getByRole("table")).toBeInTheDocument();
    const pageIds = [
      "j-senior-react",
      "j-staff-platform",
      "j-product-designer",
      "j-data-engineer",
      "j-ml-engineer",
    ];
    expect(jobIdsIn(table)).toEqual(pageIds);
    const titles = new Map(pageJobs.map((record) => [record.id, record.title]));

    const firstRow = table.querySelector<HTMLElement>('[data-job-id="j-senior-react"]') as HTMLElement;
    expect(actionKeysIn(firstRow)).toEqual([]);
    await openRowActions(user, firstRow);
    const tableActionSet = actionKeysIn(document.body);
    expect(tableActionSet).toEqual(expect.arrayContaining(ROW_ACTIONS));
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    for (const id of jobIdsIn(table)) {
      const row = table.querySelector(`[data-job-id="${id}"]`) as HTMLElement;
      expect(row).toBeTruthy();
      expect(actionKeysIn(row)).toEqual([]);
      expect(within(row).getByRole("button", { name: /^Actions: / })).toBeInTheDocument();
      expect(row.querySelectorAll("[data-quick-action]")).toHaveLength(["saved","open"].includes(pageJobs.find(job => job.id === id)!.action) ? 1 : 0);
      expect(row.querySelector("[data-open-job]")).toBeNull();
      // Opening the drawer is not a job action; the original site is separate.
      // Every row checkbox is labelled with the record it selects (JOB-05).
      const checkbox = row.querySelector<HTMLElement>('[role="checkbox"]');
      expect(checkbox).toBeTruthy();
      expect(checkbox?.getAttribute("aria-label")).toContain(titles.get(id) as string);
    }

    // Same records and the same actions in every presentation.
    rerenderTable(view, { presentation: "cards" });
    const cards = screen.getByTestId("jobs-cards");
    expect(jobIdsIn(cards)).toEqual(pageIds);
    for (const id of jobIdsIn(cards)) {
      const card = cards.querySelector(`[data-job-id="${id}"]`) as HTMLElement;
      expect(actionKeysIn(card)).toEqual([]);
      expect(card.querySelector("[data-open-job]")).toBeNull();
      expect(card.querySelectorAll("[data-quick-action]")).toHaveLength(["saved","open"].includes(pageJobs.find(job => job.id === id)!.action) ? 1 : 0);
      const cardMenu = await openRowActions(user, card);
      expect(actionKeysIn(document.body)).toEqual(expect.arrayContaining(ROW_ACTIONS));
      expect(cardMenu.querySelector("[data-open-original]")).toBeTruthy();
      await user.keyboard("{Escape}");
    }

    // Cards must not nest interactive elements inside one another (JOB-16).
    for (const card of Array.from(cards.querySelectorAll<HTMLElement>("[data-job-id]"))) {
      for (const control of Array.from(
        card.querySelectorAll<HTMLElement>("a,button,input,select,textarea,[role='button'],[role='link']"),
      )) {
        expect(control.querySelector("a,button,input,select,textarea,[role='button'],[role='link']")).toBeNull();
      }
    }

    rerenderTable(view, { presentation: "compact" });
    const compact = screen.getByTestId("jobs-compact");
    expect(jobIdsIn(compact)).toEqual(pageIds);
    for (const id of jobIdsIn(compact)) {
      const row = compact.querySelector(`[data-job-id="${id}"]`) as HTMLElement;
      expect(actionKeysIn(row)).toEqual([]);
    }

    // Per-row actions in the menu emit the canonical state name and DTO.
    const compactRow = compact.querySelector<HTMLElement>(
      '[data-job-id="j-product-designer"]',
    ) as HTMLElement;
    const saveInCompact = await clickRowAction(user, compactRow, "saved");
    expect(saveInCompact).toBeTruthy();
    expect(view.spies.onRowAction).toHaveBeenCalledWith(
      "saved",
      expect.objectContaining({ id: "j-product-designer" }),
    );

    // Opening a row is a deep link: controlled change plus list URL.
    rerenderTable(view, { presentation: "table" });
    const liveTable = screen.getByTestId("jobs-table");
    await user.click(
      liveTable.querySelector('[data-job-id="j-staff-platform"]') as HTMLElement,
    );
    expect(view.spies.onOpenJobChange).toHaveBeenCalledWith("j-staff-platform");
    expect(navigation.replace).toHaveBeenCalledWith("/jobs?job=j-staff-platform", { scroll: false });

    // Drawer: same DTO, real criteria and verbatim evidence (not decoration).
    rerenderTable(view, {
      openJobId: "j-staff-platform",
      drawerJob: staffPlatform,
      drawerDetails: staffPlatformDetails,
      previousJobId: "j-senior-react",
      nextJobId: "j-product-designer",
    });
    const drawer = await screen.findByRole("dialog");
    expect(drawer).toHaveAttribute("data-testid", "job-drawer");
    expect(drawer).toHaveAccessibleName(/Staff Platform Engineer/);
    expect(within(drawer).getByText("Staff Platform Engineer")).toBeInTheDocument();
    await user.click(within(drawer).getByRole("tab", { name: "Evidence" }));
    expect(within(drawer).getByText("Own the internal developer platform")).toBeInTheDocument();
    await user.click(within(drawer).getByRole("tab", { name: "Match" }));
    expect(within(drawer).getByText("Platform scope")).toBeInTheDocument();

    // Drawer exposes the full canonical action vocabulary; original-site
    // opening stays a separate link and never becomes a job action.
    await user.click(within(drawer).getByRole("button", { name: "More actions" }));
    const drawerActions = Array.from(new Set([
      ...actionKeysIn(drawer),
      ...actionKeysIn(document.body),
    ]));
    expect(drawerActions).toEqual(expect.arrayContaining(CANONICAL_ACTIONS));
    for (const action of drawerActions) {
      expect(CANONICAL_ACTIONS).toContain(action);
    }
    await user.keyboard("{Escape}");
    await user.click(within(drawer).getByRole("tab", { name: "Posting" }));
    const drawerOriginal = drawer.querySelector<HTMLAnchorElement>("[data-open-original]");
    expect(drawerOriginal?.getAttribute("href")).toBe(staffPlatform.url);
    expect(drawerOriginal).toHaveAttribute("target", "_blank");
    expect(drawerOriginal?.getAttribute("rel")).toMatch(/noopener/);
    expect(drawer.querySelector('[data-job-action="openOriginal"]')).toBeNull();

    await user.click(within(drawer).getByTestId("drawer-next"));
    expect(view.spies.onOpenJobChange).toHaveBeenCalledWith("j-product-designer");
    await user.click(within(drawer).getByTestId("drawer-previous"));
    expect(view.spies.onOpenJobChange).toHaveBeenCalledWith("j-senior-react");
  });

  it("opens a row directly and performs quick actions without a separate Open button", async () => {
    const user = userEvent.setup();
    const view = renderTable();
    const row = screen.getByTestId("jobs-table").querySelector<HTMLElement>(
      '[data-job-id="j-senior-react"]',
    ) as HTMLElement;

    expect(row.querySelector("[data-open-job]")).toBeNull();
    await user.click(within(row).getByText("Senior Frontend Engineer"));
    expect(view.spies.onOpenJobChange).toHaveBeenCalledWith("j-senior-react");
    expect(navigation.replace).toHaveBeenCalledWith("/jobs?job=j-senior-react", { scroll: false });

    for (const [action, label] of [
      ["saved", "Save"],
      ["applied", "Mark applied"],
      ["skipped", "Skip"],
    ] as const) {
      if (action === "saved") {
        const button = within(row).getByRole("button", { name: `${label}: Senior Frontend Engineer` });
        expect(button).toHaveAttribute("data-quick-action", action);
        await user.click(button);
      } else {
        const menu = await openRowActions(user, row);
        await user.click(within(menu).getByRole("menuitemradio", { name: label }));
      }
      expect(view.spies.onRowAction).toHaveBeenCalledWith(
        action,
        expect.objectContaining({ id: "j-senior-react" }),
      );
    }
    expect(view.spies.onOpenJobChange).toHaveBeenCalledTimes(1);
  });

  it("drawer nav is disabled at the edges and closes back to the list URL", async () => {
    const user = userEvent.setup();
    const view = renderTable({
      openJobId: "j-senior-react",
      drawerJob: seniorReact,
      drawerDetails: seniorReactDetails,
      previousJobId: null,
      nextJobId: "j-staff-platform",
    });

    const drawer = await screen.findByRole("dialog");
    expect(within(drawer).getByTestId("drawer-previous")).toBeDisabled();
    expect(within(drawer).getByTestId("drawer-next")).toBeEnabled();

    await user.click(within(drawer).getByTestId("drawer-close"));
    expect(view.spies.onOpenJobChange).toHaveBeenCalledWith(null);
    expect(navigation.replace).toHaveBeenCalledWith("/jobs", { scroll: false });
  });

  it("drawer traps focus, restores it and closes on Escape", async () => {
    const user = userEvent.setup();
    const view = renderTable();

    const trigger = screen
      .getByTestId("jobs-table")
      .querySelector<HTMLElement>('[data-job-id="j-senior-react"]');
    trigger?.focus();

    rerenderTable(view, {
      openJobId: "j-senior-react",
      drawerJob: seniorReact,
      drawerDetails: seniorReactDetails,
      nextJobId: "j-staff-platform",
    });
    const drawer = await screen.findByRole("dialog");
    expect(drawer).toHaveAttribute("aria-modal", "true");
    await waitFor(() => expect(drawer.contains(document.activeElement)).toBe(true));

    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(view.spies.onOpenJobChange).toHaveBeenCalledWith(null);
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });

  it("drawer opens an off-page deep link without inventing a table row", async () => {
    const user = userEvent.setup();
    renderTable({
      openJobId: offPageJob.id,
      drawerJob: offPageJob,
      drawerDetails: offPageDetails,
      previousJobId: null,
      nextJobId: null,
    });

    const drawer = await screen.findByRole("dialog");
    expect(drawer).toHaveAccessibleName(/Principal Engineer/);
    await user.click(within(drawer).getByRole("tab", { name: "Evidence" }));
    expect(within(drawer).getByText("Lead a group of platform teams")).toBeInTheDocument();
    expect(jobIdsIn(screen.getByTestId("jobs-table"))).not.toContain(offPageJob.id);
    expect(navigation.replace).not.toHaveBeenCalled();
  });

  it("drawer is honest about unscored jobs and criteria without evidence", async () => {
    const user = userEvent.setup();
    const view = renderTable({
      openJobId: "j-senior-react",
      drawerJob: seniorReact,
      drawerDetails: seniorReactDetails,
      nextJobId: "j-product-designer",
    });

    const drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("tab", { name: "Evidence" }));
    for (const quote of [
      "6+ years building production web applications",
      "Deep TypeScript and React expertise",
      "Design systems and accessibility",
      "EUR 90,000 - EUR 110,000",
    ]) {
      expect(within(drawer).getByText(quote)).toBeInTheDocument();
    }
    await user.click(within(drawer).getByRole("tab", { name: "Summary" }));
    expect(within(drawer).getByText("Lead with the accessibility work from your last role.")).toBeInTheDocument();
    await user.click(within(drawer).getByRole("tab", { name: "Match" }));
    const missing = drawer.querySelectorAll('[data-missing="true"]');
    expect(missing.length).toBe(1);
    expect(within(within(drawer).getByTestId("score-breakdown")).getByText("Remote in EU timezones")).toBeInTheDocument();

    rerenderTable(view, {
      openJobId: "j-staff-platform",
      drawerJob: staffPlatform,
      drawerDetails: staffPlatformDetails,
    });
    const duplicateDrawer = await screen.findByRole("dialog");
    await user.click(within(duplicateDrawer).getByRole("tab", { name: "Posting" }));
    const duplicate = within(duplicateDrawer).getByTestId("drawer-duplicate");
    expect(duplicate.textContent?.trim()).not.toBe("");

    rerenderTable(view, {
      openJobId: "j-product-designer",
      drawerJob: productDesigner,
      drawerDetails: details(),
      previousJobId: "j-senior-react",
      nextJobId: "j-data-engineer",
    });
    const unscored = await screen.findByRole("dialog");
    await user.click(within(unscored).getByRole("tab", { name: "Summary" }));
    const unscoredNotice = within(unscored).getByTestId("drawer-unscored");
    expect(unscoredNotice.textContent?.trim()).not.toBe("");
    expect(unscoredNotice.textContent).not.toMatch(/\b0\s*%/);
    expect(unscored.querySelectorAll('[data-testid="drawer-evidence"]').length).toBe(0);
    expect(unscored.querySelectorAll('[data-testid="drawer-criterion"]').length).toBe(0);
  });
});

/* -------------------------------------------------------------------------
 * JOB-05: keyboard navigation and shift-range selection.
 * ---------------------------------------------------------------------- */

describe("jobs table keyboard selection", () => {
  it("supports roving arrows, Space toggle, Enter open and Shift range", async () => {
    const user = userEvent.setup();
    const view = renderTable();
    const table = screen.getByTestId("jobs-table");
    const rows = Array.from(table.querySelectorAll<HTMLElement>("[data-job-id]"));

    rows[0].focus();
    await user.keyboard("{ArrowDown}");
    expect(rows[1]).toHaveFocus();

    await user.keyboard(" ");
    expect(view.spies.onSelectionChange).toHaveBeenLastCalledWith(["j-staff-platform"]);

    await user.keyboard("{Enter}");
    expect(view.spies.onOpenJobChange).toHaveBeenCalledWith("j-staff-platform");

    // Shift+ArrowDown anchors on the focused row and extends the range.
    view.spies.onSelectionChange.mockClear();
    rerenderTable(view, { selection: ["j-staff-platform"] });
    const freshRows = Array.from(
      screen.getByTestId("jobs-table").querySelectorAll<HTMLElement>("[data-job-id]"),
    );
    freshRows[1].focus();
    await user.keyboard("{Shift>}{ArrowDown}{/Shift}");
    expect(view.spies.onSelectionChange).toHaveBeenLastCalledWith([
      "j-staff-platform",
      "j-product-designer",
    ]);

    // Home / End jump to the edges without losing roving focus.
    await user.keyboard("{End}");
    expect(freshRows[4]).toHaveFocus();
    await user.keyboard("{Home}");
    expect(freshRows[0]).toHaveFocus();

    // Exactly one row participates in the tab order at a time.
    expect(freshRows.filter((row) => row.tabIndex === 0).length).toBe(1);
  });

  it("select-all covers visible rows, then promotes to the server token boundary", async () => {
    const user = userEvent.setup();
    const view = renderTable();
    const visibleIds = jobIdsIn(screen.getByTestId("jobs-table"));

    const headerCheckbox = screen.getByRole("checkbox", { name: /select all|select every|all rows/i });
    await user.click(headerCheckbox);
    expect(view.spies.onSelectionChange).toHaveBeenLastCalledWith(visibleIds);

    // The table never mints a token: it asks the server boundary for one.
    rerenderTable(view, { selection: visibleIds });
    const matching = screen.getByTestId("select-all-matching");
    expect(matching).toHaveTextContent(String(PAGE_TOTAL));
    await user.click(matching);
    expect(view.spies.onRequestAllMatching).toHaveBeenCalledTimes(1);
    expect(view.spies.onBulkAction).not.toHaveBeenCalled();

    // With the server token present, a bulk action carries only that token.
    rerenderTable(view, { selection: visibleIds, allMatchingToken: ALL_MATCHING_TOKEN });
    const bulkBar = screen.getByTestId("bulk-bar");
    await user.click(within(bulkBar).getByTestId("bulk-applied"));
    expect(view.spies.onBulkAction).toHaveBeenCalledWith("applied", {
      kind: "all_matching",
      token: ALL_MATCHING_TOKEN,
    });
    const target = view.spies.onBulkAction.mock.calls[0][1];
    expect(target).not.toHaveProperty("ids");
  });

  it("bulk action on a plain selection sends the selected ids only", async () => {
    const user = userEvent.setup();
    const view = renderTable({ selection: ["j-senior-react", "j-data-engineer"] });
    const bulkBar = screen.getByTestId("bulk-bar");
    await user.click(within(bulkBar).getByTestId("bulk-saved"));
    expect(view.spies.onBulkAction).toHaveBeenCalledWith("saved", {
      kind: "ids",
      ids: ["j-senior-react", "j-data-engineer"],
    });
    expect(view.spies.onBulkAction.mock.calls[0][1]).not.toHaveProperty("token");
  });

  it("hides the bulk bar when nothing is selected", () => {
    renderTable({ selection: [] });
    expect(screen.queryByTestId("bulk-bar")).not.toBeInTheDocument();
  });
});

/* -------------------------------------------------------------------------
 * JOB-04, JOB-05: canonical sort token and view preferences.
 * ---------------------------------------------------------------------- */

describe("jobs table sorting and view preferences", () => {
  it("cycles posted desc -> asc -> recent and mirrors aria-sort", async () => {
    const user = userEvent.setup();
    const view = renderTable({ sort: "adjusted", direction: "desc" });

    const table = screen.getByTestId("jobs-table");
    const postedHeader = table.querySelector('th[data-column="posted"]') as HTMLElement;
    expect(postedHeader).toHaveAttribute("aria-sort", "none");
    await user.click(within(postedHeader).getByRole("button", { name: "Posted" }));
    expect(view.spies.onSortChange).toHaveBeenLastCalledWith("posted", "desc");

    rerenderTable(view, { sort: "posted", direction: "desc" });
    const descending = screen.getByTestId("jobs-table").querySelector(
      'th[data-column="posted"]',
    ) as HTMLElement;
    expect(descending).toHaveAttribute("aria-sort", "descending");
    await user.click(within(descending).getByRole("button", { name: "Posted" }));
    expect(view.spies.onSortChange).toHaveBeenLastCalledWith("posted", "asc");

    rerenderTable(view, { sort: "posted", direction: "asc" });
    const ascending = screen.getByTestId("jobs-table").querySelector(
      'th[data-column="posted"]',
    ) as HTMLElement;
    expect(ascending).toHaveAttribute("aria-sort", "ascending");
    await user.click(within(ascending).getByRole("button", { name: "Posted" }));
    expect(view.spies.onSortChange).toHaveBeenLastCalledWith("recent", null);

    // Score cycles through the canonical adjusted sort the same way.
    const scoreHeader = ascending.ownerDocument.querySelector(
      'th[data-column="score"]',
    ) as HTMLElement;
    await user.click(within(scoreHeader).getByRole("button", { name: "Fit" }));
    expect(view.spies.onSortChange).toHaveBeenLastCalledWith("adjusted", "desc");

    for (const [value] of view.spies.onSortChange.mock.calls) {
      expect(["recent", "posted", "adjusted", "raw"]).toContain(value as string);
    }
    for (const button of Array.from(table.querySelectorAll<HTMLButtonElement>("th button"))) {
      expect(button).toHaveAccessibleName(/.+/);
    }
  });

  it("toggles density and column visibility, and persists them across remount", async () => {
    const user = userEvent.setup();
    const view = renderTable();

    await user.click(screen.getByTestId("density-compact"));
    expect(view.spies.onPreferencesChange).toHaveBeenCalledWith({
      columns: ALL_COLUMNS,
      density: "compact",
    });
    expect(loadJobsPreferences(localStorage).density).toBe("compact");
    expect(JSON.parse(localStorage.getItem(JOBS_PREFERENCES_STORAGE_KEY) ?? "{}")).toMatchObject({
      density: "compact",
    });

    rerenderTable(view, { preferences: { columns: ALL_COLUMNS, density: "compact" } });
    expect(screen.getByTestId("jobs-table")).toHaveAttribute("data-density", "compact");
    expect(screen.getByTestId("density-compact")).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("density-comfortable")).toHaveAttribute("aria-pressed", "false");

    await openColumnsMenu(user);
    const locationToggle = screen.getByTestId("column-toggle-location");
    expect(locationToggle).toBeChecked();
    await user.click(locationToggle);
    expect(view.spies.onPreferencesChange).toHaveBeenLastCalledWith({
      columns: ALL_COLUMNS.filter((column) => column !== "location"),
      density: "compact",
    });
    expect(loadJobsPreferences(localStorage).columns).toEqual(
      ALL_COLUMNS.filter((column) => column !== "location"),
    );

    // Simulated reload: the persisted preferences rebuild the same view.
    view.unmount();
    renderTable({ preferences: loadJobsPreferences(localStorage) });
    expect(screen.getByTestId("jobs-table")).toHaveAttribute("data-density", "compact");
    expect(screen.getByTestId("jobs-table").querySelector('th[data-column="location"]')).toBeNull();
    expect(screen.getByTestId("jobs-table").querySelector('th[data-column="score"]')).not.toBeNull();
  });

  it("opens the column menu by keyboard, keeps it open for toggles and restores focus on Escape", async () => {
    const user = userEvent.setup();
    const view = renderTable();
    const trigger = screen.getByTestId("columns-toggle");
    trigger.focus();
    await user.keyboard("{Enter}");
    const menu = await screen.findByRole("menu", { name: "Columns" });
    const first = within(menu).getByRole("menuitemcheckbox", { name: "Role" });
    expect(first).toHaveFocus();
    await user.keyboard(" ");
    expect(view.spies.onPreferencesChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ columns: ALL_COLUMNS.filter((column) => column !== "role") }),
    );
    expect(menu).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(trigger).toHaveFocus());
  });

  it("keeps the last visible column enabled in the view", async () => {
    const user = userEvent.setup();
    const view = renderTable({ preferences: { columns: ["role"], density: "comfortable" } });
    await openColumnsMenu(user);
    const last = screen.getByTestId("column-toggle-role");
    expect(last).toHaveAttribute("aria-disabled", "true");
    await user.click(last);
    expect(view.spies.onPreferencesChange).not.toHaveBeenCalled();
  });

  it("resizes toward the logical end in Hebrew for pointer and keyboard", async () => {
    const user = userEvent.setup();
    const view = renderTable({ locale: "he", preferences: { columns: ALL_COLUMNS, density: "comfortable", widths: { role: 300 } } });
    const handle = screen.getByTestId("jobs-table").querySelector<HTMLElement>('[data-resize-column="role"]')!;
    handle.focus();
    await user.keyboard("{ArrowLeft}");
    expect(view.spies.onPreferencesChange).toHaveBeenLastCalledWith(expect.objectContaining({ widths: expect.objectContaining({ role: 316 }) }));
    fireEvent.pointerDown(handle, { clientX: 140 });
    fireEvent.pointerMove(window, { clientX: 100 });
    fireEvent.pointerUp(window);
    expect(view.spies.onPreferencesChange).toHaveBeenLastCalledWith(expect.objectContaining({ widths: expect.objectContaining({ role: 340 }) }));
  });

  it("loads safe defaults from missing or corrupt storage", () => {
    expect(loadJobsPreferences(localStorage)).toEqual({
      columns: ALL_COLUMNS,
      density: "comfortable",
    });

    localStorage.setItem(JOBS_PREFERENCES_STORAGE_KEY, "{not json");
    expect(loadJobsPreferences(localStorage)).toEqual({
      columns: ALL_COLUMNS,
      density: "comfortable",
    });

    localStorage.setItem(
      JOBS_PREFERENCES_STORAGE_KEY,
      JSON.stringify({ columns: ["role", "bogus"], density: "dense" }),
    );
    expect(loadJobsPreferences(localStorage)).toEqual({
      columns: ["role"],
      density: "comfortable",
    });

    saveJobsPreferences(localStorage, { columns: ["role", "score"], density: "compact" });
    expect(loadJobsPreferences(localStorage)).toEqual({
      columns: ["role", "score"],
      density: "compact",
    });

    // An empty column list can never hide the whole table.
    localStorage.setItem(
      JOBS_PREFERENCES_STORAGE_KEY,
      JSON.stringify({ columns: [], density: "compact" }),
    );
    expect(loadJobsPreferences(localStorage).columns).toEqual(ALL_COLUMNS);

    // Widths round-trip, are clamped, and unknown keys are dropped.
    saveJobsPreferences(localStorage, {
      columns: ["role", "score"],
      density: "compact",
      widths: { role: 300, score: 10 },
    });
    expect(loadJobsPreferences(localStorage).widths).toEqual({ role: 300, score: 80 });
  });

  it("survives storage denial without throwing or losing the controlled view", async () => {
    const denied = {
      getItem() {
        throw new DOMException("denied", "SecurityError");
      },
      setItem() {
        throw new DOMException("denied", "SecurityError");
      },
    };
    expect(loadJobsPreferences(denied)).toEqual({
      columns: ALL_COLUMNS,
      density: "comfortable",
    });
    expect(() =>
      saveJobsPreferences(denied, { columns: ["role"], density: "compact" }),
    ).not.toThrow();

    const user = userEvent.setup();
    const view = renderTable();
    const setItem = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("quota", "QuotaExceededError");
    });
    await user.click(screen.getByTestId("density-compact"));
    setItem.mockRestore();
    expect(view.spies.onPreferencesChange).toHaveBeenCalledWith({
      columns: ALL_COLUMNS,
      density: "compact",
    });
  });
});

/* -------------------------------------------------------------------------
 * JOB-01, JOB-12, JOB-16: mobile sheet and 44 px touch targets.
 * ---------------------------------------------------------------------- */

describe("jobs mobile affordances", () => {
  it("uses a bottom sheet and 44 px controls on narrow viewports", async () => {
    installBreakpointMedia(false);
    renderTable({
      openJobId: "j-senior-react",
      drawerJob: seniorReact,
      drawerDetails: seniorReactDetails,
      nextJobId: "j-staff-platform",
    });

    const drawer = await screen.findByRole("dialog");
    expect(drawer).toHaveAttribute("data-presentation", "sheet");

    const table = screen.getByTestId("jobs-table");
    const controls = [
      ...Array.from(table.querySelectorAll<HTMLElement>('[data-job-id] button:not([role="checkbox"]), [data-job-id] a')),
      within(drawer).getByTestId("drawer-previous"),
      within(drawer).getByTestId("drawer-next"),
      within(drawer).getByTestId("drawer-close"),
    ];
    expect(controls.length).toBeGreaterThan(0);
    for (const control of controls) {
      expect(control).toHaveAttribute("data-touch-target", "44");
      expect(control.className).toMatch(/(min-h-11|size-11)/);
      expect(control.className).toMatch(/(min-w-11|size-11)/);
    }
  });

  it("uses a side panel on desktop widths", async () => {
    installBreakpointMedia(true);
    renderTable({
      openJobId: "j-senior-react",
      drawerJob: seniorReact,
      drawerDetails: seniorReactDetails,
      nextJobId: "j-staff-platform",
    });
    const drawer = await screen.findByRole("dialog");
    expect(drawer).toHaveAttribute("data-presentation", "side");
  });

  it("standalone JobDrawer renders without the table and keeps controls named", async () => {
    const drawerSpies = spies();
    const props: JobDrawerProps = {
      locale: "en",
      job: seniorReact,
      details: seniorReactDetails,
      previousJobId: null,
      nextJobId: null,
      onOpenJobChange: drawerSpies.onOpenJobChange,
      onRowAction: drawerSpies.onRowAction,
    };
    render(<JobDrawer {...props} />);

    const drawer = await screen.findByRole("dialog");
    expect(drawer).toHaveAccessibleName(/Senior Frontend Engineer/);
    expect(within(drawer).getByTestId("drawer-previous")).toBeDisabled();
    expect(within(drawer).getByTestId("drawer-next")).toBeDisabled();
    for (const control of Array.from(drawer.querySelectorAll<HTMLElement>("button,a"))) {
      expect(control).toHaveAccessibleName(/.+/);
    }
  });

  it("keeps action and navigation shortcuts off interactive controls", async () => {
    const user = userEvent.setup();
    const onOpenJobChange = vi.fn();
    const onRowAction = vi.fn();
    render(
      <JobDrawer
        locale="en"
        job={seniorReact}
        details={seniorReactDetails}
        previousJobId={null}
        nextJobId="j-staff-platform"
        onOpenJobChange={onOpenJobChange}
        onRowAction={onRowAction}
      />,
    );

    const drawer = await screen.findByRole("dialog");
    const close = within(drawer).getByTestId("drawer-close");
    await user.click(within(drawer).getByRole("tab", { name: "Posting" }));
    const openOriginal = drawer.querySelector<HTMLElement>("[data-open-original]");
    expect(openOriginal).toBeTruthy();

    close.focus();
    await user.keyboard("j");
    expect(onOpenJobChange).not.toHaveBeenCalled();
    expect(onRowAction).not.toHaveBeenCalled();

    close.focus();
    await user.keyboard("a");
    expect(onRowAction).not.toHaveBeenCalled();

    close.focus();
    await user.keyboard("{Escape}");
    expect(onOpenJobChange).toHaveBeenCalledWith(null);
  });

  it("renders all criteria with their evidence and flags missing evidence", async () => {
    render(
      <JobDrawer
        locale="en"
        job={seniorReact}
        details={seniorReactDetails}
        previousJobId={null}
        nextJobId={null}
        onOpenJobChange={vi.fn()}
        onRowAction={vi.fn()}
      />,
    );

    const drawer = await screen.findByRole("dialog");
    await userEvent.click(within(drawer).getByRole("tab", { name: "Match" }));
    const criteria = within(drawer).getAllByTestId("drawer-criterion");
    expect(criteria).toHaveLength(seniorReactDetails.criteria.length);
    await userEvent.click(within(drawer).getByRole("tab", { name: "Evidence" }));
    expect(within(drawer).getAllByTestId("drawer-evidence")).toHaveLength(
      seniorReactDetails.evidence.length,
    );
    await userEvent.click(within(drawer).getByRole("tab", { name: "Summary" }));
    expect(within(drawer).getByTestId("drawer-evaluation").textContent).toMatch(/87/);
    await userEvent.click(within(drawer).getByRole("tab", { name: "Match" }));
    const missing = within(within(drawer).getByTestId("score-breakdown")).getByText("Remote in EU timezones").closest("[data-missing]");
    expect(missing).toHaveAttribute("data-missing", "true");
  });
});

/* -------------------------------------------------------------------------
 * JOB-01: 10,000-row bounded rendering keeps the DOM window small.
 * ---------------------------------------------------------------------- */

describe("jobs bounded rendering", () => {
  it("test_bounded_window_covers_offscreen_rows_for_ten_thousand", () => {
    const count = 10_000;
    const rowHeight = 44;
    const viewportHeight = 720;

    const top = computeVirtualWindow({ count, rowHeight, viewportHeight, scrollTop: 0 });
    expect(top.totalHeight).toBe(count * rowHeight);
    expect(top.start).toBe(0);
    expect(top.end).toBeLessThan(60);
    expect(top.end).toBeGreaterThan(0);

    const middle = computeVirtualWindow({
      count,
      rowHeight,
      viewportHeight,
      scrollTop: 5_000 * rowHeight,
    });
    expect(middle.start).toBeLessThanOrEqual(5_000);
    expect(middle.offset).toBe(middle.start * rowHeight);
    expect(middle.end).toBeGreaterThan(5_000);

    const bottom = computeVirtualWindow({
      count,
      rowHeight,
      viewportHeight,
      scrollTop: count * rowHeight,
    });
    expect(bottom.end).toBe(count);

    const empty = computeVirtualWindow({ count: 0, rowHeight, viewportHeight, scrollTop: 0 });
    expect(empty).toEqual({ start: 0, end: 0, offset: 0, totalHeight: 0 });
  });
});

/* -------------------------------------------------------------------------
 * Spec-review regressions.
 * ---------------------------------------------------------------------- */

describe("jobs spec regressions", () => {
  it("never hijacks Enter or Space pressed on nested controls", async () => {
    const user = userEvent.setup();
    const view = renderTable();
    const row = screen.getByTestId("jobs-table").querySelector<HTMLElement>(
      '[data-job-id="j-senior-react"]',
    ) as HTMLElement;

    const menu = await openRowActions(user, row);
    expect(menu.querySelector<HTMLElement>('[data-job-action="saved"]')).toBeTruthy();
    const menuItem = document.querySelector<HTMLElement>(
      '[data-job-action="saved"]',
    ) as HTMLElement;
    await user.click(menuItem);
    expect(view.spies.onRowAction).toHaveBeenCalledWith(
      "saved",
      expect.objectContaining({ id: "j-senior-react" }),
    );
    expect(view.spies.onOpenJobChange).not.toHaveBeenCalled();

    const checkbox = row.querySelector<HTMLElement>('[role="checkbox"]') as HTMLElement;
    checkbox.focus();
    await user.keyboard(" ");
    expect(view.spies.onSelectionChange).toHaveBeenCalledWith(["j-senior-react"]);
    expect(view.spies.onOpenJobChange).not.toHaveBeenCalled();
  });

  it("repeated Shift+Arrow expands and contracts the anchored range with focus", async () => {
    const user = userEvent.setup();
    const view = renderTable({ selection: ["j-staff-platform"] });
    const rows = Array.from(
      screen.getByTestId("jobs-table").querySelectorAll<HTMLElement>("[data-job-id]"),
    );

    rows[1].focus();
    await user.keyboard("{Shift>}{ArrowDown}{/Shift}");
    expect(view.spies.onSelectionChange).toHaveBeenLastCalledWith([
      "j-staff-platform",
      "j-product-designer",
    ]);
    expect(rows[2]).toHaveFocus();

    await user.keyboard("{Shift>}{ArrowDown}{/Shift}");
    expect(view.spies.onSelectionChange).toHaveBeenLastCalledWith([
      "j-staff-platform",
      "j-product-designer",
      "j-data-engineer",
    ]);
    expect(rows[3]).toHaveFocus();

    await user.keyboard("{Shift>}{ArrowUp}{/Shift}");
    expect(view.spies.onSelectionChange).toHaveBeenLastCalledWith([
      "j-staff-platform",
      "j-product-designer",
    ]);
    expect(rows[2]).toHaveFocus();
  });

  it("supports keyboard focus and opening in cards and compact too", async () => {
    const user = userEvent.setup();
    const view = renderTable({ presentation: "cards" });
    const cards = screen.getByTestId("jobs-cards");
    const items = Array.from(cards.querySelectorAll<HTMLElement>("[data-job-id]"));

    items[0].focus();
    await user.keyboard("{ArrowDown}");
    expect(items[1]).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(view.spies.onOpenJobChange).toHaveBeenCalledWith("j-staff-platform");

    rerenderTable(view, { presentation: "compact" });
    const compact = screen.getByTestId("jobs-compact");
    const rows = Array.from(compact.querySelectorAll<HTMLElement>("[data-job-id]"));
    rows[0].focus();
    await user.keyboard("{ArrowDown}");
    expect(rows[1]).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(view.spies.onOpenJobChange).toHaveBeenLastCalledWith("j-staff-platform");
  });

  it("preserves every current search param and changes only job", async () => {
    const user = userEvent.setup();
    setSearchParams("q=react&sort=posted");
    const view = renderTable();

    await user.click(
      screen
        .getByTestId("jobs-table")
        .querySelector('[data-job-id="j-staff-platform"]') as HTMLElement,
    );
    expect(navigation.replace).toHaveBeenCalledWith(
      "/jobs?q=react&sort=posted&job=j-staff-platform",
      { scroll: false },
    );

    rerenderTable(view, {
      openJobId: "j-staff-platform",
      drawerJob: staffPlatform,
      drawerDetails: staffPlatformDetails,
    });
    const drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByTestId("drawer-close"));
    expect(navigation.replace).toHaveBeenLastCalledWith("/jobs?q=react&sort=posted", {
      scroll: false,
    });
  });

  it("clamps the tab stop when the page shrinks", async () => {
    const user = userEvent.setup();
    const view = renderTable();
    const rows = Array.from(
      screen.getByTestId("jobs-table").querySelectorAll<HTMLElement>("[data-job-id]"),
    );
    rows[0].focus();
    await user.keyboard("{ArrowDown}");
    await user.keyboard("{ArrowDown}");

    rerenderTable(view, { jobs: pageJobs.slice(0, 2), total: 2 });
    const shrunk = Array.from(
      screen.getByTestId("jobs-table").querySelectorAll<HTMLElement>("[data-job-id]"),
    );
    const tabStops = shrunk.filter((row) => row.tabIndex === 0);
    expect(tabStops).toHaveLength(1);
    expect(Number(tabStops[0].getAttribute("data-row-index"))).toBeLessThanOrEqual(1);
  });

  it("computes card windows in whole grid rows", () => {
    const window = computeGridWindow({
      count: 10_000,
      rowHeight: 120,
      itemsPerRow: 3,
      viewportHeight: 600,
      scrollTop: 120 * 100,
    });
    expect(window.start % 3).toBe(0);
    expect(window.start).toBeLessThanOrEqual(300);
    expect(window.end).toBeGreaterThan(300);
    expect(window.topSpacer).toBe((window.start / 3) * 120);
    expect(window.bottomSpacer).toBeGreaterThan(0);
    expect(window.totalHeight).toBe(Math.ceil(10_000 / 3) * 120);

    const bottom = computeGridWindow({
      count: 10_000,
      rowHeight: 120,
      itemsPerRow: 3,
      viewportHeight: 600,
      scrollTop: 1_000_000,
    });
    expect(bottom.end).toBe(10_000);
    expect(bottom.bottomSpacer).toBe(0);

    const empty = computeGridWindow({
      count: 0,
      rowHeight: 120,
      itemsPerRow: 3,
      viewportHeight: 600,
      scrollTop: 0,
    });
    expect(empty).toEqual({ start: 0, end: 0, topSpacer: 0, bottomSpacer: 0, totalHeight: 0 });
  });

  it("exits all-matching and reverts the bulk target to ids", async () => {
    const user = userEvent.setup();
    const view = renderTable({
      selection: ["j-senior-react"],
      allMatchingToken: ALL_MATCHING_TOKEN,
    });
    await user.click(screen.getByTestId("clear-all-matching"));
    expect(view.spies.onClearAllMatching).toHaveBeenCalledTimes(1);

    rerenderTable(view, { selection: ["j-senior-react"], allMatchingToken: null });
    const bulkBar = screen.getByTestId("bulk-bar");
    await user.click(within(bulkBar).getByTestId("bulk-saved"));
    expect(view.spies.onBulkAction).toHaveBeenCalledWith("saved", {
      kind: "ids",
      ids: ["j-senior-react"],
    });
  });

  it("resizes columns from the keyboard and persists widths", async () => {
    const user = userEvent.setup();
    const view = renderTable();
    const handle = screen
      .getByTestId("jobs-table")
      .querySelector<HTMLElement>('[data-resize-column="role"]') as HTMLElement;
    expect(handle).toHaveAccessibleName(/Role/);
    handle.focus();
    await user.keyboard("{ArrowRight}");

    const nextWidth = DEFAULT_COLUMN_WIDTHS.role + 16;
    expect(view.spies.onPreferencesChange).toHaveBeenLastCalledWith({
      columns: ALL_COLUMNS,
      density: "comfortable",
      widths: { ...DEFAULT_COLUMN_WIDTHS, role: nextWidth },
    });
    expect(loadJobsPreferences(localStorage).widths?.role).toBe(nextWidth);

    view.unmount();
    renderTable({ preferences: loadJobsPreferences(localStorage) });
    const header = screen.getByTestId("jobs-table").querySelector('th[data-column="role"]');
    expect(header).toHaveStyle({ width: `${nextWidth}px` });
  });

  it("resizes columns with pointer drags without touching the backend", async () => {
    const view = renderTable({
      preferences: { columns: ALL_COLUMNS, density: "comfortable", widths: { role: 300 } },
    });
    const handle = screen
      .getByTestId("jobs-table")
      .querySelector<HTMLElement>('[data-resize-column="role"]') as HTMLElement;
    fireEvent.pointerDown(handle, { clientX: 100 });
    fireEvent.pointerMove(window, { clientX: 140 });
    fireEvent.pointerUp(window);
    expect(view.spies.onPreferencesChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ widths: expect.objectContaining({ role: 340 }) }),
    );
  });

  it("names rows with th scope=row and gives checkboxes 44px targets", () => {
    renderTable();
    const table = screen.getByTestId("jobs-table");
    for (const row of Array.from(table.querySelectorAll<HTMLElement>("tbody tr[data-job-id]"))) {
      const header = row.querySelector('th[scope="row"]');
      expect(header).toBeTruthy();
      expect(header?.textContent).toContain(
        titlesById.get(row.getAttribute("data-job-id") as string),
      );
    }
    const checkboxes = [
      table.querySelector<HTMLElement>('thead [role="checkbox"]') as HTMLElement,
      ...Array.from(table.querySelectorAll<HTMLElement>('tbody [role="checkbox"]')),
    ];
    for (const checkbox of checkboxes) {
      // Normal 16px box; the 44px touch target lives on the wrapping control.
      expect(checkbox.className).toMatch(/size-4\b/);
      expect(checkbox.className).not.toMatch(/min-h-11|min-w-11|size-11/);
      const hitArea = checkbox.closest<HTMLElement>("[data-touch-target='44']");
      expect(hitArea).toBeTruthy();
      expect(hitArea?.className).toMatch(/(min-h-11|size-11)/);
      expect(hitArea?.className).toMatch(/(min-w-11|size-11)/);
    }
  });

  it("covers criterion met state, duplicate_of and interactive similar links", async () => {
    const user = userEvent.setup();
    const view = renderTable({
      openJobId: "j-senior-react",
      drawerJob: seniorReact,
      drawerDetails: seniorReactDetails,
    });
    const drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("tab", { name: "Match" }));
    const missing = within(within(drawer).getByTestId("score-breakdown"))
      .getByText("Remote in EU timezones")
      .closest('[data-testid="drawer-criterion"]');
    expect(missing).toHaveAttribute("data-missing", "true");
    expect(missing).toHaveAttribute("data-met", "unknown");
    const met = within(drawer).getByText("Seniority").closest('[data-testid="drawer-criterion"]');
    expect(met).toHaveAttribute("data-met", "true");
    await user.click(within(drawer).getByRole("button", { name: /^Show all / }));
    expect(within(drawer).getByText("No evidence recorded")).toBeInTheDocument();

    await user.click(within(drawer).getByRole("tab", { name: "Posting" }));
    await user.click(drawer.querySelector('[data-similar-job="j-staff-platform"]') as HTMLElement);
    expect(view.spies.onOpenJobChange).toHaveBeenCalledWith("j-staff-platform");

    rerenderTable(view, {
      openJobId: "j-staff-platform",
      drawerJob: staffPlatform,
      drawerDetails: staffPlatformDetails,
    });
    const duplicateDrawer = await screen.findByRole("dialog");
    await user.click(within(duplicateDrawer).getByRole("tab", { name: "Posting" }));
    expect(within(duplicateDrawer).getByTestId("drawer-duplicate")).toHaveTextContent(
      "j-senior-react",
    );
  });

  it("routes every visible string through the project jobs.* keys", () => {
    const keys = Object.values(JOB_MESSAGE_KEYS);
    expect(keys.length).toBeGreaterThan(0);
    for (const key of keys) {
      expect(key).toMatch(/^jobs\./);
    }
    renderTable();
    expect(i18nState.calls.length).toBeGreaterThan(0);
    for (const call of i18nState.calls) {
      expect(call).toMatch(/^jobs\./);
    }
  });
});

describe("jobs final spec regressions", () => {
  it("never calls a scored posting unscored when detail is unavailable", async () => {
    renderTable({
      openJobId: "j-senior-react",
      drawerJob: seniorReact,
      drawerDetails: null,
    });
    const drawer = await screen.findByRole("dialog");
    expect(within(drawer).getByTestId("drawer-evaluation")).toHaveTextContent("87");
    expect(within(drawer).getByTestId("drawer-details-unavailable")).toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-unscored")).not.toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-criterion")).not.toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-evidence")).not.toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-similar")).not.toBeInTheDocument();
  });

  it("advances the virtual window from the real scroll root and focuses across windows", async () => {
    const many = Array.from({ length: 120 }, (_, index) =>
      posting({ id: `j-many-${index}`, title: `Role ${index}` }),
    );
    renderTable({ jobs: many, total: 120 });
    const viewport = screen.getByTestId("jobs-viewport");
    const rendered = () =>
      Array.from(
        screen.getByTestId("jobs-table").querySelectorAll<HTMLElement>("[data-row-index]"),
      );
    expect(rendered().length).toBeLessThan(120);
    expect(rendered()[0].getAttribute("data-row-index")).toBe("0");

    viewport.scrollTop = 44 * 80;
    fireEvent.scroll(viewport);
    await waitFor(() =>
      expect(Number(rendered()[0].getAttribute("data-row-index"))).toBeGreaterThan(40),
    );

    rendered()[0].focus();
    await userEvent.setup().keyboard("{End}");
    await waitFor(() =>
      expect(document.activeElement?.getAttribute("data-row-index")).toBe("119"),
    );
  });

  it("keeps a row header when the role column is hidden", () => {
    renderTable({
      preferences: { columns: ["company", "score"], density: "comfortable" },
    });
    for (const row of Array.from(
      screen.getByTestId("jobs-table").querySelectorAll<HTMLElement>("tbody tr[data-job-id]"),
    )) {
      const header = row.querySelector('th[scope="row"]');
      expect(header).toBeTruthy();
      expect(header?.textContent).toContain(
        titlesById.get(row.getAttribute("data-job-id") as string),
      );
    }
  });

  it("renders status through catalogs instead of raw action slugs", () => {
    renderTable({ locale: "ru", presentation: "compact" });
    const row = screen
      .getByTestId("jobs-compact")
      .querySelector('[data-job-id="j-data-engineer"]') as HTMLElement;
    expect(row.textContent).toContain("Отклик");
    expect(row.textContent).not.toMatch(/\bapplied\b/);
  });

  it("routes similar links through the filter-independent boundary", async () => {
    const user = userEvent.setup();
    const onOpenSimilarJob = vi.fn();
    const onOpenJobChange = vi.fn();
    render(
      <JobDrawer
        locale="en"
        job={seniorReact}
        details={seniorReactDetails}
        previousJobId={null}
        nextJobId={null}
        onOpenJobChange={onOpenJobChange}
        onRowAction={vi.fn()}
        onOpenSimilarJob={onOpenSimilarJob}
      />,
    );
    const drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("tab", { name: "Posting" }));
    await user.click(drawer.querySelector('[data-similar-job="j-staff-platform"]') as HTMLElement);
    expect(onOpenSimilarJob).toHaveBeenCalledWith("j-staff-platform");
    expect(onOpenJobChange).not.toHaveBeenCalled();
  });
});

describe("jobs selection toggle regressions", () => {
  it("toggles select-all off, clears bulk, and exposes indeterminate on partial", async () => {
    const user = userEvent.setup();
    const view = renderTable();
    const visibleIds = jobIdsIn(screen.getByTestId("jobs-table"));
    const header = () =>
      screen.getByTestId("jobs-table").querySelector(
        'thead [role="checkbox"]',
      ) as HTMLInputElement;

    await user.click(header());
    expect(view.spies.onSelectionChange).toHaveBeenLastCalledWith(visibleIds);

    rerenderTable(view, { selection: visibleIds });
    expect(header()).toHaveAttribute("aria-checked", "true");
    await user.click(header());
    expect(view.spies.onSelectionChange).toHaveBeenLastCalledWith([]);

    rerenderTable(view, { selection: [visibleIds[0]] });
    expect(header()).toHaveAttribute("aria-checked", "mixed");
    expect(header()).toHaveAttribute("data-state", "indeterminate");
    expect(screen.getByTestId("bulk-bar")).toBeInTheDocument();

    rerenderTable(view, { selection: [] });
    expect(header()).toHaveAttribute("aria-checked", "false");
    expect(screen.queryByTestId("bulk-bar")).not.toBeInTheDocument();
  });
});

describe("jobs table polished data-grid", () => {
  it("renders a fixed-layout grid with a scrollable, sticky and outlined header", () => {
    renderTable();
    const root = screen.getByTestId("jobs-table");
    expect(root).toHaveAttribute("data-grid", "true");
    expect(screen.getByRole("table")).toHaveClass("table-fixed");
    const scroller = screen.getByTestId("jobs-grid-scroll");
    expect(scroller.className).toMatch(/overflow-x-auto|overflow-auto/);
    expect(scroller.querySelector("table")).toBeTruthy();
    const header = scroller.querySelector("thead");
    expect(header?.className).toMatch(/sticky/);
    expect(header?.className).toMatch(/border-b/);
    expect(header?.className).toMatch(/bg-background|bg-muted/);
    for (const cell of Array.from(header?.querySelectorAll("th") ?? [])) {
      expect(cell.className).toMatch(/align-middle/);
    }
    const firstRow = root.querySelector("tbody tr[data-job-id]") as HTMLElement;
    expect(firstRow.className).toMatch(/align-middle/);
    expect(firstRow.className).toMatch(/hover:/);
    expect(firstRow.className).toMatch(/focus-visible:/);
  });

  it("keeps offscreen columns reachable through a labelled scroll region", async () => {
    vi.stubGlobal("ResizeObserver", class {
      constructor(private readonly callback: () => void) {}
      observe(element: HTMLElement) {
        Object.defineProperty(element, "scrollWidth", { configurable: true, value: 1000 });
        Object.defineProperty(element, "clientWidth", { configurable: true, value: 300 });
        this.callback();
      }
      unobserve() {}
      disconnect() {}
    });
    renderTable();

    const scroller = screen.getByTestId("jobs-grid-scroll");
    expect(scroller).toHaveAttribute("role", "region");
    expect(scroller).toHaveAttribute("tabindex", "0");
    expect(await screen.findByTestId("jobs-scroll-hint")).toHaveTextContent("Scroll horizontally for more columns");
  });

  it("truncates text cells to one line and keeps the full value reachable", () => {
    renderTable({
      jobs: [
        posting({
          id: "j-long",
          title: "Senior Frontend Engineer with a very long title that wraps",
          company: "A very long company name that also wraps",
          location: "A very long location name",
        }),
      ],
      total: 1,
    });
    const row = screen
      .getByTestId("jobs-table")
      .querySelector("tbody tr[data-job-id='j-long']") as HTMLElement;
    for (const column of ["role", "company", "location"] as const) {
      const cell = row.querySelector(`[data-cell='${column}']`);
      expect(cell).toBeTruthy();
      expect(cell?.className).toContain("truncate");
      const tooltip =
        cell?.getAttribute("title") ??
        cell?.querySelector<HTMLElement>("[title]")?.getAttribute("title");
      expect(tooltip).toContain(cell?.textContent?.trim() ?? "");
    }
  });

  it("marks selected rows, aligns posted and score numerically, and shows sort only on sortable headers", () => {
    renderTable({ selection: ["j-senior-react"] });
    const root = screen.getByTestId("jobs-table");
    const row = root.querySelector(
      "tbody tr[data-job-id='j-senior-react']",
    ) as HTMLElement;
    expect(row).toHaveAttribute("aria-selected", "true");
    expect(row.className).toMatch(/data-\[aria-selected|aria-selected/);
    const posted = row.querySelector("[data-cell='posted']") as HTMLElement;
    expect(posted.className).toMatch(/tabular-nums/);
    const score = row.querySelector("[data-cell='score']") as HTMLElement;
    expect(score.className).toMatch(/tabular-nums/);
    const postedHeader = root.querySelector('th[data-column="posted"]') as HTMLElement;
    expect(postedHeader.querySelector("[data-sort-indicator]")).toBeTruthy();
    const roleHeader = root.querySelector('th[data-column="role"]') as HTMLElement;
    expect(roleHeader.querySelector("[data-sort-indicator]")).toBeNull();
    const handle = postedHeader.querySelector("[data-resize-column='posted']") as HTMLElement;
    expect(handle).toBeTruthy();
    expect(roleHeader.contains(handle)).toBe(false);
  });

  it("separates density padding and preserves semantic targets for actions", async () => {
    const user = userEvent.setup();
    const view = renderTable();
    const comfortable = screen.getByTestId("jobs-table");
    const comfortableCell = comfortable.querySelector(
      "tbody [data-cell='role']",
    ) as HTMLElement;
    expect(comfortableCell.className).toMatch(/py-2/);
    await user.click(screen.getByTestId("density-compact"));
    rerenderTable(view, { preferences: { columns: ALL_COLUMNS, density: "compact" } });
    const compactCell = screen
      .getByTestId("jobs-table")
      .querySelector("tbody [data-cell='role']") as HTMLElement;
    expect(compactCell.className).toMatch(/py-0\.5/);
    const row = screen
      .getByTestId("jobs-table")
      .querySelector("tbody tr[data-job-id]") as HTMLElement;
    const menuButton = within(row).getByRole("button", { name: /^Actions: / });
    expect(menuButton).toHaveAttribute("data-touch-target", "44");
  });
});

describe("drawer scoring controls", () => {
  it("invokes the real score hook for the open posting and never scores another", async () => {
    const user = userEvent.setup();
    const onScore = vi.fn<(id: string) => void>();
    renderTable({
      openJobId: "j-senior-react",
      drawerJob: seniorReact,
      drawerDetails: seniorReactDetails,
      onScore,
    });
    const drawer = await screen.findByRole("dialog");
    expect(within(drawer).getByTestId("drawer-score")).toHaveAccessibleName("Rescore");
    await user.click(within(drawer).getByTestId("drawer-score"));
    expect(onScore).toHaveBeenCalledTimes(1);
    expect(onScore).toHaveBeenCalledWith("j-senior-react");
  });

  it("disables the score control while busy and surfaces the honest error", async () => {
    const view = renderTable({
      openJobId: "j-senior-react",
      drawerJob: seniorReact,
      drawerDetails: null,
      scoreBusy: true,
      onScore: vi.fn<(id: string) => void>(),
    });
    const drawer = await screen.findByRole("dialog");
    expect(within(drawer).getByTestId("drawer-score")).toBeDisabled();
    expect(within(drawer).getByTestId("drawer-score")).toHaveTextContent("Scoring…");

    rerenderTable(view, {
      openJobId: "j-senior-react",
      drawerJob: seniorReact,
      drawerDetails: null,
      scoreBusy: false,
      scoreError: "no model provider is configured",
      onScore: vi.fn<(id: string) => void>(),
    });
    const live = await screen.findByRole("dialog");
    expect(within(live).getByTestId("drawer-score-error")).toHaveTextContent(
      "no model provider is configured",
    );
    expect(within(live).getByTestId("drawer-score")).toBeEnabled();
    expect(within(live).getByTestId("drawer-details-unavailable")).toBeInTheDocument();
  });
});

describe("Jobs server row-model boundary", () => {
  it("keeps server order and refreshes the same row IDs when the loaded page changes", () => {
    const older = posting({ id: "server-a", title: "Older server-first result", posted_at: "2026-01-01T00:00:00Z" });
    const newer = posting({ id: "server-b", title: "Newer server-second result", posted_at: "2026-12-01T00:00:00Z" });
    const view = renderTable({ jobs: [older, newer], total: 800, sort: "posted", direction: "desc" });
    expect(jobIdsIn(screen.getByTestId("jobs-table"))).toEqual(["server-a", "server-b"]);
    expect(screen.getByRole("columnheader", { name: /Posted/ })).toHaveAttribute("aria-sort", "descending");

    rerenderTable(view, {
      jobs: [{ ...newer, title: "Refreshed server result" }, older],
      total: 800,
      sort: "posted",
      direction: "asc",
    });
    expect(jobIdsIn(screen.getByTestId("jobs-table"))).toEqual(["server-b", "server-a"]);
    expect(screen.getByText("Refreshed server result")).toBeInTheDocument();
    expect(screen.queryByText("Newer server-second result")).not.toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: /Posted/ })).toHaveAttribute("aria-sort", "ascending");
  });

  it("toggles a Radix row checkbox exactly once while retaining off-page selection", async () => {
    const user = userEvent.setup();
    const view = renderTable({ selection: ["off-page-id"], total: 800 });
    const row = screen.getByTestId("jobs-table").querySelector('[data-job-id="j-senior-react"]') as HTMLElement;
    await user.click(within(row).getByRole("checkbox"));
    expect(view.spies.onSelectionChange).toHaveBeenCalledTimes(1);
    expect(new Set(view.spies.onSelectionChange.mock.calls[0][0])).toEqual(new Set(["off-page-id", "j-senior-react"]));
    expect(view.spies.onSelectionChange.mock.calls[0][0]).toHaveLength(2);
    expect(view.spies.onOpenJobChange).not.toHaveBeenCalled();
  });
});
