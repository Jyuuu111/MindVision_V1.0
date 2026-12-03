const platforms: Record<string, string> = {
  wb: "微博", weibo: "微博", xhs: "小红书", dy: "抖音", bili: "哔哩哔哩", bilibili: "哔哩哔哩",
  zhihu: "知乎", zh: "知乎", tieba: "百度贴吧", ks: "快手", multi: "多平台", manual: "手动导入",
};
const levels: Record<string, string> = { high: "高风险", medium: "中风险", low: "低风险", critical: "极高风险", unknown: "待判断" };

export function RiskLevelTag({ level }: { level: string }) {
  const key = String(level || "unknown").toLowerCase();
  return <span className={`tag asset-level ${Object.hasOwn(levels, key) ? key : ""}`}>{levels[key] || level}</span>;
}

export function PlatformBadge({ platform }: { platform: string }) {
  return <span className="tag asset-platform">{platforms[String(platform).toLowerCase()] || platform || "未注明"}</span>;
}
