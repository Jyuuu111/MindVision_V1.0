"use client";

import Image from "next/image";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import type { FormEvent, ReactNode } from "react";
import { useEffect, useRef, useState } from "react";
import { getRuntimeSummary } from "../lib/api";
import { ConsoleIcon, type ConsoleIconName } from "./ConsoleIcon";

type Destination = { href: string; label: string; icon: ConsoleIconName; detail?: string };
const groups: { label: string; items: Destination[] }[] = [
  { label: "工作台", items: [
    { href: "/", label: "智能体对话", icon: "chat" },
    { href: "/launch", label: "手动分析", icon: "launch" },
    { href: "/dashboard", label: "全域总览", icon: "dashboard" },
  ] },
  { label: "任务与成员", items: [
    { href: "/tasks", label: "任务中心", icon: "tasks", detail: "执行详情" },
    { href: "/agents", label: "智能体中心", icon: "agents" },
    { href: "/crawl/tasks", label: "采集任务", icon: "collect" },
  ] },
  { label: "数据与成果", items: [
    { href: "/contents", label: "来源材料", icon: "material", detail: "材料详情" },
    { href: "/risks", label: "风险记录", icon: "risks", detail: "风险详情" },
    { href: "/reports", label: "报告中心", icon: "reports", detail: "报告详情" },
    { href: "/knowledge", label: "知识库", icon: "knowledge" },
    ...(process.env.NEXT_PUBLIC_ENABLE_ANNOTATIONS === "false" ? [] : [{ href: "/annotations", label: "人工标注", icon: "annotate" as const }]),
  ] },
];
const settings: Destination = { href: "/settings", label: "系统设置", icon: "settings" };

function matches(path: string, href: string) {
  return path === href || (href !== "/" && path.startsWith(href + "/"));
}

export function Shell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const loginPage = pathname === "/login";
  const [authorized, setAuthorized] = useState(false);
  const [compact, setCompact] = useState(false);
  const [name, setName] = useState("");
  const [search, setSearch] = useState("");
  const [highRisk, setHighRisk] = useState(0);
  const searchInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (loginPage) { setAuthorized(false); return; }
    if (!localStorage.getItem("mindvision_token")) {
      setAuthorized(false);
      router.replace("/login");
      return;
    }
    setCompact(localStorage.getItem("mv_nav_compact") === "yes");
    try {
      const account = JSON.parse(localStorage.getItem("mindvision_user") || "{}");
      setName(String(account?.display_name || account?.username || ""));
    } catch { setName(""); }
    setAuthorized(true);
  }, [loginPage, router]);

  useEffect(() => {
    if (!authorized || loginPage) return;
    let current = true;
    async function refresh() {
      try {
        const summary = await getRuntimeSummary();
        if (current) setHighRisk(Number(summary.high_risk_total || 0));
      } catch { if (current) setHighRisk(0); }
    }
    void refresh();
    const timer = window.setInterval(refresh, 120000);
    function focusSearch(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        searchInput.current?.focus();
        searchInput.current?.select();
      }
    }
    window.addEventListener("keydown", focusSearch);
    return () => { current = false; window.clearInterval(timer); window.removeEventListener("keydown", focusSearch); };
  }, [authorized, loginPage]);

  if (loginPage) return <>{children}</>;
  if (!authorized) return <main className="mv-auth-loading" role="status">正在验证登录状态…</main>;

  const group = groups.find(g => g.items.some(item => matches(pathname, item.href)));
  const destination = group?.items.find(item => matches(pathname, item.href)) || (matches(pathname, settings.href) ? settings : undefined);
  const detail = destination && pathname !== destination.href ? destination.detail : undefined;

  function toggleNav() {
    localStorage.setItem("mv_nav_compact", compact ? "no" : "yes");
    setCompact(!compact);
  }

  function logout() {
    localStorage.removeItem("mindvision_token");
    localStorage.removeItem("mindvision_user");
    setAuthorized(false);
    setSearch("");
    setHighRisk(0);
    router.replace("/login");
  }

  function searchMaterials(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const query = search.trim();
    if (query) router.push("/contents?query=" + encodeURIComponent(query));
  }

  const navLink = (d: Destination) => <Link key={d.href} href={d.href} className="mv-navlink" aria-label={d.label} aria-current={matches(pathname,d.href) ? "page" : undefined} title={compact ? d.label : undefined}>
    <ConsoleIcon name={d.icon}/><span className="mv-navtext">{d.label}</span>
  </Link>;

  return <div className="mv-shell" data-compact={compact}>
    <a className="mv-skip" href="#mv-main-content">跳至页面内容</a>
    <aside className="mv-sidebar" id="workspace-navigation">
      <Link className="mv-wordmark" href="/" aria-label="知澜智析首页" title={compact ? "知澜智析" : undefined}>
        <Image src="/mindvision-mark.svg" alt="" width={36} height={36} priority/>
        <span className="mv-navtext"><strong>知澜智析</strong><small>MindVision</small></span>
      </Link>
      <nav className="mv-nav" aria-label="主导航">{groups.map(g =>
        <div className="mv-navgroup" key={g.label}><div className="mv-groupname">{g.label}</div>{g.items.map(navLink)}</div>
      )}</nav>
      <div className="mv-sidebar-foot">
        {navLink(settings)}
        <div className="mv-account">
          <span className="mv-avatar" title={name || "当前账号"}><ConsoleIcon name="user" size={17}/></span>
          <span className="mv-account-name" title={name}>{name || "当前账号"}</span>
          <button className="mv-logout" type="button" title="退出登录" aria-label="退出登录" onClick={logout}><ConsoleIcon name="exit" size={17}/></button>
        </div>
      </div>
    </aside>
    <div className="mv-main">
      <header className="mv-bar">
        <button type="button" className="mv-bar-icon" onClick={toggleNav} title={compact ? "展开导航" : "收起导航"} aria-label={compact ? "展开导航" : "收起导航"} aria-expanded={!compact} aria-controls="workspace-navigation"><ConsoleIcon name="panel"/></button>
        <div className="mv-breadcrumb" aria-label="当前位置"><span>{group?.label || (destination ? "平台管理" : "工作台")}</span><ConsoleIcon name="right" size={13}/>
          {destination && detail ? <><Link href={destination.href}>{destination.label}</Link><ConsoleIcon name="right" size={13}/><strong>{detail}</strong></> : <strong>{destination?.label || "页面"}</strong>}
        </div>
        <form className="mv-search" role="search" onSubmit={searchMaterials}>
          <button type="submit" title="搜索来源材料" aria-label="搜索来源材料"><ConsoleIcon name="search" size={16}/></button>
          <input ref={searchInput} aria-label="搜索来源材料" placeholder="搜索来源材料" value={search} onChange={e => setSearch(e.target.value)}/>
          <kbd aria-hidden="true">Ctrl K</kbd>
        </form>
        <Link href="/risks" className="mv-bar-icon mv-alert" title={highRisk ? "高风险记录 " + highRisk + " 条" : "查看风险记录"} aria-label={highRisk ? "高风险记录 " + highRisk + " 条" : "查看风险记录"}>
          <ConsoleIcon name="bell"/>{highRisk > 0 && <i aria-hidden="true"/>}
        </Link>
      </header>
      <main id="mv-main-content" tabIndex={-1} className="mv-content">{children}</main>
    </div>
  </div>;
}
