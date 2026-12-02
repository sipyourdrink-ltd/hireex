import { Suspense } from "react";

import { JobsPageClient } from "@/app/[locale]/(main)/_components/jobs-page-client";
import { HiringFunnel } from "@/components/stats/hiring-funnel";

export default function RejectedPage() {
  return (
    <div className="grid gap-4">
      <HiringFunnel compact />
      <Suspense fallback={null}>
        <JobsPageClient lockAction="rejected" title="Rejected" />
      </Suspense>
    </div>
  );
}
