import Link from "next/link";
import { getReport, getReportAudit } from "../../../lib/api";
import { formatBeijingTime } from "../../../lib/ui-page-data";
import { AssetEmpty, AssetHeader } from "../../../components/AssetPage";

function value(value: unknown, fallback = "未记录") {
  if (value === null || value === undefined || value === "") return fallback;
  if (Array.isArray(value)) return value.join("、") || fallback;
  return String(value);
}

function escapeHtml(value: unknown) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function renderReportMarkdown(markdown: string) {
  const out: string[] = [];
  let code = false;
  let codeLines: string[] = [];
  let list = false;
  const closeList = () => { if (list) { out.push("</ul>"); list = false; } };
  for (const raw of markdown.split(/\r?\n/)) {
    const line = raw.trimEnd();
    if (line.startsWith("```")) {
      if (code) { out.push(`<pre><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`); codeLines = []; code = false; }
      else { closeList(); code = true; }
      continue;
    }
    if (code) { codeLines.push(line); continue; }
    if (!line.trim()) { closeList(); continue; }
    const inline = escapeHtml(line).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noreferrer">$1</a>');
    if (line.startsWith("# ")) { closeList(); out.push(`<h1>${inline.slice(2)}</h1>`); }
    else if (line.startsWith("## ")) { closeList(); out.push(`<h2>${inline.slice(3)}</h2>`); }
    else if (line.startsWith("### ")) { closeList(); out.push(`<h3>${inline.slice(4)}</h3>`); }
    else if (line.startsWith("> ")) { closeList(); out.push(`<blockquote>${inline.slice(2)}</blockquote>`); }
    else if (line.startsWith("- ")) { if (!list) { out.push("<ul>"); list = true; } out.push(`<li>${inline.slice(2)}</li>`); }
    else if (line.startsWith("|")) { closeList(); const cells = line.replace(/^\||\|$/g, "").split("|").map((cell) => cell.trim()); if (!cells.every((cell) => /^[-: ]+$/.test(cell))) out.push(`<div class="report-table-row">${cells.map((cell) => `<span>${cell}</span>`).join("")}</div>`); }
    else { closeList(); out.push(`<p>${inline}</p>`); }
  }
  closeList();
  if (code) out.push(`<pre><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
  return out.join("\n");
}

function managementMarkdown(markdown: string, title: string) {
  const internalHeadings = ["工具与运行审计", "工具调用与审计", "工具调用与可复核审计", "运行审计", "运行摘要（Markdown）", "知识库检索证据", "未纳入正文的知识库命中", "附录：证据索引"];
  // 旧报告把这些字段写成 Markdown 粗体（例如 `**运行 ID**：`），
  // 因此按字段名过滤，而不是依赖冒号紧邻字段名。
  const internalLines = ["运行 ID", "工作流路由", "路由", "MCP 工具调用", "MCP 调用总数", "完整 MCP 原始返回", "tool_history"];
  const output: string[] = [];
  const lines = markdown.split(/\r?\n/);
  const first = lines.findIndex(line => line.trim());
  if (first >= 0 && lines[first].trim() === "# " + title.trim()) lines.splice(first, 1);
  let skip = false;
  for (const line of lines) {
    if (line.startsWith("## ")) skip = internalHeadings.some((heading) => line.includes(heading));
    if (skip) continue;
    if (internalLines.some((marker) => line.includes(marker))) continue;
    output.push(line);
  }
  return output.join("\n").trim() || "报告内容为空。";
}

export default async function ReportDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const report = await getReport(id);
  if (!report) {
    return (
      <section className="asset-page">
        <AssetHeader title="报告详情"><Link className="asset-button" href="/reports">返回报告中心</Link></AssetHeader>
        <div className="asset-surface"><AssetEmpty icon="reports" title="暂时无法读取报告">请返回报告中心选择报告。</AssetEmpty></div>
      </section>
    );
  }

  const audit = await getReportAudit(report.id);
  const search = audit?.search || {};
  const totals = audit?.totals || {};
  const harness = audit?.harness || {};
  const sourceMaterials = Array.isArray(audit?.source_materials) ? audit.source_materials : [];
  const agents = Array.isArray(audit?.agents) ? audit.agents : [];
  const isV2McpReport = Boolean(report.v2_mcp);
  const qualityGate = harness.quality_gate;
  const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

  return (
    <div className="report-detail-page mv-report-detail">
      <div className="page-heading report-detail-heading">
        <div>
          <h1 className="page-title">{report.title}</h1>
          <p className="page-subtitle report-detail-subtitle">
            生成于 {formatBeijingTime(report.created_at)}（北京时间）
          </p>
        </div>
        <div className="heading-actions report-detail-actions">
          <a className="btn" href={`${apiBase}${isV2McpReport ? `/api/v2/reports/${report.id}/pdf` : `/reports/${report.id}/pdf`}`} target="_blank" rel="noreferrer">下载分析 PDF</a>
          {isV2McpReport && <>
            <a className="btn secondary" href={`${apiBase}/api/v2/reports/${report.id}/html`} target="_blank" rel="noreferrer">查看 HTML</a>
            {report.content_id && String(report.content_id).startsWith("run_") ? <Link className="btn secondary" href={`/tasks/${report.content_id}`}>查看运行轨迹</Link> : null}
          </>}
          <Link className="btn secondary" href="/reports">返回报告中心</Link>
        </div>
      </div>

      <article className="report report-rich report-detail-body" dangerouslySetInnerHTML={{ __html: renderReportMarkdown(managementMarkdown(report.markdown || "报告内容为空。", report.title)) }} />

      <details className="asset-panel mv-audit">
        <summary>审计记录</summary>
        {audit ? <section className="report-audit-card">
          <div className="panel-title">
            <div>
              <h2>执行摘要</h2>
            </div>
            <span className={qualityGate === true ? "status-pill ok" : "status-pill warn"}>{qualityGate === true ? "质量门禁通过" : qualityGate === false ? "质量门禁未通过" : "质量门禁未运行"}</span>
          </div>
          <div className="metric-grid">
            <div className="metric-card"><span>来源材料</span><strong>{value(search.collected_source_count ?? sourceMaterials.length, "0")}</strong></div>
            <div className="metric-card"><span>模型调用</span><strong>{value(totals.model_call_count, "0")}</strong></div>
            <div className="metric-card"><span>Agent turns</span><strong>{value(totals.turn_count, "0")}</strong></div>
            <div className="metric-card"><span>Token</span><strong>{totals.token_usage ? value(totals.token_usage.total_tokens) : "供应商未返回"}</strong></div>
            <div className="metric-card"><span>人工复核</span><strong>{harness.human_review_required ? "需要" : "未标记"}</strong></div>
          </div>
          <div className="audit-grid">
            <div>
              <h3>检索与数据边界</h3>
              <p>成功供应商：{value(search.providers_succeeded, "无")}</p>
              <p>跨源合并：{value(search.duplicate_merged_count, "0")} 条</p>
              <p>数据缺口：{value(search.data_gaps, "无")}</p>
            </div>
            <div>
              <h3>Harness 路由</h3>
              <p>选中：{value(harness.selected_agents, "未记录")}</p>
              <p>跳过：{value(harness.skipped_agents, "无")}</p>
              <p>核查专家：{value(harness.selected_specialists, "无")}（跳过 {value(harness.skipped_specialists, "0")}）</p>
            </div>
          </div>
          {sourceMaterials.length ? (
            <div className="audit-sources">
              <h3>实际来源</h3>
              <ul>{sourceMaterials.slice(0, 12).map((item: any) => <li key={`${item.url}-${item.title}`}><a href={item.url} target="_blank" rel="noreferrer">{item.title || item.url}</a></li>)}</ul>
            </div>
          ) : null}
          {agents.length ? (
            <div className="audit-agents">
              <h3>Agent 调用摘要</h3>
              <table><thead><tr><th>Agent</th><th>状态</th><th>耗时</th><th>Token</th></tr></thead><tbody>{agents.slice(0, 20).map((agent: any, index: number) => <tr key={`${agent.agent}-${index}`}><td>{agent.agent || agent.role || "Agent"}</td><td>{agent.status || "未记录"}</td><td>{agent.elapsed_ms ?? "未记录"} ms</td><td>{agent.token_usage?.total_tokens ?? "未返回"}</td></tr>)}</tbody></table>
            </div>
          ) : null}
        </section> : <p className="muted">当前报告无可读取的审计摘要。</p>}
        {!isV2McpReport && <div className="asset-actions">
          <a className="asset-button" href={`${apiBase}/reports/${report.id}/audit.pdf`} target="_blank" rel="noreferrer">下载审计 PDF</a>
          <a className="asset-button" href={`${apiBase}/reports/${report.id}/audit`} target="_blank" rel="noreferrer">查看审计 Markdown</a>
        </div>}
      </details>
    </div>
  );
}
