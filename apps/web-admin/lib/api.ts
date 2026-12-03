import type { UiPagePayload } from "./ui-page-data";

// Browser requests use the public host (usually localhost:8000), while
// Next.js server components run inside the web container and must use the
// Compose service name. Without this split, every server-rendered page falls
// back to an empty payload because `localhost` points at the web container.
const API_BASE = typeof window === "undefined"
  ? (process.env.API_INTERNAL_URL || process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000")
  : (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000");

export type ListResponse<T = any> = {
  items: T[];
  total: number;
};

const emptyList: ListResponse = { items: [], total: 0 };

function emptyUiPage(slug: string): UiPagePayload {
  return {
    slug,
    placeholder: true,
    title: slug,
    subtitle: "后端暂未返回该页面数据。",
    metrics: [],
    charts: [],
    table: { title: "数据列表", columns: [], rows: [] },
    right: { activities: [], alerts: [], reports: [], todo: [] },
    agents: [],
    sidebar_mode: "default",
    bottom_mode: "agent_strip",
  };
}

async function apiGet<T>(path: string, fallback: T): Promise<T> {
  try {
    const res = await fetch(`${API_BASE}${path}`, { cache: "no-store" });
    if (!res.ok) throw new Error(`GET ${path} failed: ${res.status}`);
    return await res.json();
  } catch {
    return fallback;
  }
}

export async function postJson(path: string, data?: unknown, authenticated = false) {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (authenticated) {
    const token = typeof window !== "undefined" && window.localStorage.getItem("mindvision_token");
    if (!token) throw new Error("请重新登录。");
    headers.Authorization = `Bearer ${token}`;
  }
  const res = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers,
    body: data ? JSON.stringify(data) : undefined,
  });
  if (!res.ok) {
    if (authenticated && res.status === 401) throw new Error("登录已过期，请重新登录。");
    if (authenticated && res.status === 403) throw new Error("只有管理员可以修改服务配置或测试连接。");
    const body = await res.text().catch(() => "");
    let message = "";
    try {
      const detail = JSON.parse(body)?.detail;
      if (typeof detail === "string") message = detail;
    } catch { /* Non-JSON errors use the status below. */ }
    if (message) throw new Error(message);
    throw new Error(`请求失败（HTTP ${res.status}）`);
  }
  return res.json();
}

export async function getTasks() {
  return apiGet<ListResponse | null>("/crawl/tasks", null);
}

export async function getTaskContents(taskId: string) {
  return apiGet<ListResponse>(`/crawl/tasks/${taskId}/contents`, emptyList);
}

export async function getContents() {
  return apiGet<ListResponse>("/contents", emptyList);
}

export function getAssetRecords(kind: "contents" | "risks", limit: number, offset: number, query = "") {
  const search = new URLSearchParams({limit: String(limit), offset: String(offset)});
  if (query) search.set("query", query);
  return apiGet<ListResponse | null>(`/${kind}?${search}`, null);
}

export async function getContent(id: string) {
  return apiGet<any | null>(`/contents/${id}`, null);
}

export async function getRisks() {
  return apiGet<ListResponse>("/risks", emptyList);
}

export async function getRisk(id: string) {
  return apiGet<any | null>(`/risks/${id}`, null);
}

export async function getReports() {
  return apiGet<ListResponse>("/reports", emptyList);
}

export async function getReport(id: string) {
  const legacy = await apiGet<any | null>(`/reports/${id}`, null);
  if (legacy) return legacy;
  const v2 = await apiGet<any | null>(`/api/v2/reports/${id}`, null);
  if (!v2) return null;
  const body = v2.report || {};
  return {
    id,
    title: body.title || `MindVision V2 研判报告：${body.query || id}`,
    content_id: body.run_id || v2.run_id || "V2 Harness",
    risk_id: null,
    created_at: body.generated_at || v2.created_at || "",
    markdown: body.markdown || body.content || "",
    html: body.html || "",
    storage_key: null,
    v2_mcp: true,
    tool_history: body.tool_history || [],
    source_urls: body.source_urls || [],
  };
}

export async function getInsightSummary() {
  return apiGet("/insights/summary", {
    content_total: 0,
    risk_total: 0,
    high_risk_total: 0,
    risk_level_distribution: {},
    risk_type_distribution: {},
    summary: "暂无可汇总内容。请先创建采集任务或运行案例。",
  });
}

