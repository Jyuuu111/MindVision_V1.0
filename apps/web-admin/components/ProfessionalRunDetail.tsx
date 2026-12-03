"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import { formatBeijingTime } from "../lib/ui-page-data";
import { ConsoleIcon } from "./ConsoleIcon";
import "./execution-workspace.css";
import { downloadRunReport, isActiveRun, pauseRun, policyNames, readRun, resumeRun, RunError, runStatuses, workflowNames,
  type ProfessionalRun, type ReportFormat, type RunSource, type Step } from "../lib/professional-client";

const verdicts: Record<string, string> = { corroborated: "证据相符", limited: "证据有限", disputed: "有争议" };
const formats: ReportFormat[] = ["markdown", "html", "pdf"];

function SourceTitle({ source }: { source: RunSource }) {
  const title = source.title || "来源材料";
  try {
    const url = new URL(source.url || "");
    if (["https:", "http:"].includes(url.protocol)) return <a href={url.href} target="_blank" rel="noopener noreferrer">{title} ↗</a>;
  } catch { /* A pasted source can have no public URL. */ }
  if (/^\/(contents|reports|tasks)\/[\w-]+$/.test(source.href || "")) return <Link href={source.href!}>{title} ↗</Link>;
  return <>{title}</>;
}

function SourceList({ sources }: { sources: RunSource[] }) {
  return <section id="run-evidence" className="pr-panel pr-source-panel"><h2>依据材料 <small>{sources.length} 份</small></h2><ol className="pr-sources">
    {sources.map((source, i) => <li key={source.id ?? i} id={"pr-source-" + (source.id ?? i + 1)}>
      <strong>[{source.id ?? i + 1}] <SourceTitle source={source}/></strong>
      {source.excerpt && <details><summary>查看原文摘录</summary><p>{source.excerpt}</p></details>}
    </li>)}</ol></section>;
}

function Grounds({ items }: { items: { source_id: number; quote: string }[] }) {
  return <>{items.map((g, i) => <blockquote key={i}><a href={"#pr-source-" + g.source_id}>[{g.source_id}]</a> {g.quote}</blockquote>)}</>;
}

function duration(ms?: number | null) {
  if (ms == null) return "暂无记录";
  if (ms < 1000) return ms + " 毫秒";
  if (ms < 60000) return (ms / 1000).toFixed(1) + " 秒";
  return Math.floor(ms / 60000) + " 分 " + Math.floor(ms % 60000 / 1000) + " 秒";
}

function Operations({ run }: { run: ProfessionalRun }) {
  const ops = run.operations;
  if (!ops) return null;
  const u = ops.usage;
  const uncertain = u.unpriced_calls > 0;
  const apiFee = u.known_api_cny.toLocaleString("zh-CN", { maximumFractionDigits: 8 });
  const latest = ops.incidents[ops.incidents.length - 1];
  const recovery = run.requires_confirmation ? (run.confirmation_reason === "initial_approval" ? "等待批准计划" : "等待确认是否重试")
    : run.status === "paused" ? "可从已保存步骤继续" : latest && ops.delivered ? "已恢复并交付"
    : latest ? (run.can_resume ? "可从失败步骤恢复" : "已重新执行") : "无异常记录";
  return <section className="pr-panel pr-operation-panel" id="run-operations" aria-label="运行记录"><div className="pr-heading-row"><h2>运行记录</h2>
    <small>任务编号 {run.run_id}</small></div>
    <dl className="pr-operations">
      <div><dt>交付结果</dt><dd>{ops.delivered ? <a href="#report">已生成报告 ↗</a> : runStatuses[run.status]}</dd>
        <small>已保存 {ops.completed_steps} 步{ops.evidence_version ? " · " + ops.source_count + " 份材料" : ""}{ops.delivered && (ops.reviewed_findings ? " · 已复核 " + ops.reviewed_findings + " 项判断" : " · 尚缺可复核判断")}</small></div>
      <div><dt>耗时最长的步骤</dt><dd>{ops.slowest ? ops.slowest.label + " · " + duration(ops.slowest.duration_ms) : "等待执行"}</dd>
        <small>总历时 {duration(ops.elapsed_ms)}，已观测执行 {duration(ops.active_ms)}
          {!!ops.unobserved_ms && "，失联时段 " + duration(ops.unobserved_ms)}</small></div>
      <div><dt>模型用量与费用</dt><dd>{u.confirmed_calls} 次已回执{u.local_calls ? " · 本地 " + u.local_calls + " 次" : ""}</dd>
        <small>已记录输入 {u.input_tokens.toLocaleString()}／输出 {u.output_tokens.toLocaleString()} Token
          {u.unmetered_responses > 0 && " · " + u.unmetered_responses + " 次无完整用量"}<br/>
          {uncertain ? (u.known_api_cny ? "已核算 API 费用 ¥" + apiFee + "，总额待核" : "API 费用待核") : "模型 API 估算 ¥" + apiFee}
          {!!u.unknown_attempts && " · " + u.unknown_attempts + " 次回执未知"}
          {!!u.pending_attempts && " · " + u.pending_attempts + " 步等待回执"}</small></div>
      <div><dt>中断与恢复</dt><dd>{recovery}</dd>
        <small>{latest ? latest.step + " · 第 " + latest.attempt + " 次尝试" : run.current_step || "等待领取"}
          {latest?.retry_wait_ms != null && " · " + duration(latest.retry_wait_ms) + " 后重试"}</small></div>
    </dl>
    {ops.evidence_version && <small>证据版本 <code title={ops.evidence_version}>{ops.evidence_version.slice(0, 16)}</code>
      {ops.visible_chars < ops.excerpt_chars && " · 成员可见 " + ops.visible_chars + "／" + ops.excerpt_chars + " 字"}</small>}
  </section>;
}

