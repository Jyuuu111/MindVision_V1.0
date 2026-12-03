export function reportIdFromRun(run: { result?: { tool_history?: any[] } | null }): string | null {
  for (const call of run.result?.tool_history || []) {
    if (call.tool !== "save_report" || call.is_error) continue;
    for (const value of [call.structured_content, ...(call.content || [])]) {
      let receipt = value;
      if (typeof receipt === "string") {
        try { receipt = JSON.parse(receipt); } catch { continue; }
      }
      if (typeof receipt?.report_id === "string" && receipt.report_id) return receipt.report_id;
    }
  }
  return null;
}
