import { Suspense } from "react";

import { JobsPageClient } from "@/app/[locale]/(main)/_components/jobs-page-client";
import { HiringFunnel } from "@/components/stats/hiring-funnel";

// JobsPageClient reads ``useSearchParams`` via useJobsFilters — Next 16
// requires every consumer to sit under a Suspense boundary or prerender
// fails with "missing-suspense-with-csr-bailout".
export default function AppliedPage() {
  return (
    <div className="grid gap-4">
      <HiringFunnel compact />
      <Suspense fallback={null}>
        <JobsPageClient lockAction="applied" title="Applied" />
      </Suspense>
    </div>
  );
}
