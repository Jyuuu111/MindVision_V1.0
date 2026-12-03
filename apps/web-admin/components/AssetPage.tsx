import Link from "next/link";
import type { ReactNode } from "react";
import { ConsoleIcon, type ConsoleIconName } from "./ConsoleIcon";
import "../app/assets.css";

export function AssetHeader({title, children}: {title: string; children?: ReactNode}) {
  return <header className="asset-header"><h1>{title}</h1>{children && <div className="asset-actions">{children}</div>}</header>;
}

export function AssetEmpty({icon, title, children}: {icon: ConsoleIconName; title: string; children?: ReactNode}) {
  return <div className="asset-empty"><span className="asset-empty-icon"><ConsoleIcon name={icon} size={23}/></span>
    <strong>{title}</strong>{children && <div>{children}</div>}</div>;
}

const stateLabels: Record<string, string> = {
  pending: "待处理", queued: "已排队", running: "进行中", analyzed: "已分析", completed: "已完成",
  failed: "失败", cancelled: "已取消", indexed: "已索引", indexing: "索引中", uploaded: "已上传",
  pending_review: "待审核", approved: "已批准", ingested: "已入库", knowledge: "知识文档",
};
export function AssetStatus({state}: {state?: string}) {
  if (!state) return <>—</>;
  return <span className="asset-status" data-state={state.toLowerCase()}>{stateLabels[state.toLowerCase()] || state}</span>;
}

export const assetPageSize = 25;
export function assetPageNumber(raw?: string) {
  const page = Number(raw);
  return Number.isSafeInteger(page) && page > 0 ? page : 1;
}

export function AssetPager({base, page, total, query}: {base: string; page: number; total: number; query?: string}) {
  const pages = Math.max(1, Math.ceil(total / assetPageSize));
  if (pages <= 1 && page <= 1) return null;
  function href(n: number) {
    const params = new URLSearchParams({page: String(n)});
    if (query) params.set("query", query);
    return base + "?" + params.toString();
  }
  return <nav aria-label="记录分页" className="asset-pager"><span>共 {total} 条 · 第 {page} 页</span>
    {page > 1 && <Link href={href(Math.min(page - 1, pages))}>上一页</Link>}
    {page < pages && <Link href={href(page + 1)}>下一页</Link>}</nav>;
}
