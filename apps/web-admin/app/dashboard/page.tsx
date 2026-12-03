import { DashboardOverview } from "./DashboardOverview";
import { getUiPage } from "../../lib/api";

export default async function DashboardPage() {
  const page = await getUiPage("dashboard");
  return <DashboardOverview page={page.payload} />;
}
