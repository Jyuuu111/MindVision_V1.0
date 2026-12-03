"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { formatBeijingTime } from "../lib/ui-page-data";
import "./execution-workspace.css";
import { isActiveRun, listRuns, RunError, runStatuses, workflowNames, type ProfessionalRun } from "../lib/professional-client";

export function ProfessionalRunList({ limit, compact = false, reports = false }: {
  limit: number; compact?: boolean; reports?: boolean;
}) {
  const [page, setPage] = useState(0);
  const [reload, setReload] = useState(0);
  const [items, setItems] = useState<ProfessionalRun[] | null>(null);
  const [more, setMore] = useState(false);
  const [error, setError] = useState<RunError | null>(null);
  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout>;
    setItems(null); setError(null);
    async function refresh() {
      try {
        const rows = await listRuns(limit, page * limit, reports);
        if (!live) return;
        setItems(rows.items); setMore(rows.has_more); setError(null);
        if (rows.items.some(row => isActiveRun(row.status))) timer = setTimeout(refresh, 4000);
      } catch (e) {
        if (!live) return;
        setItems(null); setMore(false);
        setError(e instanceof RunError ? e : new RunError(0, "读取任务失败。"));
      }
    }
    void refresh();
    return () => { live = false; clearTimeout(timer); };
  }, [limit, page, reload, reports]);

  return <div className="pr-list">
    {error ? <p className="records-notice" role="alert">{error.message} {error.status === 401
      ? <Link href="/login">重新登录</Link> : <button type="button" className="text-button" onClick={() => setReload(n => n + 1)}>重新读取</button>}</p>
      : !items ? <p className="records-notice" role="status">正在读取…</p>
      : !items.length ? <p className="records-notice">{reports ? "尚无已完成的分析报告。" : "尚无任务。可在对话中交办，或从手动分析开始。"}</p>
      : compact && reports ? <ul className="records-links dashboard-report-list" aria-label="最近分析报告">
        {items.map(row => <li key={row.run_id}><Link href={"/tasks/" + encodeURIComponent(row.run_id) + "#report"}>{row.result?.title || row.goal}</Link>
          <time dateTime={row.updated_at}>{formatBeijingTime(row.updated_at)}</time></li>)}
      </ul>
      : <div className="records-scroll"><table className="zh-table records-table" aria-label={reports ? "我的分析报告" : "我的任务"}><thead><tr>
        <th scope="col">{reports ? "报告名称" : "任务目标"}</th><th scope="col">分析类型</th>
        {!reports && <th scope="col">进度</th>}<th scope="col">更新时间（北京）</th></tr></thead>
        <tbody>{items.map(row => <tr key={row.run_id}>
          <td><Link className="pr-row-goal" href={"/tasks/" + encodeURIComponent(row.run_id) + (reports ? "#report" : "")}>{reports && row.result?.title ? row.result.title : row.goal}</Link>
            {reports && row.result?.title && row.goal !== row.result.title && <small className="pr-current-step">{row.goal}</small>}</td>
          <td><span className="pr-type-label">{workflowNames[row.workflow_type]}</span></td>{!reports && <td><span className={"home-status " + row.status}>{row.confirmation_reason === "initial_approval" ? "待审批" : runStatuses[row.status] || row.status}</span>
            {isActiveRun(row.status) && row.current_step && <small className="pr-current-step">{row.current_step}</small>}</td>}
          <td><time dateTime={row.updated_at}>{formatBeijingTime(row.updated_at)}</time></td></tr>)}</tbody></table></div>}
    {!compact && (more || page > 0) && <nav className="records-pager" aria-label="我的记录分页">
      <button type="button" className="text-button" disabled={!page || !items} onClick={() => setPage(page - 1)}>上一页</button>
      <span>第 {page + 1} 页</span><button type="button" className="text-button" disabled={!more || !items} onClick={() => setPage(page + 1)}>下一页</button></nav>}
  </div>;
}

