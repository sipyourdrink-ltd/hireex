import type { Locale } from "@/i18n";
import { JobsWorkbench } from "@/components/jobs-page";

/**
 * The former open queue ("Review") is now the `review` filter view of the one
 * Jobs data-grid workbench. This wrapper only pins that view; all behaviour
 * (filtering, selection, undo, drawer, scoring) lives in the workbench.
 */
export function TriageQueue({
  locale,
  pageSize = 20,
}: {
  locale: Locale;
  pageSize?: number;
}) {
  return (
    <JobsWorkbench
      locale={locale}
      basePath="/triage"
      initialView="review"
      rootPath="/jobs"
      pageSize={pageSize}
    />
  );
}
