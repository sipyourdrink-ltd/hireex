import type { JobPostingDTO } from "@/lib/jobs-api";

// One bounded read of the synthetic catalog. The API caps a page at 100.
export const DEMO_CATALOG = { source: "demo-seed", page_size: 100 } as const;

const startKey = "hireex.demo.start.v1";
const starts = new WeakMap<Document, number>();

// Store only a position in this tab. Route changes, retries and Strict Mode
// remounts keep the document's ordering. A reload or a click advances it.
export function demoStart(count: number, advance = false): number {
  if (count < 2) return 0;
  let last = starts.get(document);
  if (last !== undefined && !advance) return last % count;
  try {
    const stored = window.sessionStorage.getItem(startKey);
    if (last === undefined && stored !== null && /^\d{1,2}$/.test(stored)) last = Number(stored);
  } catch { /* Private browsing can disable storage. */ }

  // 23 is coprime with 100 and clears the previous 20-row window.
  const next = last === undefined ? Math.floor(Math.random() * count) : (last + (23 % count || 1)) % count;
  starts.set(document, next);
  try {
    window.sessionStorage.setItem(startKey, String(next));
  } catch { /* In-memory shuffles still work. */ }
  return next;
}

/** Spread each work type over the full list, including uneven proportions. */
export function mixedDemoJobs(items: JobPostingDTO[], start: number): JobPostingDTO[] {
  const groups = new Map<JobPostingDTO["work_type"], JobPostingDTO[]>();
  for (const job of items) {
    const group = groups.get(job.work_type) ?? [];
    group.push(job);
    groups.set(job.work_type, group);
  }
  const ordered = Array.from(groups.values())
    .flatMap((group) => group.map((job, index) => ({ job, rank: index / group.length })))
    .sort((a, b) => a.rank - b.rank || a.job.id.localeCompare(b.job.id))
    .map(({ job }) => job);
  return [...ordered.slice(start), ...ordered.slice(0, start)];
}
