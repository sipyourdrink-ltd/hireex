import { Suspense } from "react";

import { JobsPageClient } from "@/app/[locale]/(main)/_components/jobs-page-client";
import { HiringFunnel } from "@/components/stats/hiring-funnel";

export default function ArchivedPage() {
  return (
    <div className="grid gap-4">
      <HiringFunnel compact filters={{ is_archived: true }} />
      <Suspense fallback={null}>
        <JobsPageClient lockAction="archived" title="Archived" />
      </Suspense>
    </div>
  );
}
