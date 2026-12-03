const base = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000") + "/assistant/conversations";

export type Action = { id?: string; label: string; status: string; summary?: string; kind?: string; model?: string };
export type Source = { title?: string; url?: string; href?: string; document_id?: string; excerpt?: string };
export type Message = {
  id: string; role: "user" | "assistant"; content: string;
  status: "queued" | "running" | "completed" | "failed" | "interrupted";
  actions: Action[]; sources: Source[]; model?: string; request_id?: string;
  report_id?: string | null; report_title?: string; run_id?: string | null; run_status?: string; created_at: string;
};
export type Thread = { id: string; title: string; updated_at: string };
export type Conversation = Thread & { messages: Message[] };

export class ChatError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function request(path: string, init?: RequestInit) {
  const token = window.localStorage.getItem("mindvision_token");
  if (!token) throw new ChatError(401, "登录已失效，请重新登录。");
  let response: Response;
  try {
    response = await fetch(base + path, {
      ...init, cache: "no-store",
      headers: { Authorization: "Bearer " + token, ...(init?.body ? { "Content-Type": "application/json" } : {}) },
    });
  } catch {
    throw new ChatError(0, "连接中断，请检查网络并重试。");
  }
  if (response.ok) return response;
  const body = await response.json().catch(() => ({}));
  const detail = typeof body.detail === "string" && body.detail.length <= 220 ? body.detail : "";
  const label = response.status === 401 ? "登录已失效，请重新登录。"
    : response.status === 404 ? "未找到此会话或报告。"
    : response.status === 409 ? "当前请求有冲突，请刷新会话后再试。"
    : response.status === 422 ? "消息内容不符合要求，请检查后重试。"
    : "暂时无法连接对话服务，请稍后重试。";
  throw new ChatError(response.status, response.status !== 401 && detail ? detail : label);
}

export async function listThreads(): Promise<{ items: Thread[] }> {
  return (await request("")).json();
}
export async function createThread(): Promise<Conversation> {
  return (await request("", { method: "POST", body: "{}" })).json();
}
export async function readThread(id: string): Promise<Conversation> {
  return (await request("/" + encodeURIComponent(id))).json();
}
export async function postTurn(id: string, text: string, requestId: string): Promise<Conversation> {
  return (await request("/" + encodeURIComponent(id) + "/messages", {
    method: "POST", body: JSON.stringify({ text, request_id: requestId }),
  })).json();
}
export async function downloadReport(conversationId: string, reportId: string) {
  const res = await request("/" + encodeURIComponent(conversationId) + "/reports/" + encodeURIComponent(reportId));
  const href = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = href;
  a.download = "分析报告-" + reportId + ".md";
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(href), 2000);
}
