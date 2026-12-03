"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";
import { listMemberContracts, policyNames, RunError, startRun, workflowNames, type EvidencePolicy, type MemberContract, type WorkflowType } from "../lib/professional-client";
import { ProfessionalRunList } from "../components/ProfessionalRunList";
import "../components/execution-workspace.css";

const standardMembers = { verification: ["fact_check", "source_credibility"], sentiment: ["insight", "risk_content", "propagation_risk"] };

export function HomeLaunch() {
  const router = useRouter();
  const [type, setType] = useState<WorkflowType>("verification");
  const [policy, setPolicy] = useState<EvidencePolicy>("platform");
  const [goal, setGoal] = useState("");
  const [materials, setMaterials] = useState("");
  const [query, setQuery] = useState("");
  const [roles, setRoles] = useState<string[]>([]);
  const [review, setReview] = useState(false);
  const [pauseAfterEvidence, setPauseAfterEvidence] = useState(false);
  const [localModel, setLocalModel] = useState(false);
  const [members, setMembers] = useState<MemberContract[] | null>(null);
  const [membersLoading, setMembersLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [expired, setExpired] = useState(false);
  const submitting = useRef(false);
  const lastSubmission = useRef<{ signature: string; id: string } | null>(null);
  const needsKeywords = policy === "web" || (policy === "platform" && (!!materials.trim() || goal.trim().length > 120));
  async function loadMembers() {
    if (membersLoading) return;
    setMembersLoading(true);
    try { const registry = await listMemberContracts(); setMembers(registry.items); }
    catch (e) { setError(e instanceof Error ? e.message : "专业成员读取失败。"); }
    finally { setMembersLoading(false); }
  }
  function chooseType(next: WorkflowType) {
    setType(next);
    setRoles(prev => prev.filter(key => !standardMembers[next].includes(key)));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (submitting.current || !goal.trim()) return;
    const sources = materials.trim().split(/\n\s*\n/).map(s => s.trim()).filter(Boolean)
      .map((excerpt, i) => ({ title: "提供的材料 " + (i + 1), excerpt }));
    if (policy === "provided_only" && !sources.length) { setError("请粘贴要分析的原文。"); return; }
    if (sources.length > 24 || sources.some(s => s.excerpt.length > 8000) || sources.reduce((n, s) => n + s.excerpt.length, 0) > 50000) {
      setError("最多可提交 24 份材料，每份不超过 8,000 字，材料总长不超过 50,000 字。"); return;
    }
    if (needsKeywords && !query.trim()) { setError("请填写检索用的事件名称或关键词。"); return; }
    const input = { workflow_type: type, evidence_policy: policy, goal: goal.trim(), sources,
      search_query: policy === "provided_only" ? "" : query.trim(), extra_roles: roles, require_human_review: review,
      pause_after_evidence: pauseAfterEvidence, ...(localModel ? { model_profile: "local_ollama" as const } : {}) };
    const signature = JSON.stringify(input);
    if (lastSubmission.current?.signature !== signature) {
      lastSubmission.current = { signature, id: crypto.randomUUID() };
    }
    submitting.current = true; setBusy(true); setError(""); setExpired(false);
    try {
      const run = await startRun({ ...input, request_id: lastSubmission.current.id });
      router.push("/tasks/" + encodeURIComponent(run.run_id));
    } catch (e) {
      setExpired(e instanceof RunError && e.status === 401);
      setError(e instanceof Error ? e.message : "任务提交失败，请重试。");
      submitting.current = false; setBusy(false);
    }
  }

  return <section className="records-page professional-page execution-launch">
    <header className="page-heading"><h1 className="page-title">手动分析</h1><Link className="btn secondary" href="/">与助手对话</Link></header>
    <form className="pr-form" onSubmit={submit}>
      <div className="pr-input-panel">
      <div className="pr-type-group"><h2>分析类型</h2><div className="pr-type-options" role="group" aria-label="分析类型">
        {(Object.keys(workflowNames) as WorkflowType[]).map(key =>
          <button type="button" key={key} disabled={busy} aria-label={workflowNames[key]} aria-pressed={key === type}
            onClick={() => chooseType(key)}><strong>{workflowNames[key]}</strong>
            <span>{key === "verification" ? "核查具体说法及其来源" : "研判讨论焦点与传播风险"}</span></button>)}
      </div></div>
      <label className="pr-field"><strong>任务目标</strong><textarea required maxLength={8000} rows={2} value={goal} disabled={busy}
        onChange={e => setGoal(e.target.value)} placeholder={type === "verification" ? "写下要核对的说法或两份材料中的疑点" : "写下事件名称，以及希望了解的讨论焦点或风险"}/></label>
      {policy !== "provided_only" && <label className="pr-field"><strong>{policy === "web" ? "公开检索关键词" : "平台检索关键词"}{!needsKeywords && <small>（选填）</small>}</strong>
        <input value={query} disabled={busy} maxLength={160} required={needsKeywords} onChange={e => setQuery(e.target.value)}
          placeholder={needsKeywords ? "输入用于检索的事件名称或简短关键词" : "留空时使用上面的任务目标检索"}/></label>}
      <label className="pr-field"><strong>原文材料{policy !== "provided_only" && <small>（选填）</small>}</strong>
        <textarea rows={3} value={materials} required={policy === "provided_only"} disabled={busy}
          onChange={e => setMaterials(e.target.value)} placeholder="粘贴原文；多份材料之间留一行空行，可在段首注明出处和日期。"/></label>
      </div>
      <aside className="pr-settings-panel" aria-label="执行设置">
      <h2>执行设置</h2>
      <label className="pr-policy">材料范围 <select value={policy} disabled={busy} onChange={e => setPolicy(e.target.value as EvidencePolicy)}>
        {(Object.keys(policyNames) as EvidencePolicy[]).map(key => <option key={key} value={key}>{policyNames[key]}</option>)}
      </select></label>
      <details className="pr-specialists" onToggle={e => { if (e.currentTarget.open && !members) void loadMembers(); }}>
        <summary>协作与执行选项 <small>{[roles.length ? "追加 " + roles.length + " 名成员" : "", review ? "执行前审批" : "",
          pauseAfterEvidence ? "锁定后暂停" : "", localModel ? "本地推理" : ""].filter(Boolean).join(" · ")}</small></summary>
        <div className="pr-review pr-execution-options">
          <label><input type="checkbox" checked={review} disabled={busy} onChange={e => setReview(e.target.checked)}/> 执行前由我确认计划</label>
          <label><input type="checkbox" checked={pauseAfterEvidence} disabled={busy} onChange={e => setPauseAfterEvidence(e.target.checked)}/> 锁定材料后暂停，等我继续</label>
          <label><input type="checkbox" checked={localModel} disabled={busy} onChange={e => setLocalModel(e.target.checked)}/> 本次专业分析使用本地 Ollama</label>
        </div>
        <strong>追加专项成员 <small>最多 2 名</small></strong>
        {membersLoading ? <p role="status">正在读取成员…</p> : members?.length ? <div className="pr-member-options">
          {members.filter(m => m.role !== "task_planner" && !standardMembers[type].includes(m.role)).map(m => <label key={m.role} title={m.assignment}>
            <input type="checkbox" checked={roles.includes(m.role)} disabled={busy || (!roles.includes(m.role) && roles.length === 2)}
              onChange={e => setRoles(prev => e.target.checked ? [...prev, m.role].slice(0, 2) : prev.filter(key => key !== m.role))}/>
            {m.name.replace(/\s+Agent$/i, "")}</label>)}</div>
          : <button className="text-button" type="button" onClick={() => void loadMembers()}>重新读取成员</button>}
      </details>
      <div className="pr-submit">{error && <span role="alert" className="error-text">{error} {expired && <Link href="/login">重新登录</Link>}</span>}
        <button className="btn" disabled={busy || !goal.trim() || (needsKeywords && !query.trim()) || (policy === "provided_only" && !materials.trim())}
          type="submit">{busy ? "正在提交…" : review ? "生成待确认计划" : "开始" + workflowNames[type]}</button></div>
      </aside>
    </form>
    <section className="records-section"><div className="records-title"><h2>我的最近任务</h2><Link href="/tasks">任务中心 →</Link></div>
      <ProfessionalRunList limit={6} compact/></section>
  </section>;
}
