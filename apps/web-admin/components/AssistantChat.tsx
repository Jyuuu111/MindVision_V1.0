"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { ChatError, createThread, downloadReport, listThreads, postTurn, readThread } from "../lib/assistant-client";
import type { Conversation, Message, Source, Thread } from "../lib/assistant-client";
import { formatBeijingTime } from "../lib/ui-page-data";
import { downloadRunReport, isActiveRun, runStatuses } from "../lib/professional-client";
import { ConsoleIcon } from "./ConsoleIcon";

function urlFor(source: Source) {
  try { const url = new URL(source.url || ""); return ["https:", "http:"].includes(url.protocol) ? url.href : ""; }
  catch { return ""; }
}

const stateText: Record<string, string> = {
  queued: "排队中", pending: "等待中", running: "执行中", completed: "已完成",
  succeeded: "已完成", failed: "失败", interrupted: "已中断", skipped: "已跳过",
};

function Mark({ small = false }: { small?: boolean }) {
  return <span className={small ? "chat-mark small" : "chat-mark"} aria-hidden="true">
    <svg fill="none" viewBox="0 0 32 32" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      <path d="M16 8V5"/><circle cx="16" cy="4" r="1.4" fill="currentColor"/>
      <rect x="5" y="9" width="22" height="17" rx="6"/><path d="M2.5 16v3m27-3v3"/>
      <circle cx="11.5" cy="16" r="1.35" fill="currentColor"/><circle cx="20.5" cy="16" r="1.35" fill="currentColor"/><path d="M13 21h6"/>
    </svg>
  </span>;
}

type ChatGlyph = "new" | "thread" | "verify" | "discuss" | "team";
function ChatIcon({ name }: { name: ChatGlyph }) {
  const shapes = {
    new: <path d="M12 5v14m-7-7h14"/>,
    thread: <path d="M6 4h12a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-7l-5 4v-4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2Z"/>,
    verify: <><path d="m12 3 7 3v5c0 4-3.1 7.8-7 10-3.9-2.2-7-6-7-10V6Z"/><path d="m9 12 2 2 4-5"/></>,
    discuss: <><path d="M3 19h18M5 15l5-6 4 3 5-7"/><path d="M15 5h4v4"/></>,
    team: <><circle cx="12" cy="6" r="2.6"/><circle cx="5.5" cy="17.5" r="2.6"/><circle cx="18.5" cy="17.5" r="2.6"/><path d="m10.5 8.5-3.6 6.4m6.6-6.4 3.6 6.4m-9 2.6h7.7"/></>,
  };
  return <svg className="chat-icon" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round">{shapes[name]}</svg>;
}

