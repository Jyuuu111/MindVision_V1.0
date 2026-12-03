import { DashboardRecords } from "../../components/IntelligencePage";
import "../../components/execution-workspace.css";
import type { UiPagePayload } from "../../lib/ui-page-data";

export function DashboardOverview({ page }: { page: UiPagePayload }) {
  return <div className="execution-dashboard"><DashboardRecords page={page}/></div>;
}
