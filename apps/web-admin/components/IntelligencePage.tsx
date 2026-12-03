import Link from "next/link";
import type { ReactNode } from "react";
import { formatBeijingTime, type UiPagePayload } from "../lib/ui-page-data";
import type { ListResponse } from "../lib/api";
import { ProfessionalRunList } from "./ProfessionalRunList";

import { AssetEmpty, AssetHeader } from "./AssetPage";
import { ConsoleIcon } from "./ConsoleIcon";

type Row = Record<string, any>;
type Column = { heading: string; read: (row: Row) => ReactNode };

const taskKinds: Record<string, string> = {
  sentiment: "舆情分析", verification: "真假研判", crawl: "数据采集", report: "报告生成",
  multi_agent: "协作分析", search_verify: "检索核查", direct: "直接问答", knowledge: "知识检索",
};
const statuses: Record<string, string> = {
  pending: "待执行", queued: "排队中", running: "运行中", interrupted: "已暂停",
  completed: "已完成", failed: "失败", cancelled: "已取消",
};

function Header({ title, children }: { title: string; children: ReactNode }) {
  return <header className="page-heading"><h1 className="page-title">{title}</h1><div className="heading-actions">{children}</div></header>;
}

function ReadError() {
  return <p className="records-notice" role="alert">暂时无法读取记录，请刷新页面重试。</p>;
}

function Table({ rows, cols, label }: { rows: Row[]; cols: Column[]; label: string }) {
  return <div className="records-scroll"><table className="zh-table records-table" aria-label={label}>
    <thead><tr>{cols.map(col => <th scope="col" key={col.heading}>{col.heading}</th>)}</tr></thead>
    <tbody>{rows.map((row, i) => <tr key={row.id || row.href || row.key || i}>
      {cols.map(col => <td key={col.heading}>{col.read(row) ?? "—"}</td>)}
    </tr>)}</tbody>
  </table></div>;
}

const taskCols: Column[] = [
  { heading: "分析对象", read: r => <Link href={`/tasks/${encodeURIComponent(r.id)}`}>{r.input_value || r.id}</Link> },
  { heading: "类型", read: r => taskKinds[r.workflow_type] || r.workflow_type },
  { heading: "执行状态", read: r => <><span className={`home-status ${r.status}`}>{statuses[r.status] || r.status}</span>
    {r.status === "failed" && r.error_message && <small className="record-error">{r.error_message}</small>}</> },
  { heading: "发起时间（北京）", read: r => formatBeijingTime(r.created_at) },
  { heading: "结果", read: r => r.report_id ? <Link href={`/reports/${encodeURIComponent(r.report_id)}`}>查看报告</Link> : "—" },
];

const reportCols: Column[] = [
  { heading: "报告名称", read: r => <Link href={`/reports/${encodeURIComponent(r.id)}`}>{r.title || r.id}</Link> },
  { heading: "关联记录", read: r => r.content_id && (String(r.content_id).startsWith("run_")
    ? <Link href={`/tasks/${encodeURIComponent(r.content_id)}`}>执行过程</Link>
    : <Link href={`/contents/${encodeURIComponent(r.content_id)}`}>来源材料</Link>) },
  { heading: "生成时间（北京）", read: r => formatBeijingTime(r.created_at) },
];

export const RECORDS_PER_PAGE = 20;

export function RecordIndex({ kind, records, page }: { kind: "tasks" | "reports"; records: ListResponse | null; page: number }) {
  const tasks = kind === "tasks";
  const title = tasks ? "任务中心" : "报告中心";
  const pages = Math.ceil((records?.total || 0) / RECORDS_PER_PAGE);
  return <section className="records-page">
    <Header title={title}><Link href={tasks ? "/reports" : "/tasks"} className="btn secondary">{tasks ? "查看报告" : "查看任务"}</Link><Link href="/launch" className="btn">发起分析</Link></Header>
    <section className="records-section"><h2>{tasks ? "我的任务" : "我的分析报告"}</h2><ProfessionalRunList key={kind} limit={RECORDS_PER_PAGE} reports={!tasks}/></section>
    <details className="pr-archive" open={page > 1 || undefined}><summary>{tasks ? "历史任务" : "历史报告"}{records && " · " + records.total + " 条"}</summary>
    {!records ? <ReadError/> : records.items.length
      ? <Table rows={records.items} cols={tasks ? taskCols : reportCols} label={title}/>
      : <p className="records-notice">{page > 1 ? "本页没有记录。" : tasks ? "尚无分析任务。发起分析后，可在这里查看执行过程。" : "尚无已生成的报告。"}</p>}
    {records && (page > 1 || pages > 1) && <nav className="records-pager" aria-label="记录分页">
      {page > 1 && <Link href={`/${kind}?page=${Math.min(page - 1, Math.max(1, pages))}`}>上一页</Link>}
      <span>第 {page} 页 · 共 {records.total} 条</span>
      {page < pages && <Link href={`/${kind}?page=${page + 1}`}>下一页</Link>}
    </nav>}</details>
  </section>;
}

