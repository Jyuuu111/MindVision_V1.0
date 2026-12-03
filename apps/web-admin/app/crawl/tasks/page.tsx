"use client";

import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";
import { AssetEmpty, AssetHeader, AssetStatus } from "../../../components/AssetPage";
import { PlatformBadge } from "../../../components/Tags";
import { getTasks, postJson } from "../../../lib/api";
import { formatBeijingTime } from "../../../lib/ui-page-data";

const modes = {keyword: "关键词检索", url: "按链接采集", manual: "手动导入"} as const;
type Mode = keyof typeof modes;
type Task = {id: string; platform: string; source_type: Mode; keyword?: string; url?: string; created_at?: string; status: string; total_items?: number};

export default function CrawlTasksPage() {
  const [mode, setMode] = useState<Mode>("manual");
  const [tasks, setTasks] = useState<Task[]>([]);
  const [pending, setPending] = useState(false);
  const [reading, setReading] = useState(true);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [readError, setReadError] = useState(false);

  async function refresh() {
    setReading(true);
    try {
      const records = await getTasks();
      setReadError(!records);
      if (records) setTasks(records.items);
    }
    finally { setReading(false); }
  }
  useEffect(() => { void refresh(); }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const payload = Object.fromEntries(new FormData(form).entries());
    setPending(true);
    setError("");
    setFeedback("");
    try {
      await postJson("/crawl/tasks", payload, true);
      form.reset();
      setFeedback(mode === "manual" ? "原文已导入来源材料。" : "任务已进入采集队列。");
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建任务失败，请重试。");
    } finally { setPending(false); }
  }
  return <section className="asset-page"><AssetHeader title="采集任务"><Link className="asset-button" href="/contents">查看来源材料</Link></AssetHeader>
    <section className="asset-panel"><header className="asset-section-title"><h2>新建采集</h2></header>
      <fieldset className="asset-segment" disabled={pending}><legend className="asset-sr-only">采集方式</legend>
        {(Object.keys(modes) as Mode[]).map(key => <label key={key}><input type="radio" name="crawl-mode" checked={key === mode} onChange={() => {setMode(key); setFeedback(""); setError("");}}/><span>{modes[key]}</span></label>)}</fieldset>
      <form key={mode} className="asset-crawl-form" onSubmit={submit}><input type="hidden" name="source_type" value={mode}/>
        <label className="asset-field">来源平台<input name="platform" defaultValue={mode === "manual" ? "manual" : "multi"} list="crawl-platforms" maxLength={64} required/></label>
        <datalist id="crawl-platforms"><option value="multi">多平台</option><option value="wb">微博</option><option value="xhs">小红书</option><option value="manual">手动导入</option></datalist>
        {mode === "keyword" && <label className="asset-field">关键词<input name="keyword" required placeholder="输入事件名称或关键词"/></label>}
        {mode === "url" && <label className="asset-field">来源链接<input name="url" type="url" required placeholder="粘贴原帖或文章链接"/></label>}
        {mode === "manual" && <><label className="asset-field">材料标题<input name="title" placeholder="可选"/></label><label className="asset-field full">正文<textarea name="text" rows={4} required placeholder="粘贴待分析的材料正文"/></label></>}
        <div className="asset-form-foot"><button className="asset-button primary" disabled={pending}>{pending ? "提交中…" : mode === "manual" ? "导入材料" : "创建采集任务"}</button>
          {mode !== "manual" && <small>此方式需要独立采集服务。也可前往 <Link href="/launch">手动分析</Link> 使用联网检索。</small>}</div>
      </form>
      {error && <p className="asset-feedback error" role="alert">{error}</p>}{feedback && <p className="asset-feedback" role="status">{feedback}</p>}
    </section>
    <section className="asset-surface"><header className="asset-bar"><h2>采集记录</h2><button className="asset-button" disabled={reading} onClick={refresh}>{reading ? "读取中…" : "刷新"}</button></header>
      {readError && <p className="asset-feedback error" role="alert">暂时无法刷新采集记录。</p>}
      {tasks.length ? <div className="asset-table-wrap"><table className="asset-table"><thead><tr><th scope="col">任务</th><th scope="col">采集方式</th><th scope="col">平台</th><th scope="col">状态</th><th scope="col">材料数</th><th scope="col">创建时间（北京）</th></tr></thead>
        <tbody>{tasks.map(task => <tr key={task.id}><td className="asset-lead"><strong>{task.keyword || task.url || modes[task.source_type] || "采集任务"}</strong><p>{task.id}</p></td>
          <td>{modes[task.source_type] || task.source_type}</td><td><PlatformBadge platform={task.platform}/></td><td><AssetStatus state={task.status}/></td><td>{task.total_items ?? "—"}</td><td className="asset-time">{formatBeijingTime(task.created_at)}</td></tr>)}</tbody></table></div>
      : !readError && <AssetEmpty icon="collect" title={reading ? "正在读取采集记录…" : "尚无采集记录"}/>}
    </section></section>;
}
