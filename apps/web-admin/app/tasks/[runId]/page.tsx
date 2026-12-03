import Link from "next/link";
import { getV2Run, getWorkflowJob } from "../../../lib/api";
import { RunDetail } from "../../../components/RunDetail";
import { ProfessionalRunDetail } from "../../../components/ProfessionalRunDetail";

const workflowNames: Record<string, string> = {
  verification: "真假研判", sentiment: "舆情分析", multi_agent: "多智能体分析",
};
const statusNames: Record<string, string> = {
  pending: "待处理", queued: "排队中", running: "执行中", completed: "已完成", failed: "执行失败",
};

export default async function TaskRunDetailPage({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = await params;
  if (runId.startsWith("pr_")) return <ProfessionalRunDetail key={runId} id={runId}/>;
  const id = encodeURIComponent(runId);
  const run = await getV2Run(id);
  if (run) return <RunDetail initialRun={run} runId={runId} />;

  const job = await getWorkflowJob(id);
  if (!job) {
    return (
      <section className="run-detail-empty">
        <span className="run-detail-empty__icon">?</span>
        <h1>未能读取这次任务</h1>
        <p>请从任务中心重新打开对应的记录。</p>
        <Link className="btn" href="/tasks">返回任务中心</Link>
      </section>
    );
  }

  return (
    <article className="zh-page execution-legacy">
      <header className="zh-title-row">
        <div>
          <h1>{workflowNames[job.workflow_type] || job.workflow_type || "工作流任务"}</h1>
          <p>任务编号 {job.id}</p>
        </div>
        <div className="zh-title-row__actions">
          <Link className="btn secondary" href="/tasks">返回任务中心</Link>
          {job.report_id && <Link className="btn primary" href={`/reports/${encodeURIComponent(job.report_id)}`}>查看报告</Link>}
        </div>
      </header>
      <section className="zh-card">
        <h2>任务输入</h2>
        <p style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{job.input_value || "未记录输入"}</p>
        <h2>执行记录</h2>
        <p>{statusNames[job.status] || job.status || "未记录状态"}{typeof job.progress === "number" && ` · ${job.progress}%`}</p>
        {job.current_step && <p>执行阶段　{job.current_step}</p>}
        {job.error_message && <p className="error-text" style={{ overflowWrap: "anywhere" }}>错误信息　{job.error_message}</p>}
        {job.content_id && <Link className="text-button" href={`/contents/${encodeURIComponent(job.content_id)}`}>查看关联材料</Link>}
      </section>
    </article>
  );
}
