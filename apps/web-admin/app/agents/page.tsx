import { AgentDirectory } from "../../components/IntelligencePage";
import { getRegisteredAgents } from "../../lib/api";

export default async function AgentsPage() {
  return <AgentDirectory records={await getRegisteredAgents()}/>;
}
