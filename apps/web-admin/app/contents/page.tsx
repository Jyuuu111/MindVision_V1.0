import Link from "next/link";
import { AssetEmpty, AssetHeader, AssetPager, assetPageNumber, assetPageSize, AssetStatus } from "../../components/AssetPage";
import { ConsoleIcon } from "../../components/ConsoleIcon";
import { PlatformBadge } from "../../components/Tags";
import { getAssetRecords } from "../../lib/api";
import { formatBeijingTime } from "../../lib/ui-page-data";

export default async function ContentsPage({ searchParams }: {searchParams: Promise<{query?: string | string[]; page?: string}>}) {
  const params = await searchParams;
  const query = (Array.isArray(params.query) ? params.query[0] || "" : params.query || "").trim();
  const page = assetPageNumber(params.page);
  const data = await getAssetRecords("contents", assetPageSize, (page - 1) * assetPageSize, query);
  return <section className="asset-page">
    <AssetHeader title="来源材料"><Link href="/crawl/tasks" className="asset-button primary"><ConsoleIcon name="collect" size={16}/>采集材料</Link></AssetHeader>
    <div className="asset-surface">
      <div className="asset-filter"><form action="/contents"><label className="asset-search"><ConsoleIcon name="search" size={17}/>
        <input type="search" name="query" defaultValue={query} aria-label="搜索来源材料" placeholder="搜索标题、正文、作者或平台"/></label>
        <button className="asset-button">搜索</button>{query && <Link href="/contents">清除筛选</Link>}</form>{data && <small>{data.total} 条材料</small>}</div>
      {!data ? <AssetEmpty icon="material" title="暂时无法读取材料">请刷新页面重试。</AssetEmpty> : data.items.length ? <div className="asset-table-wrap"><table className="asset-table"><thead>
        <tr><th scope="col">标题与摘要</th><th scope="col">来源平台</th><th scope="col">作者</th><th scope="col">分析状态</th><th scope="col">采集时间（北京）</th></tr></thead><tbody>
        {data.items.map(item => <tr key={item.id}><td className="asset-lead"><Link href={`/contents/${encodeURIComponent(item.id)}`}>{item.title || "未命名材料"}</Link>{item.text_preview && <p>{item.text_preview}</p>}</td>
          <td><PlatformBadge platform={item.platform}/></td><td>{item.author_name || "—"}</td><td><AssetStatus state={item.risk_status}/></td><td className="asset-time">{formatBeijingTime(item.crawl_time)}</td></tr>)}</tbody></table></div> :
        <AssetEmpty icon={query ? "search" : "material"} title={query ? "没有匹配的材料" : page > 1 ? "本页没有材料" : "尚无来源材料"}>
          {query ? "试试事件名称、作者或更短的关键词。" : page <= 1 && <Link href="/crawl/tasks">创建采集任务</Link>}</AssetEmpty>}
      {data && <AssetPager base="/contents" page={page} total={data.total} query={query}/>}
    </div></section>;
}