function readiness(r: Row) {
  if (r.configured) return r.local ? "本地可用" : "已配置";
  const reason = String(r.reason || "待配置")
    .replace(/[A-Z_]+_API_KEY/g, "访问密钥")
    .replace(/[A-Z_]+_MODEL_NAME/g, "模型名称")
    .replace(/API Key/g, "访问密钥");
  const label = reason.replace(/^缺少当前搜索源\s+(\S+)\s+的\s*访问密钥$/, "$1 密钥待配置");
  return <Link className="config-needed" href="/settings" title={reason}>{label}</Link>;
}

export function AgentDirectory({ records }: { records: ListResponse | null }) {
  const groups = new Map<string, Row[]>();
  for (const r of records?.items || []) {
    const group = r.domain || r.group || "其他";
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group)!.push(r);
  }
  return <section className="asset-page">
    <AssetHeader title="智能体中心"><Link href="/tasks" className="asset-button">执行记录</Link><Link href="/settings" className="asset-button primary"><ConsoleIcon name="settings" size={16}/>配置服务</Link></AssetHeader>
    {!records ? <ReadError/> : !groups.size ? <div className="asset-surface"><AssetEmpty icon="agents" title="暂无已登记的成员"/></div>
      : Array.from(groups, ([group, rows]) => <section className="asset-member-group" key={group}>
        <header className="asset-section-title"><h2>{group}</h2><span>{rows.length} 位成员</span></header>
        <div className="asset-member-grid">{rows.map(r => <article className="asset-member" key={r.key || r.name}>
          <header><span className="asset-member-icon"><ConsoleIcon name="agents" size={20}/></span>
            <h3>{String(r.name).replace(/\s*(?:Agent|智能体)$/i, "") || r.name}</h3>
            <span className="asset-member-state" data-ready={Boolean(r.configured)}>{readiness(r)}</span></header>
          {r.capability && <p>{r.capability}</p>}
          <dl className="asset-dl"><div><dt>输入</dt><dd>{r.input || "—"}</dd></div><div><dt>工具</dt><dd>{r.tools || "—"}</dd></div></dl>
        </article>)}</div></section>)}
  </section>;
}

export function DashboardRecords({ page }: { page: UiPagePayload }) {
  const risks = page.table?.rows || [];
  const reports = page.right?.reports || [];
  return <section className="records-page">
    <Header title="全域总览"><Link href="/launch" className="btn">发起分析</Link></Header>
    <section className="records-section dashboard-section"><div className="records-title"><h2><ConsoleIcon name="tasks" size={18}/>我的最近任务</h2><Link href="/tasks">全部任务 →</Link></div>
      <ProfessionalRunList limit={5} compact/>
    </section>
    {page.placeholder ? <ReadError/> : <>
      <section className="records-section dashboard-section"><div className="records-title"><h2><ConsoleIcon name="risks" size={18}/>待关注的中高风险内容</h2><Link href="/risks">全部风险记录 →</Link></div>
        {risks.length ? <Table label="中高风险内容" rows={risks} cols={[
          { heading: "内容", read: r => <Link href={r.href}>{r.title}</Link> },
          { heading: "风险等级", read: r => r.risk_level }, { heading: "风险分", read: r => r.score },
          { heading: "来源", read: r => r.source }, { heading: "记录时间（UTC）", read: r => r.time },
        ]}/> : <AssetEmpty icon="risks" title="暂无中高风险记录"/>}
      </section>
      <section className="records-section dashboard-section"><div className="records-title"><h2><ConsoleIcon name="reports" size={18}/>最近分析报告</h2><Link href="/reports">报告中心 →</Link></div>
        <ProfessionalRunList limit={3} compact reports/>
        {reports.length > 0 && <details className="asset-disclosure"><summary>历史归档</summary>
          <ul className="records-links">{reports.map(r => <li key={r.id}><Link href={`/reports/${encodeURIComponent(r.id!)}`}>{r.title}</Link><time>{r.time} UTC</time></li>)}</ul>
        </details>}
      </section>
    </>}
  </section>;
}
