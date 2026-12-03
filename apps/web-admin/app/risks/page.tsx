import Link from "next/link";
import { AssetEmpty, AssetHeader, AssetPager, assetPageSize, assetPageNumber } from "../../components/AssetPage";
import { ConsoleIcon } from "../../components/ConsoleIcon";
import { RiskLevelTag } from "../../components/Tags";
import { getAssetRecords } from "../../lib/api";
import { formatBeijingTime } from "../../lib/ui-page-data";

export default async function RisksPage({searchParams}: {searchParams: Promise<{page?: string}>}) {
  const page = assetPageNumber((await searchParams).page);
  const data = await getAssetRecords("risks", assetPageSize, (page - 1) * assetPageSize);
  return <section className="asset-page"><AssetHeader title="风险记录"><Link className="asset-button primary" href="/launch"><ConsoleIcon name="launch" size={16}/>发起分析</Link></AssetHeader>
    <div className="asset-surface">{!data ? <AssetEmpty icon="risks" title="暂时无法读取风险记录">请刷新页面重试。</AssetEmpty> : data.items.length ? <div className="asset-table-wrap">
      <table className="asset-table"><thead><tr><th scope="col">风险类型</th><th scope="col">等级</th><th scope="col">风险分</th><th scope="col">置信度</th><th scope="col">分析时间（北京）</th></tr></thead><tbody>
        {data.items.map(r => <tr key={r.id}><td><Link href={`/risks/${encodeURIComponent(r.id)}`}>{(r.risk_types || []).join("、") || "查看风险记录"}</Link></td>
          <td><RiskLevelTag level={r.risk_level}/></td><td>{r.risk_score ?? "—"}</td><td>{r.confidence ?? "—"}</td><td className="asset-time">{formatBeijingTime(r.created_at)}</td></tr>)}</tbody></table></div>
      : <AssetEmpty icon="risks" title={page > 1 ? "本页没有记录" : "尚无风险记录"}>{page === 1 && <Link href="/launch">发起分析</Link>}</AssetEmpty>}
      {data && <AssetPager base="/risks" page={page} total={data.total}/>}
    </div></section>;
}
