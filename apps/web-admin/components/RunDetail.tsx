"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { getV2Run } from "../lib/api";
import { reportIdFromRun } from "../lib/workflow-client";
import "./execution-workspace.css";

type RunEvent = {
  event_id?: string;
  run_id?: string;
  seq?: number;
  event?: string;
  node?: string | null;
  payload?: Record<string, any>;
  timestamp?: string;
};

type RunRecord = {
  run_id: string;
  trace_id?: string;
  status?: string;
  route?: { task_type?: string; required_tools?: string[] };
  payload?: { query?: string; workflow_type?: string };
  result?: { tool_history?: any[]; report?: Record<string, any>; error?: string };
  metrics?: Record<string, any>;
  current_node?: string;
  last_event?: string;
  events?: RunEvent[];
};

type Status = "pending" | "running" | "succeeded" | "failed" | "skipped" | "paused" | "stopped";

const TOOL_META: Record<string, { label: string; caption: string; icon: string }> = {
  web_search: { label: "多源网页检索", caption: "Search MCP", icon: "⌕" },
  hybrid_search: { label: "知识库混合检索", caption: "Knowledge MCP", icon: "⌘" },
  save_report: { label: "报告与附件生成", caption: "Report MCP", icon: "▤" },
};

const STATIC_NODES = [
  { id: "input", label: "任务输入", caption: "V2 API", icon: "01" },
  { id: "planning", label: "路由规划", caption: "Harness Planner", icon: "02" },
  { id: "context", label: "上下文预算", caption: "Context Manager", icon: "03" },
  { id: "runtime", label: "执行分析", caption: "Harness Runtime", icon: "04" },
];

const eventLabels: Record<string, string> = {
  "run.started": "已接收任务", "planning.completed": "已生成执行计划", "context.compacted": "已整理上下文",
  "node.started": "开始执行节点", "node.finished": "节点执行结束", "tool.started": "开始调用工具",
  "tool.finished": "已收到工具回执", "run.resumed": "任务已恢复", "run.interrupted": "等待人工确认",
  "run.failed": "任务执行失败", "run.completed": "任务已完成",
};

function eventLabel(event: RunEvent) {
  if (event.event === "tool.finished" && event.payload?.status === "failed") return "工具调用失败";
  if (event.event === "node.finished" && event.payload?.status === "failed") return "节点执行失败";
  return eventLabels[event.event || ""] || event.event || "任务事件";
}

function statusLabel(status: Status) {
  return { pending: "等待执行", running: "执行中", succeeded: "已完成", failed: "失败", skipped: "未执行", paused: "等待人工确认", stopped: "已中断" }[status];
}

function statusTone(status: Status) {
  return `run-node--${status}`;
}