export async function getRuntimeSummary() {
  return apiGet("/runtime/summary", {
    agents_online: 0,
    agents_total: 0,
    tasks_total: 0,
    crawl_tasks_total: 0,
    high_risk_total: 0,
    reports_total: 0,
  });
}

export async function createCrawlTask(data: {
  source_type: "keyword" | "url" | "manual";
  platform: string;
  keyword?: string;
  url?: string;
  title?: string;
  text?: string;
}) {
  return postJson("/crawl/tasks", data, true);
}

export async function analyzeContent(contentId: string) {
  return postJson(`/risk/analyze/${contentId}`);
}

export async function analyzeContentAsync(contentId: string) {
  return postJson(`/risk/analyze/${contentId}/async`);
}

export async function createReport(contentId: string) {
  return postJson(`/reports/content/${contentId}`);
}

export async function createWorkflowReport(contentId: string, collaboration: unknown) {
  return postJson(`/reports/workflow/${contentId}`, { collaboration });
}

export async function createWorkflowReportAsync(contentId: string, collaboration: unknown) {
  return postJson(`/reports/workflow/${contentId}/async`, { collaboration });
}

export async function runAgentCollaboration(data: {
  query: string;
  max_results?: number;
  provider?: string;
  workflow_type?: "sentiment" | "verification";
  use_search?: boolean;
  knowledge_base_slugs?: string[];
}) {
  return postJson("/agents/collaboration/run", data);
}

export async function runAgentCollaborationAsync(data: {
  query: string;
  workflow_type?: "sentiment" | "verification";
  use_search?: boolean;
  knowledge_base_slugs?: string[];
}) {
  return postJson("/agents/collaboration/run/async", data);
}

export async function startWorkflowJob(data: {
  input: string;
  workflow_type: "sentiment" | "verification";
  platform?: string;
  knowledge_base_slugs?: string[];
  multi_source?: boolean;
  search_providers?: string[];
  start_date?: string;
  end_date?: string;
}) {
  return postJson("/workflows/run", data);
}

/** V2 Harness/MCP execution contract.  This is the only submit path used by
 * the production workbench; the V1 function above remains for old history
 * pages and migration tooling. */
export async function createV2Run(data: {
  query: string;
  workflow_type?: "sentiment" | "verification";
  task_type?: "direct" | "knowledge" | "search_verify" | "multi_agent";
  mcp_enabled?: boolean;
  idempotency_key?: string;
  top_k?: number;
  timeout_seconds?: number;
  max_attempts?: number;
}) {
  return postJson("/api/v2/runs", data);
}

export async function getV2Run(runId: string) {
  return apiGet<any | null>(`/api/v2/runs/${runId}`, null);
}

export async function getV2RuntimeMetrics() {
  return apiGet("/api/v2/runtime/metrics", {
    runs: 0,
    task_success_rate: 0,
    p50_latency_ms: 0,
    p95_latency_ms: 0,
    retry_attempts: 0,
    mcp_calls: 0,
  });
}

export async function getWorkflowJobs() {
  return apiGet<ListResponse>("/workflows/jobs", emptyList);
}

export async function getWorkflowJob(jobId: string) {
  return apiGet<any | null>(`/workflows/jobs/${jobId}`, null);
}

export async function getReportAudit(id: string) {
  const legacy = await apiGet<any | null>(`/reports/${id}/audit.json`, null);
  if (legacy) return legacy;

  // V2 Report MCP artifacts carry their own auditable tool history.  Build a
  // read-only page model from that artifact when the legacy DB audit endpoint
  // has no row; do not invent model/token metrics that V2 did not record.
  const v2 = await apiGet<any | null>(`/api/v2/reports/${id}`, null);
  const body = v2?.report;
  if (!body) return null;
  const run = body.run_id ? await apiGet<any | null>(`/api/v2/runs/${body.run_id}`, null) : null;
  const runResult = run?.result || {};
  const toolHistory = Array.isArray(runResult.tool_history) ? runResult.tool_history : (Array.isArray(body.tool_history) ? body.tool_history : []);
  const sourceUrls = Array.isArray(runResult.report?.source_urls) ? runResult.report.source_urls : (Array.isArray(body.source_urls) ? body.source_urls : []);
  let provider = "未记录";
  const webSearch = toolHistory.find((item: any) => item?.tool === "web_search");
  const rawSearch = Array.isArray(webSearch?.content) ? webSearch.content[0] : webSearch?.content;
  if (rawSearch) {
    try { provider = JSON.parse(rawSearch)?.provider || provider; } catch { /* keep explicit unknown */ }
  }
  return {
    search: {
      collected_source_count: sourceUrls.length,
      providers_succeeded: provider,
      data_gaps: "V2 Report MCP 未提供该字段",
    },
    totals: {
      turn_count: toolHistory.length,
      model_call_count: "未记录",
      token_usage: null,
      elapsed_ms: run?.metrics?.latency_ms ?? null,
    },
    harness: {
      quality_gate: null,
      quality_gate_status: "not_run",
      human_review_required: false,
      selected_agents: run?.route?.required_tools?.length ? "V2 Harness Agent Loop + MCP" : "V2 Harness Agent Loop",
      skipped_agents: [],
      selected_specialists: "MCP web_search / hybrid_search",
      skipped_specialists: [],
    },
    source_materials: sourceUrls.map((url: string) => ({ url, title: url })),
    agents: toolHistory.map((item: any) => ({
      agent: `MCP/${item?.tool || "unknown"}`,
      status: item?.is_error ? "failed" : "completed",
      elapsed_ms: item?.latency_ms,
    })),
  };
}