function observedDuration(step: Step) {
  return (step.attempt_log || []).reduce((total, attempt) => {
    if (!attempt.started_at || !attempt.finished_at || !["completed", "failed"].includes(attempt.status || "")) return total;
    const elapsed = Date.parse(attempt.finished_at) - Date.parse(attempt.started_at);
    return Number.isFinite(elapsed) && elapsed > 0 ? total + elapsed : total;
  }, 0);
}

function Receipt({ step, elapsed, longest }: { step: Step; elapsed: number; longest: number }) {
  const result = step.result;
  const attempts = step.attempt_log?.filter(a => a.attempt);
  return <li data-state={step.status}>
    <div className="pr-step-title"><strong>{step.label}</strong><span className={"home-status " + step.status}>{runStatuses[step.status] || step.status}</span>
      {!!step.attempts && step.attempts > 1 && <small>第 {step.attempts} 次执行</small>}</div>
    {elapsed > 0 && <div className="pr-step-duration" title="已观测执行耗时">
      <span className="pr-duration-track" aria-hidden="true"><span style={{width: (100 * elapsed / longest) + "%"}}/></span>
      <small>{duration(elapsed)}</small>
    </div>}
    {result?.summary && <p>{result.summary}</p>}
    {step.error && <p className="error-text">{step.error}</p>}
    {!!result?.findings?.length && <details><summary>查看分析依据 · {result.findings.length} 项</summary>{result.findings.map(f =>
      <div className="pr-finding" key={f.id}><strong>{f.statement}</strong><Grounds items={f.grounds || []}/>{f.recommendation && <p>{f.recommendation}</p>}</div>)}</details>}
    {!!result?.reviews?.length && <details><summary>查看复核判断 · {result.reviews.length} 项</summary>{result.reviews.map((r, i) =>
      <div className="pr-finding" key={i}><strong>第 {r.finding_id} 项 · {verdicts[r.verdict] || r.verdict}</strong>
        <p>{r.reason}</p><Grounds items={r.grounds || []}/>{r.next_action && <p>{r.next_action}</p>}</div>)}</details>}
    {!!attempts?.length && <details className="pr-attempts"><summary>执行记录 · {attempts.length} 次</summary>
      {attempts.map(a => <div key={a.attempt}><strong>第 {a.attempt} 次 · {runStatuses[a.status || ""] || a.status}</strong>
        {a.started_at && <small>　{formatBeijingTime(a.started_at)}{a.finished_at && " · " + duration(Date.parse(a.finished_at) - Date.parse(a.started_at))}</small>}
        {a.error && <p>{a.error}</p>}
        {a.model_receipts?.map((m, i) => <p key={i}>{m.model} · {m.local ? "本机" : "模型服务"} · {duration(m.duration_ms)}
          {m.response_received ? " · 输入 " + (m.input_tokens ?? "未知") + "／输出 " + (m.output_tokens ?? "未知") + " Token" : " · 未收到模型回执"}</p>)}
      </div>)}</details>}
  </li>;
}

