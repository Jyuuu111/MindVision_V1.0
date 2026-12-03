import { RecordIndex, RECORDS_PER_PAGE } from "../../components/IntelligencePage";
import { getRecordPage } from "../../lib/api";

export default async function ReportsPage({ searchParams }: { searchParams: Promise<{ page?: string }> }) {
  const requested = Number((await searchParams).page);
  const page = Number.isSafeInteger(requested) && requested > 0 ? requested : 1;
  const records = await getRecordPage("reports", RECORDS_PER_PAGE, (page - 1) * RECORDS_PER_PAGE);
  return <RecordIndex kind="reports" records={records} page={page}/>;
}
