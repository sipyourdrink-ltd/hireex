/* /admin/plans — read-only mirror of core/billing/plans.py (MT-19). */
import { PlansTable } from "./_components/plans-table";

export default function AdminPlansPage() {
  return <PlansTable />;
}