function ReportBody({ markdown, sources, title }: { markdown: string; sources: RunSource[]; title?: string }) {
  const ids = new Set(sources.map((s, i) => s.id ?? i + 1));
  const inline = (line: string) => line.split(/(\[\d+\]|\*\*[^*]+\*\*)/g).map((part, i) => {
    const id = part.match(/^\[(\d+)\]$/)?.[1];
    if (id && ids.has(Number(id))) return <a href={"#pr-source-" + id} key={i}>{part}</a>;
    return part.startsWith("**") && part.endsWith("**") ? <strong key={i}>{part.slice(2, -2)}</strong> : part;
  });
  return <div className="pr-report-body">{markdown.split(/\r?\n/).filter(line => line.trim()).map((line, i) => {
    if (i === 0 && line === "# " + title) return null;
    if (/^#{1,6}\s+/.test(line)) return <h3 key={i}>{inline(line.replace(/^#{1,6}\s+/, ""))}</h3>;
    return <p key={i}>{inline(line.replace(/^[-*]\s+/, "• "))}</p>;
  })}</div>;
}

export function ProfessionalRunDetail({ id }: { id: string }) {
  const [run, setRun] = useState<ProfessionalRun | null>(null);
  const [error, setError] = useState<RunError | null>(null);
  const [actionError, setActionError] = useState("");
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState("");
  const [confirming, setConfirming] = useState(false);
  const lock = useRef(false);
  const generation = useRef(0);

  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    const seq = generation.current;
    async function refresh() {
      try {
        const row = await readRun(id);
        if (!live || seq !== generation.current) return;
        setRun(row); setError(null);
        if (isActiveRun(row.status)) timer = setTimeout(refresh, document.hidden ? 6000 : 1750);
      } catch (e) {
        if (!live || seq !== generation.current) return;
        const err = e instanceof RunError ? e : new RunError(0, "任务读取失败。");
        setError(err);
        if ([401, 403, 404].includes(err.status)) setRun(null);
        if (err.status === 0 || err.status >= 500) timer = setTimeout(refresh, 5000);
      }
    }
    void refresh();
    return () => { live = false; clearTimeout(timer); };
  }, [id, reload]);

  async function act(action: "pause" | "resume" | ReportFormat) {
    if (lock.current || !run) return;
    lock.current = true; setBusy(action); setActionError("");
    const change = action === "pause" || action === "resume";
    if (change) generation.current++;
    try {
      if (action === "pause") setRun(await pauseRun(id));
      else if (action === "resume") { setRun(await resumeRun(id, confirming)); setConfirming(false); }
      else await downloadRunReport(id, action, run.result?.title);
    } catch (e) {
      setActionError(e instanceof Error ? e.message : "操作失败，请重试。");
      if (e instanceof RunError && [401, 403, 404].includes(e.status)) { setError(e); setRun(null); }
    } finally {
      lock.current = false; setBusy("");
      if (change) setReload(n => n + 1);
    }
  }

  const policy = run?.evidence_policy || run?.memory?.evidence_policy;
  const awaitingApproval = run?.confirmation_reason === "initial_approval";
  const sources = run?.result?.sources || run?.steps?.find(s => s.key === "snapshot")?.result?.sources || run?.sources || [];
  const hasReport = run?.status === "completed" && !!run.result?.markdown;
  const steps = run?.steps || [];
  const timings = steps.map(observedDuration);
  const longest = Math.max(1, ...timings);
  const completedCount = steps.filter(step => step.status === "completed").length;
  const stepCount = steps.filter(step => step.status !== "skipped").length;
  return <article className="records-page professional-page execution-detail">
    <header className="page-heading"><h1 className="page-title">{run ? workflowNames[run.workflow_type] : "任务详情"}</h1>
      <div className="heading-actions">{run?.conversation_id && <Link className="btn secondary" href={"/?conversation=" + encodeURIComponent(run.conversation_id)}>回到对话</Link>}
        <Link className="btn secondary" href="/tasks">任务中心</Link></div></header>
    {error && <p className="records-notice" role="alert">{error.message} {error.status === 401 ? <Link href="/login">重新登录</Link>
      : <button className="text-button" type="button" onClick={() => setReload(n => n + 1)}>重新读取</button>}</p>}
    {!run && !error && <p role="status" className="records-notice">正在读取任务…</p>}
    {run && <>
      <section className="pr-panel pr-goal-panel"><div className="pr-heading-row"><h2>任务目标</h2>
        <span className={"home-status " + run.status}>{awaitingApproval ? "待审批" : run.pause_requested && isActiveRun(run.status) ? "等待暂停" : runStatuses[run.status] || run.status}</span></div>
        <p className="pr-goal">{run.goal}</p><div className="pr-meta">{policy && <span>{policyNames[policy]}</span>}
          <span>更新于 {formatBeijingTime(run.updated_at)}（北京）</span></div>
        {!!run.memory?.constraints?.length && <p>执行约束　{run.memory.constraints.join("、")}</p>}
      </section>
      <nav className="pr-section-links" aria-label="任务详情目录">
        <a href="#run-steps"><ConsoleIcon name="tasks" size={16}/>执行步骤 <span>{completedCount}/{stepCount}</span></a>
        {hasReport && <a href="#report"><ConsoleIcon name="reports" size={16}/>分析报告</a>}
        {sources.length > 0 && <a href="#run-evidence"><ConsoleIcon name="material" size={16}/>依据材料 <span>{sources.length}</span></a>}
        {run.operations && <a href="#run-operations"><ConsoleIcon name="dashboard" size={16}/>运行记录</a>}
      </nav>
      <Operations run={run}/>
      {actionError && <p role="alert" className="error-text">{actionError}</p>}
      <div className={"pr-result-workspace" + (hasReport || sources.length ? " has-artifacts" : "")}>
      <section className="pr-panel pr-timeline" id="run-steps"><div className="pr-heading-row"><h2>执行步骤</h2><div>
        {isActiveRun(run.status) && <button className="btn secondary" type="button" disabled={!!busy || run.pause_requested}
          onClick={() => void act("pause")}>{run.pause_requested ? "等待当前步骤结束" : "暂停后续步骤"}</button>}
        {run.can_resume && !confirming && <button className="btn" type="button" disabled={!!busy}
          onClick={() => run.requires_confirmation ? setConfirming(true) : void act("resume")}>{awaitingApproval ? "审批任务" : run.requires_confirmation ? "检查并恢复" : "继续执行"}</button>}</div></div>
        {confirming && run.can_resume && <div className="pr-confirm" role="group" aria-label={awaitingApproval ? "审批任务" : "确认重试"}>
          <p>{awaitingApproval ? "请核对上方目标、材料范围和下方的执行步骤。确认后将开始执行。" : "已完成的步骤和材料版本会保留。确认后重新调用当前步骤，请先查看上一次的错误与用量记录。"}</p>
          <button className="btn secondary" type="button" disabled={!!busy} onClick={() => setConfirming(false)}>取消</button>
          <button className="btn" type="button" disabled={!!busy} onClick={() => void act("resume")}>{awaitingApproval ? "审批并开始" : "确认重试该步骤"}</button></div>}
        {run.error && <p className="error-text">{run.error}</p>}
        <ol className="pr-steps">{steps.map((step, index) => <Receipt key={step.key} step={step} elapsed={timings[index]} longest={longest}/>)}</ol></section>
      {(hasReport || sources.length > 0) && <div className="pr-artifacts">
      {hasReport && run.result?.markdown && <section className="pr-panel" id="report"><div className="pr-heading-row"><h2>{run.result.title || "分析报告"}</h2>
        <div className="pr-downloads">{formats.map(f => <button type="button" className="text-button" key={f} disabled={!!busy}
          onClick={() => void act(f)}>{busy === f ? "下载中…" : "下载 " + (f === "markdown" ? "Markdown" : f.toUpperCase())}</button>)}</div></div>
        <ReportBody markdown={run.result.markdown} sources={sources} title={run.result.title}/></section>}
      {sources.length > 0 && <SourceList sources={sources}/>}
      </div>}</div>
    </>}
  </article>;
}