function fmtTime(value?: string) {
  if (!value) return "—";
  try { return new Date(value).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" }); } catch { return value; }
}

function fmtDuration(value: unknown) {
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 ? `${Math.round(n)} ms` : "—";
}

function hostName(value: string) {
  try { return new URL(value).hostname; } catch { return "来源 URL"; }
}

function eventStatus(event: RunEvent): Status {
  const name = String(event.event || "");
  const payloadStatus = String(event.payload?.status || "");
  if (name === "run.started") return "succeeded";
  if (name === "run.interrupted") return "paused";
  if (name.endsWith("failed") || payloadStatus === "failed") return "failed";
  if (name.endsWith("finished") || name === "run.completed" || name === "planning.completed" || name === "context.compacted") return "succeeded";
  if (name.endsWith("started")) return "running";
  return "running";
}

function mergeEvents(previous: RunEvent[], incoming: RunEvent[]) {
  const byId = new Map<string, RunEvent>();
  [...previous, ...incoming].forEach((event) => {
    const key = event.event_id || `${event.seq}-${event.event}`;
    byId.set(key, event);
  });
  return Array.from(byId.values()).sort((a, b) => Number(a.seq || 0) - Number(b.seq || 0));
}

function nodeFromEvent(event: RunEvent) {
  const tool = event.payload?.tool || (event.node || "").replace(/^mcp:/, "");
  if (tool && TOOL_META[tool]) return `tool:${tool}`;
  if (event.node === "router" || event.event === "planning.completed") return "planning";
  if (event.node === "context" || event.event === "context.compacted") return "context";
  if (event.event === "run.interrupted" || event.event === "run.resumed") return "runtime";
  if (event.node === "runtime" || event.event === "node.started" || event.event === "node.finished") return "runtime";
  if (event.event === "run.started") return "input";
  if (event.event === "run.completed" || event.event === "run.failed") return "complete";
  return event.node || event.event || "unknown";
}

function deriveNodes(run: RunRecord, events: RunEvent[]) {
  const required = new Set(run.route?.required_tools || []);
  const terminal = run.status === "completed" || run.status === "failed";
  const missing: Status = terminal ? "skipped" : "pending";
  const byNode = new Map<string, RunEvent>();
  events.forEach((event) => byNode.set(nodeFromEvent(event), event));
  const nodeStatus = (event?: RunEvent): Status => {
    if (!event) return missing;
    const status = eventStatus(event);
    if (status === "running" && terminal) return "stopped";
    return status;
  };
  const planned = [
    ...STATIC_NODES,
    ...Object.entries(TOOL_META)
      .filter(([tool]) => required.has(tool) || byNode.has(`tool:${tool}`))
      .map(([tool, meta]) => ({ id: `tool:${tool}`, ...meta })),
    { id: "complete", label: "任务结束", caption: "运行结果", icon: "✓" },
  ];
  return planned.map((node) => {
    const event = byNode.get(node.id);
    let status = nodeStatus(event);
    if (node.id === "input" && run.run_id) status = "succeeded";
    if (node.id === "complete" && terminal) status = run.status === "failed" ? "failed" : "succeeded";
    return { ...node, status, event };
  });
}

function NodeCard({ node, selected, onSelect }: { node: ReturnType<typeof deriveNodes>[number]; selected: boolean; onSelect: () => void }) {
  return (
    <button className={`run-node ${statusTone(node.status)} ${selected ? "is-selected" : ""}`} aria-pressed={selected} onClick={onSelect} type="button">
      <span className="run-node__icon" aria-hidden="true">{node.icon}</span>
      <span className="run-node__body"><b>{node.label}</b><small>{node.caption}</small></span>
      <span className="run-node__status">{statusLabel(node.status)}</span>
    </button>
  );
}

export function RunDetail({ initialRun, runId }: { initialRun: RunRecord; runId: string }) {
  const [run, setRun] = useState<RunRecord>(initialRun);
  const [events, setEvents] = useState<RunEvent[]>(initialRun.events || []);
  const [selectedId, setSelectedId] = useState("runtime");
  const [connection, setConnection] = useState("");

  useEffect(() => {
    let disposed = false;
    let source: EventSource | null = null;
    let retryTimer: number | undefined;
    let lastSeq = 0;
    let retryDelay = 1000;
    const base = (process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000").replace(/\/$/, "");
    const terminal = (status?: string) => status === "completed" || status === "failed";
    const absorb = (incoming: RunEvent[]) => {
      for (const event of incoming) lastSeq = Math.max(lastSeq, Number(event.seq || 0));
      setEvents((items) => mergeEvents(items, incoming));
    };
    const recover = async () => {
      const latest: RunRecord | null = await getV2Run(runId);
      if (disposed) return;
      if (latest) {
        setRun(latest);
        absorb(latest.events || []);
        if (terminal(latest.status)) {
          setConnection("");
          return;
        }
      }
      setConnection("正在恢复任务进度…");
      retryTimer = window.setTimeout(open, retryDelay);
      retryDelay = Math.min(retryDelay * 2, 8000);
    };
    const open = () => {
      if (disposed) return;
      source = new EventSource(`${base}/api/v2/runs/${encodeURIComponent(runId)}/events?after=${lastSeq}`);
      source.onopen = () => setConnection("");
      const listener = (message: MessageEvent) => {
        if (disposed) return;
        let event: RunEvent;
        try { event = JSON.parse(message.data); } catch {
          source?.close();
          void recover();
          return;
        }
        absorb([event]);
        retryDelay = 1000;
        if (event.event === "run.completed" || event.event === "run.failed") {
          source?.close();
          setRun((record) => ({ ...record, status: event.event === "run.completed" ? "completed" : "failed" }));
          void recover();
        } else if (event.event === "run.interrupted") {
          setRun((record) => ({ ...record, status: "interrupted" }));
        } else if (event.event === "run.resumed" || event.event === "planning.completed") {
          setRun((record) => ({ ...record, status: "running" }));
        }
      };
      for (const name of ["run.started", "planning.completed", "context.compacted", "node.started", "node.finished", "tool.started", "tool.finished", "run.interrupted", "run.resumed", "run.completed", "run.failed"]) {
        source.addEventListener(name, listener);
      }
      source.onerror = () => {
        source?.close();
        if (!disposed) void recover();
      };
    };
    setRun(initialRun);
    setEvents(initialRun.events || []);
    setConnection("");
    for (const event of initialRun.events || []) lastSeq = Math.max(lastSeq, Number(event.seq || 0));
    if (!terminal(initialRun.status)) open();
    return () => {
      disposed = true;
      window.clearTimeout(retryTimer);
      source?.close();
    };
  }, [runId, initialRun]);

  const nodes = useMemo(() => deriveNodes(run, events), [run, events]);
  const selected = nodes.find((node) => node.id === selectedId) || nodes[0];
  const selectedEvents = events.filter((event) => nodeFromEvent(event) === selected?.id);
  const sourceUrls = Array.isArray(run.result?.report?.source_urls) ? run.result?.report?.source_urls : [];
  const status = String(run.status || "queued");
  const reportId = reportIdFromRun(run);
  const statusLabels: Record<string, string> = { queued: "排队中", running: "执行中", interrupted: "等待人工确认", failed: "执行失败", completed: "已完成" };
  const workflowLabel = run.payload?.workflow_type === "verification" ? "真假研判" : run.payload?.workflow_type === "sentiment" ? "舆情分析" : "分析任务";

  return (
    <div className="run-detail-page execution-trace">
      <header className="run-detail-hero">
        <div>
          <div className="run-detail-kicker"><span className={`run-live-dot ${status === "completed" ? "is-done" : status === "failed" ? "is-failed" : ""}`} /> {workflowLabel}</div>
          <h1>{run.payload?.query || "未命名运行"}</h1>
          {connection && <p role="status">{connection}</p>}
        </div>
        <div className="run-detail-hero__actions">
          <span className={`run-status-badge ${status}`}>{statusLabels[status] || status}</span>
          <Link className="btn secondary" href="/tasks">任务中心</Link>
          {reportId ? <Link className="btn" href={`/reports/${encodeURIComponent(reportId)}`}>查看报告</Link> : null}
        </div>
      </header>

      {status === "failed" && run.result?.error && <p className="error-text" role="alert">{run.result.error}</p>}

      <div className="run-detail-layout">
        <section className="run-panel run-panel--graph">
          <div className="run-panel__head"><div><h2>执行步骤</h2></div><span className="run-panel__hint">点击节点查看事件</span></div>
          <div className="run-graph">
            {nodes.map((node, index) => <div className="run-graph__item" key={node.id}><NodeCard node={node} selected={selected?.id === node.id} onSelect={() => setSelectedId(node.id)} />{index < nodes.length - 1 ? <div className="run-graph__edge" /> : null}</div>)}
          </div>
        </section>

        <section className="run-panel run-panel--timeline">
          <div className="run-panel__head"><div><h2>执行记录</h2></div></div>
          <div className="run-event-list">
            {events.length ? events.slice().reverse().map((event) => (
              <button className={`run-event ${nodeFromEvent(event) === selected?.id ? "is-active" : ""}`} key={event.event_id || `${event.seq}-${event.event}`} type="button" onClick={() => setSelectedId(nodeFromEvent(event))}>
                <span className={`run-event__dot ${eventStatus(event)}`} />
                <span className="run-event__main"><b title={event.event}>{eventLabel(event)}</b><small>{event.payload?.tool || event.node || "Harness"}</small></span>
                <span className="run-event__time">#{event.seq || "—"}<br />{fmtTime(event.timestamp)}</span>
              </button>
            )) : <div className="run-empty">等待事件写入检查点…</div>}
          </div>
        </section>

        <aside className="run-panel run-panel--inspector">
          <div className="run-panel__head"><div><h2>{selected?.label || "节点详情"}</h2></div><span className={`run-inspector-status ${selected?.status}`}>{selected ? statusLabel(selected.status) : "—"}</span></div>
          <p className="run-inspector-caption">{selected?.caption || "实际事件详情"}</p>
          <div className="run-inspector-facts">
            {selected?.event?.payload?.latency_ms != null && <div><span>耗时</span><b>{fmtDuration(selected.event.payload.latency_ms)}</b></div>}
            {selected?.event?.payload?.source_count != null && selected.id !== "tool:save_report" && <div><span>来源数</span><b>{selected.event.payload.source_count}</b></div>}
          </div>
          {selectedEvents.length ? <div className="run-inspector-events"><h3>节点事件</h3>{selectedEvents.map((event) => <div key={event.event_id || `${event.seq}`}><b title={event.event}>{eventLabel(event)}</b><span>{fmtTime(event.timestamp)}</span>{event.payload?.error ? <p>{event.payload.error}</p> : null}</div>)}</div> : <div className="run-inspector-note">暂无执行记录。</div>}
          <div className="run-inspector-links"><span>执行追踪编号</span><code>{run.trace_id || "未记录"}</code></div>
        </aside>
      </div>

      {sourceUrls.length > 0 && <section className="run-panel run-panel--evidence">
        <div className="run-panel__head"><h2>来源原文（{sourceUrls.length}）</h2></div>
        <div className="run-source-grid">{sourceUrls.map((url: string) => <a href={url} key={url} target="_blank" rel="noreferrer"><span>↗</span><b>{hostName(url)}</b><small>{url}</small></a>)}</div>
      </section>}
    </div>
  );
}
