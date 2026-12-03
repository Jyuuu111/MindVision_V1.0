import Link from "next/link";
import { AssetEmpty, AssetHeader, AssetStatus } from "../../../components/AssetPage";
import { PlatformBadge } from "../../../components/Tags";
import { getContent } from "../../../lib/api";
import { formatBeijingTime } from "../../../lib/ui-page-data";

export default async function ContentDetailPage({params}: {params: Promise<{id: string}>}) {
  const { id } = await params;
  const item = await getContent(id);
  const back = <Link className="asset-button" href="/contents">返回来源材料</Link>;
  if (!item) return <section className="asset-page"><AssetHeader title="材料详情">{back}</AssetHeader><div className="asset-surface"><AssetEmpty icon="material" title="未能读取这条材料">材料可能已移除，或服务暂不可用。</AssetEmpty></div></section>;
  const source = /^https?:\/\//i.test(item.source_url || "") ? item.source_url : undefined;
  return <section className="asset-page"><AssetHeader title={item.title || "材料详情"}>{back}</AssetHeader>
    <div className="asset-detail-layout"><article className="asset-panel"><h2>正文</h2><div className="asset-text">{item.text || "暂无正文"}</div></article>
      <aside className="asset-panel"><h2>材料信息</h2><dl className="asset-dl">
        <div><dt>来源平台</dt><dd><PlatformBadge platform={item.platform}/></dd></div>
        <div><dt>作者</dt><dd>{item.author_name || "未注明"}</dd></div><div><dt>分析状态</dt><dd><AssetStatus state={item.risk_status}/></dd></div>
        {item.publish_time && <div><dt>发布时间</dt><dd>{formatBeijingTime(item.publish_time)}</dd></div>}
        <div><dt>采集时间</dt><dd>{formatBeijingTime(item.crawl_time)}</dd></div><div><dt>记录编号</dt><dd>{item.id}</dd></div>
        {source && <div><dt>来源链接</dt><dd><a href={source} target="_blank" rel="noreferrer">打开原文 ↗</a></dd></div>}
      </dl>{Object.keys(item.extra_metadata || {}).length > 0 && <details className="asset-disclosure"><summary>查看附加元数据</summary><pre>{JSON.stringify(item.extra_metadata, null, 2)}</pre></details>}</aside>
    </div></section>;
}