export async function createKnowledgeCandidatesFromReport(reportId: string, baseId: string) {
  return postJson("/knowledge/candidates/from-report", { report_id: reportId, base_id: baseId });
}

export async function approveKnowledgeCandidate(documentId: string) {
  return postJson(`/knowledge/candidates/${documentId}/approve`);
}

export async function ingestKnowledgeCandidate(documentId: string) {
  return postJson(`/knowledge/candidates/${documentId}/ingest`);
}
export async function getAgentRuns() {
  return apiGet<ListResponse>("/agents/runs", emptyList);
}

export async function getAgentRun(runId: string) {
  return apiGet<any | null>(`/agents/runs/${runId}`, null);
}

export async function getKnowledgeBases() {
  return apiGet<ListResponse>("/knowledge/bases", emptyList);
}

export async function createKnowledgeBase(data: {
  slug: string;
  name: string;
  domain?: string;
  description?: string;
}) {
  return postJson("/knowledge/bases", data);
}

export async function getKnowledgeDocuments(baseId: string) {
  return apiGet<ListResponse>(`/knowledge/bases/${baseId}/documents`, emptyList);
}

export async function uploadKnowledgeDocument(baseId: string, file: File, title?: string) {
  const formData = new FormData();
  formData.append("file", file);
  if (title) formData.append("title", title);
  const res = await fetch(`${API_BASE}/knowledge/bases/${baseId}/documents`, {
    method: "POST",
    body: formData,
  });
  if (!res.ok) throw new Error(`上传知识库文件失败：${res.status}`);
  return res.json();
}

export async function deleteKnowledgeDocument(documentId: string) {
  const res = await fetch(`${API_BASE}/knowledge/documents/${documentId}`, { method: "DELETE" });
  if (!res.ok) throw new Error(`删除知识库文件失败：${res.status}`);
  return res.json();
}

export async function getAgentStatus(validateRemote = false) {
  return apiGet(`/agents/status?validate_remote=${validateRemote ? "true" : "false"}`, {
    items: [],
    total: 0,
    online: 0,
    offline: 0,
    validated_remote: validateRemote,
  });
}

export async function getSystemSettings() {
  return apiGet("/system/settings", {
    groups: [],
    values: {},
    env_file: ".env",
    secret_policy: "密钥字段不会明文返回。",
  });
}

export async function saveSystemSettings(values: Record<string, unknown>) {
  return postJson("/system/settings", { values }, true);
}

export async function testProviderConnection() {
  return postJson("/provider/test", undefined, true);
}
export async function loginAdmin(username: string, password: string) {
  return postJson("/auth/login", { username, password });
}

export async function getUiPage(slug: string) {
  return apiGet(`/ui/pages/${slug}`, {
    slug,
    title: slug,
    payload: emptyUiPage(slug),
    cache: { hit: false, ttl_seconds: 0 },
  });
}

export async function getRecentTasks(limit = 10) {
  const records = await getRecordPage("tasks", limit, 0);
  if (!records) throw new Error("暂时无法读取最近任务");
  return records;
}

export function getRecordPage(kind: "tasks" | "reports", limit: number, offset: number) {
  const path = kind === "tasks" ? "/workflows/jobs" : "/reports";
  return apiGet<ListResponse | null>(`${path}?limit=${limit}&offset=${offset}`, null);
}

export function getRegisteredAgents() {
  return apiGet<ListResponse | null>("/agents/status?validate_remote=false", null);
}


