import Link from "next/link";
import { AssetEmpty, AssetHeader } from "../../../components/AssetPage";
import { RiskLevelTag } from "../../../components/Tags";
import { getRisk } from "../../../lib/api";
import { formatBeijingTime } from "../../../lib/ui-page-data";

export default async function RiskDetailPage({params}: {params: Promise<{id: string}>}) {
  const { id } = await params;
  const risk = await getRisk(id);
  const back = <Link className="asset-button" href="/risks">返回风险记录</Link>;
  if (!risk) return <div className="asset-page"><AssetHeader title="风险详情">{back}</AssetHeader><div className="asset-surface"><AssetEmpty icon="risks" title="未能读取这条风险记录">记录可能已移除，或服务暂不可用。</AssetEmpty></div></div>;
  return <section className="asset-page"><AssetHeader title={risk.risk_types?.length ? risk.risk_types.join("、") : "风险详情"}>{back}</AssetHeader>
    <div className="asset-detail-layout"><div className="asset-stack"><article className="asset-panel"><h2>研判依据</h2>{risk.evidence?.length ?
      <ol className="asset-evidence">{risk.evidence.map((item: any, idx: number) => <li key={idx}>{item.reason && <strong>{item.reason}</strong>}{item.snippet && <blockquote>{item.snippet}</blockquote>}</li>)}</ol> : <p>暂无证据明细。</p>}</article>
      <article className="asset-panel"><h2>处置建议</h2><p>{risk.suggested_action || "暂无处置建议。"}</p>{risk.model_explanation && <p>{risk.model_explanation}</p>}</article></div>
      <aside className="asset-panel"><h2>研判信息</h2><dl className="asset-dl"><div><dt>风险等级</dt><dd><RiskLevelTag level={risk.risk_level}/></dd></div>
        <div><dt>风险分</dt><dd>{risk.risk_score ?? "—"}</dd></div><div><dt>置信度</dt><dd>{risk.confidence ?? "—"}</dd></div><div><dt>分析时间</dt><dd>{formatBeijingTime(risk.created_at)}</dd></div>
        {risk.content_id && <div><dt>关联材料</dt><dd><Link href={`/contents/${encodeURIComponent(risk.content_id)}`}>查看来源材料</Link></dd></div>}</dl></aside>
    </div></section>;
}
