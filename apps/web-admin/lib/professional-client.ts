import type { Source } from "./assistant-client";

export type WorkflowType = "sentiment" | "verification";
export type EvidencePolicy = "platform" | "web" | "provided_only";
export type ReportFormat = "markdown" | "html" | "pdf";
export type RunSource = Source & { id?: number; origin?: string; published_at?: string };
type Ground = { source_id: number; quote: string };
type Finding = { id: number; statement: string; grounds: Ground[]; recommendation?: string };
type Review = { finding_id: number; verdict: string; reason: string; grounds: Ground[]; next_action?: string };
type ModelReceipt = { model: string; local: boolean; response_received: boolean; input_tokens?: number; output_tokens?: number; duration_ms: number };
type Attempt = { attempt?: number; status?: string; started_at?: string; finished_at?: string; model_receipts?: ModelReceipt[]; error?: string };
export type RunOperations = {
  delivered: boolean; elapsed_ms: number | null; active_ms: number; other_ms: number | null; unobserved_ms: number;
  slowest: { key: string; label: string; duration_ms: number } | null;
  usage: { confirmed_calls: number; unknown_attempts: number; unmetered_responses: number; input_tokens: number;
    output_tokens: number; known_api_cny: number; unpriced_calls: number; local_calls: number; pending_attempts: number };
  incidents: { step: string; attempt: number; status: string; time: string; error: string; retry_wait_ms?: number | null }[];
  completed_steps: number; evidence_version: string | null; source_count: number;
  reviewed_findings: number; excerpt_chars: number; visible_chars: number;
};
export type Step = {
  key: string; label: string; role?: string; status: string; attempts?: number; error?: string | null;
  attempt_log?: Attempt[];
  result?: { summary?: string; model?: string; sources?: RunSource[]; findings?: Finding[]; reviews?: Review[]; evidence_gap?: string } | null;
};
export type ProfessionalRun = {
  run_id: string; workflow_type: WorkflowType; goal: string; status: string;
  created_at: string; updated_at: string; steps?: Step[]; current_step?: string;
  evidence_policy?: EvidencePolicy; conversation_id?: string | null; sources?: RunSource[];
  memory?: { constraints?: string[]; evidence_policy?: EvidencePolicy; pause_after_evidence?: boolean; model_profile?: string };
  operations?: RunOperations;
  result?: { title?: string; markdown?: string; summary?: string; sources?: RunSource[] } | null;
  can_resume?: boolean; requires_confirmation?: boolean; confirmation_reason?: "initial_approval" | "external_retry" | null;
  pause_requested?: boolean; error?: string | null;
};
export type RunInput = {
  goal: string; workflow_type: WorkflowType; evidence_policy: EvidencePolicy; request_id: string;
  sources: { title: string; excerpt: string }[]; search_query?: string; extra_roles?: string[]; require_human_review?: boolean;
  pause_after_evidence?: boolean; model_profile?: "local_ollama";
};

const root = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000") + "/professional/runs";
export class RunError extends Error {
  constructor(public status: number, message: string) { super(message); }
}
async function request(path: string, init?: RequestInit) {
  const token = localStorage.getItem("mindvision_token");
  if (!token) throw new RunError(401, "请先登录。");
  let response: Response;
  try {
    response = await fetch(root + path, {
      ...init, cache: "no-store",
      headers: { Authorization: "Bearer " + token, ...(init?.body ? { "Content-Type": "application/json" } : {}) },
    });
  } catch {
    throw new RunError(0, "网络连接中断，请重试。");
  }
  if (response.ok) return response;
  const code = response.status;
  const data = await response.json().catch(() => ({}));
  const detail = typeof data.detail === "string" && data.detail.length < 250 ? data.detail : "";
  const msg = code === 401 ? "登录已过期，请重新登录。" : code === 404 ? "未找到当前账号的任务或报告。"
    : detail || (code === 422 ? "提交的任务或材料格式有误。" : "读取任务失败，请稍后再试。");
  throw new RunError(code, msg);
}
export async function startRun(body: RunInput): Promise<ProfessionalRun> {
  return (await request("", { method: "POST", body: JSON.stringify(body) })).json();
}
export type MemberContract = { role: string; name: string; assignment: string; version: string };
export async function listMemberContracts(): Promise<{items: MemberContract[]}> {
  return (await request("/member-contracts")).json();
}
export async function readRun(id: string): Promise<ProfessionalRun> {
  return (await request("/" + encodeURIComponent(id))).json();
}
export async function listRuns(limit: number, offset = 0, completed = false): Promise<{ items: ProfessionalRun[]; has_more: boolean }> {
  return (await request("?limit=" + limit + "&offset=" + offset + (completed ? "&status=completed" : ""))).json();
}
export async function resumeRun(id: string, confirm: boolean): Promise<ProfessionalRun> {
  return (await request("/" + encodeURIComponent(id) + "/resume", {
    method: "POST", body: JSON.stringify(confirm ? { confirm_retry: true } : {}),
  })).json();
}
export async function pauseRun(id: string): Promise<ProfessionalRun> {
  return (await request("/" + encodeURIComponent(id) + "/pause", { method: "POST", body: "{}" })).json();
}
export async function downloadRunReport(id: string, format: ReportFormat, title?: string) {
  const response = await request("/" + encodeURIComponent(id) + "/report?format=" + format);
  const url = URL.createObjectURL(await response.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = (title || "分析报告-" + id).replace(/[\\/:*?"<>|]/g, "_").slice(0, 90)
    + "." + (format === "markdown" ? "md" : format);
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
export const workflowNames: Record<WorkflowType, string> = { verification: "真假研判", sentiment: "舆情分析" };
export const policyNames: Record<EvidencePolicy, string> = {
  platform: "平台材料", web: "联网检索", provided_only: "仅使用提供的材料",
};
export const runStatuses: Record<string, string> = {
  queued: "排队中", pending: "待执行", running: "执行中", completed: "已完成", succeeded: "已完成",
  failed: "执行失败", interrupted: "已中断", paused: "已暂停", skipped: "已跳过",
};
export function isActiveRun(status?: string) {
  return status === "queued" || status === "running";
}