function AnswerText({ message }: { message: Message }) {
  // Render model text as React text. Outbound links only come from source receipts.
  const lines = message.content.split(/\r?\n/);
  const inline = (text: string) => text.split(/(\*\*[^*]+\*\*|\[\d+\])/g).map((part, index) => {
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={index}>{part.slice(2, -2)}</strong>;
    const match = part.match(/^\[(\d+)\]$/);
    if (match && message.sources[Number(match[1]) - 1]) return <a key={index} href={`#source-${message.id}-${match[1]}`}>{part}</a>;
    return part;
  });
  return <div className="chat-text">{lines.map((line, i) => {
    if (!line.trim()) return null;
    if (/^#{1,6}\s/.test(line)) return <p className="chat-subheading" key={i}>{inline(line.replace(/^#{1,6}\s+/, ""))}</p>;
    return <p key={i}>{inline(line.replace(/^[-*]\s+/, "• "))}</p>;
  })}</div>;
}

function Turn({ message, threadId }: { message: Message; threadId: string }) {
  const [downloading, setDownloading] = useState(false);
  const [error, setError] = useState("");
  if (message.role === "user") return <div className="chat-user"><strong>你</strong><p>{message.content}</p></div>;
  const pending = message.status === "queued" || message.status === "running";
  const failed = message.status === "failed" || message.status === "interrupted";
  async function download() {
    if ((!message.report_id && !message.run_id) || downloading) return;
    setDownloading(true); setError("");
    try {
      if (message.run_id) await downloadRunReport(message.run_id, "markdown", message.report_title);
      else if (message.report_id) await downloadReport(threadId, message.report_id);
    }
    catch (err) { setError(err instanceof Error ? err.message : "报告下载失败。"); }
    finally { setDownloading(false); }
  }
  return <article className="chat-reply" data-reply-state={message.status}>
    <Mark small/>
    <div className="chat-reply-body">
      <div className="chat-byline"><strong>知澜助手</strong>
        {message.model && <small>{message.model}</small>}
        {pending && <span role="status" className="chat-pending">{stateText[message.status]}</span>}
        {failed && <span className="chat-failed">{stateText[message.status]}</span>}
      </div>
      {message.actions.length > 0 && <div className="chat-actions" aria-label="协作记录"><strong className="chat-trace-label">协作记录</strong>{message.actions.map((action, i) =>
        <details key={action.id || i}>
          <summary><span className="chat-action-dot" data-state={action.status}/>{action.kind === "agent" ? "委派 · " : ""}{action.label}<small>{stateText[action.status] || action.status}</small></summary>
          {action.model && <small>{action.model}</small>}
          <p>{action.summary || (action.status === "running" ? "正在等待成员或工具返回结果。" : "此步骤没有附加说明。")}</p>
        </details>)}</div>}
      {message.content && <AnswerText message={message}/>}
      {failed && !message.content && !message.run_id && <p>本次请求未完成，可以重新提交或继续提问。</p>}
      {failed && /系统设置|未配置|缺少配置|尚未配置/.test(message.content) && <Link className="chat-download" href="/settings">打开模型设置</Link>}
      {message.sources.length > 0 && <section className="chat-sources"><strong>引用来源</strong>
        <ol>{message.sources.map((source, i) => {
          const url = urlFor(source);
          const local = /^\/(?:tasks|reports|contents)\/[\w-]+$/.test(source.href || "") ? source.href : undefined;
          return <li key={i} id={`source-${message.id}-${i + 1}`}>{url
            ? <a href={url} target="_blank" rel="noopener noreferrer">{source.title || new URL(url).hostname} ↗</a>
            : local ? <Link href={local}>{source.title || "查看记录"} ↗</Link>
            : source.title || source.document_id || "知识库材料"}
            {source.excerpt && <details><summary>材料摘录</summary><p>{source.excerpt}</p></details>}</li>;
        })}</ol></section>}
      {message.run_id && <Link className="chat-download" href={"/tasks/" + encodeURIComponent(message.run_id)}>查看任务{message.run_status && " · " + (runStatuses[message.run_status] || message.run_status)} →</Link>}
      {(message.run_id ? message.run_status === "completed" : !!message.report_id) && <button className="chat-download" type="button" onClick={download} disabled={downloading}>{downloading ? "正在下载…" : "下载报告 · " + (message.report_title || "Markdown")}</button>}
      {error && <p role="alert" className="chat-error">{error}</p>}
    </div>
  </article>;
}

function rememberSelection(id: string) {
  const url = new URL(window.location.href);
  if (id) url.searchParams.set("conversation", id);
  else url.searchParams.delete("conversation");
  window.history.replaceState(window.history.state, "", url);
}

const starters = [
  { icon: "verify", title: "事实核查", hint: "核对说法与原始证据", prompt: "请核查下面这条说法，并列出支持和质疑它的证据。\n" },
  { icon: "discuss", title: "舆情分析", hint: "梳理讨论焦点与分歧", prompt: "请分析以下事件的讨论焦点，说明各项判断的依据。\n" },
  { icon: "team", title: "了解助手", hint: "查看助手能力与分工", prompt: "你有哪些功能？" },
] as const;

export function AssistantChat() {
  const [threads, setThreads] = useState<Thread[]>([]);
  const [historyQuery, setHistoryQuery] = useState("");
  const [active, setActive] = useState("");
  const [detail, setDetail] = useState<Conversation | null>(null);
  const [ready, setReady] = useState(false);
  const [loading, setLoading] = useState(false);
  const [sending, setSending] = useState(false);
  const [readError, setError] = useState<ChatError | null>(null);
  const [sendError, setSendError] = useState<ChatError | null>(null);
  const error = sendError || readError;
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [reload, setReload] = useState(0);
  const selection = useRef("");
  const sendLock = useRef(false);
  const retryKey = useRef<{ id: string; text: string; key: string } | null>(null);
  const pane = useRef<HTMLDivElement>(null);
  const nearEnd = useRef(true);
  const input = useRef<HTMLTextAreaElement>(null);
  const draft = drafts[active] || "";
  const pending = !!detail?.messages.some(m => m.role === "assistant" && (m.status === "queued" || m.status === "running"));
  const query = historyQuery.trim().toLowerCase();
  const visibleThreads = threads.filter(thread => !query || thread.title?.toLowerCase().includes(query));
  const relatedRuns = new Map<string, Message>();
  for (const message of detail?.messages || []) {
    if (message.role === "assistant" && message.run_id) relatedRuns.set(message.run_id, message);
  }

  function showError(err: unknown) {
    setError(err instanceof ChatError ? err : new ChatError(0, "读取对话失败，请重试。"));
  }
  function update(row: Conversation) {
    setDetail(row);
    setThreads(prev => [row, ...prev.filter(it => it.id !== row.id)].sort((a, b) => b.updated_at.localeCompare(a.updated_at)));
  }
  function select(id: string) {
    selection.current = id; nearEnd.current = true;
    setActive(id); setDetail(null); setError(null); setSendError(null); setLoading(!!id); rememberSelection(id);
    if (!id) input.current?.focus();
  }
  useEffect(() => {
    let current = true;
    setError(null);
    listThreads().then(({ items }) => {
      if (!current) return;
      setThreads(items);
      if (!ready) {
        const requested = new URLSearchParams(window.location.search).get("conversation");
        select(requested || items[0]?.id || "");
      }
      setReady(true);
    }).catch(err => { if (current) showError(err); });
    return () => { current = false; };
    // Reload is explicit. Selecting a conversation should not re-fetch the index.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reload]);

  useEffect(() => {
    if (!ready || !active) return;
    let current = true;
    let timer: ReturnType<typeof setTimeout>;
    async function read() {
      try {
        const row = await readThread(active);
        if (!current || selection.current !== active) return;
        const retry = retryKey.current;
        if (retry?.id === active && row.messages.some(m => m.request_id === retry.key)) {
          retryKey.current = null;
          setSendError(null);
          setDrafts(prev => prev[active]?.trim() === retry.text ? { ...prev, [active]: "" } : prev);
        }
        update(row); setError(null); setLoading(false);
        if (row.messages.some(m => m.role === "assistant" && (isActiveRun(m.status) || isActiveRun(m.run_status)))) {
          timer = setTimeout(read, document.hidden ? 5000 : 1250);
        }
      } catch (err) {
        if (!current) return;
        setLoading(false); showError(err);
      }
    }
    if (!sending) void read();
    return () => { current = false; clearTimeout(timer); };
  }, [ready, active, reload, sending]);

  useEffect(() => {
    if (nearEnd.current && pane.current) pane.current.scrollTop = pane.current.scrollHeight;
  }, [detail, active]);

  function edit(value: string) { setDrafts(prev => ({ ...prev, [active]: value })); }
  async function submit() {
    const text = draft.trim();
    if (!ready || loading || sendLock.current || pending || !text || text.length > 8000 || (active && !detail)) return;
    sendLock.current = true;
    setSending(true); setError(null); setSendError(null); nearEnd.current = true;
    let id = active;
    try {
      if (!id) {
        const row = await createThread();
        id = row.id;
        selection.current = id; rememberSelection(id); setActive(id); update(row);
        setDrafts(prev => ({ ...prev, "": "", [id]: text }));
      }
      if (!retryKey.current || retryKey.current.id !== id || retryKey.current.text !== text) {
        retryKey.current = { id, text, key: crypto.randomUUID() };
      }
      const row = await postTurn(id, text, retryKey.current.key);
      retryKey.current = null;
      update(row);
      setDrafts(prev => ({ ...prev, [id]: "" }));
    } catch (err) {
      setSendError(err instanceof ChatError ? err : new ChatError(0, "无法确认消息是否已提交，请重新读取会话后重试。"));
    }
    finally { sendLock.current = false; setSending(false); input.current?.focus(); }
  }

  const disabled = !ready || loading || sending || pending || !!(active && !detail) || error?.status === 401;
  return <section className="chat-page">
    <header className="chat-heading"><h1>智能体对话</h1><Link className="asset-button" href="/launch"><ConsoleIcon name="launch" size={16}/>手动分析 <span aria-hidden="true">↗</span></Link></header>
    <div className="chat-workspace">
      <aside className="chat-history" aria-label="对话历史"><button type="button" className="chat-new" aria-label="＋ 新对话" disabled={sending || !ready} onClick={() => select("")}><ChatIcon name="new"/>新对话</button>
        <h2>最近对话</h2>
        {!!threads.length && <label className="chat-history-search">
          <ConsoleIcon name="search" size={15}/>
          <input aria-label="筛选对话" placeholder="筛选对话" type="search" value={historyQuery} onChange={event => setHistoryQuery(event.target.value)}/>
        </label>}
        <div className="chat-history-list">
        {visibleThreads.map(t => <button type="button" key={t.id} disabled={sending} aria-current={active === t.id ? "true" : undefined} onClick={() => { if (active !== t.id) select(t.id); }} title={t.title}>
          <ChatIcon name="thread"/><span><strong>{t.title || "新对话"}</strong><small>{formatBeijingTime(t.updated_at)}</small></span>
        </button>)}
        {ready && !visibleThreads.length && <p>{query ? "没有匹配的对话" : "暂无历史对话"}</p>}</div>
      </aside>
      <div className="chat-main"><header className="chat-current"><Mark small/><div className="chat-current-title"><strong>{detail?.title || (active ? threads.find(t => t.id === active)?.title || "正在读取对话" : "知澜助手")}</strong><small>主智能体</small></div>
        {relatedRuns.size > 0 && <details key={active} className="chat-run-index">
          <summary><ConsoleIcon name="tasks" size={16}/>会话任务 <span>{relatedRuns.size}</span></summary>
          <ul aria-label="会话关联任务">{Array.from(relatedRuns.entries()).reverse().map(([runId, message]) =>
            <li key={runId}><Link href={"/tasks/" + encodeURIComponent(runId)}>
              <span>{message.report_title || formatBeijingTime(message.created_at) || "专业分析"}</span>
              <small>{message.run_status && (runStatuses[message.run_status] || message.run_status)}</small>
            </Link></li>)}</ul>
        </details>}
      </header>
        <div className="chat-stream" ref={pane} onScroll={e => {const node = e.currentTarget; nearEnd.current = node.scrollHeight - node.clientHeight - node.scrollTop < 90;}}>
          {loading || (!ready && !error) ? <p className="chat-wait" role="status">正在读取对话…</p>
            : detail?.messages.length ? detail.messages.map(m => <Turn key={m.id} message={m} threadId={active}/>)
            : !error && <div className="chat-welcome"><Mark/><h2>今天想弄清什么问题？</h2><p>告诉我你关心的事件，或贴上一段材料。我会邀请合适的成员一起分析。</p>
                <div className="chat-starters">{starters.map(({icon, title, hint, prompt}) => <button key={title} aria-label={title} type="button" onClick={() => {edit(prompt); input.current?.focus();}}>
                  <ChatIcon name={icon}/><strong>{title}</strong><small>{hint}</small><span aria-hidden="true">↗</span>
                </button>)}</div>
              </div>}
        </div>
        {error && <div className="chat-error" role="alert">{error.message} {error.status === 401 ? <Link href="/login">重新登录</Link> : <button type="button" onClick={() => {setSendError(null); setReload(n => n + 1);}}>重新读取</button>}</div>}
        <form className="chat-compose" onSubmit={e => {e.preventDefault(); void submit();}}>
          <textarea aria-label="向知澜助手发送消息" ref={input} maxLength={8000} disabled={!ready || sending || error?.status === 401} value={draft} onChange={e => edit(e.target.value)}
            placeholder={pending ? "可以先写下追问，当前请求完成后发送…" : "描述想解决的问题，或粘贴需要核查的材料…"}
            onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) { e.preventDefault(); void submit(); } }}/>
          <div className="chat-compose-foot"><small>Enter 发送 · Shift + Enter 换行</small><button type="submit" disabled={disabled || !draft.trim()}>{sending ? "正在提交" : "发送"} <span aria-hidden="true">↑</span></button></div>
        </form>
      </div>
    </div>
  </section>;
}
