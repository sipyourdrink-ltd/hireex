/* /admin/dashboard — MT-967 "today" strip + MT-19 revenue tiles. */
import { DashboardTiles } from "./_components/dashboard-tiles";
import { TodayStrip } from "./_components/today-strip";

export default function AdminDashboardPage() {
  return (
    <div className="space-y-6">
      <TodayStrip />
      <DashboardTiles />
    </div>
  );
}
