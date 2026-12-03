"use client";

import { useRouter } from "next/navigation";
import Image from "next/image";
import { FormEvent, useState } from "react";
import { loginAdmin } from "../../lib/api";
import { RoutingCanvas } from "./routing-canvas";
import { ConsoleIcon } from "../../components/ConsoleIcon";
import "./login.css";

export function LoginPanel() {
  const router = useRouter();
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [visible, setVisible] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (loading) return;
    if (!username.trim() || !password) {
      setError("请输入用户名和密码。");
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const result = await loginAdmin(username.trim(), password);
      window.localStorage.setItem("mindvision_token", result.token);
      window.localStorage.setItem("mindvision_user", JSON.stringify(result.user));
      router.push("/");
      router.refresh();
    } catch {
      setError("登录未成功，请检查账号、密码和网络连接后重试。");
    } finally {
      setLoading(false);
    }
  }

  return (
    <main className="mv-auth">
      <div className="mv-auth-frame">
      <section className="mv-auth-hero" aria-labelledby="auth-hero-title">
        <div className="mv-auth-brand">
          <Image src="/mindvision-mark.svg" width={38} height={38} alt="" priority/>
          <strong>知澜智析</strong><span>MindVision</span>
        </div>
        <div className="mv-auth-intro">
          <h1 id="auth-hero-title">多智能体<span>协作工作台</span></h1>
        </div>
        <figure className="mv-auth-diagram">
          <RoutingCanvas/>
          <figcaption><span><ConsoleIcon name="material" size={16}/>汇集材料</span><ConsoleIcon name="right" size={13}/><span><ConsoleIcon name="agents" size={16}/>成员协作</span><ConsoleIcon name="right" size={13}/><span><ConsoleIcon name="reports" size={16}/>复核结论</span></figcaption>
        </figure>
      </section>
      <section className="mv-auth-entry" aria-labelledby="auth-entry-title">
        <div className="mv-auth-form-wrap">
        <div className="mv-auth-lock" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><rect x="5.5" y="10" width="13" height="10.5" rx="2.5"/><path d="M8.5 10V7a3.5 3.5 0 0 1 7 0v3m-3.5 5v2"/></svg>
        </div>
        <h2 id="auth-entry-title">登录工作台</h2>
        <form className="mv-auth-form" onSubmit={onSubmit}>
          <label htmlFor="mv-username">用户账号</label>
            <input
              id="mv-username"
              autoComplete="username" required
              placeholder="请输入账号"
              value={username}
              onChange={(event) => setUsername(event.target.value)}
            />
          <label htmlFor="mv-password">访问密码</label>
          <div className="mv-auth-password">
            <input
              id="mv-password"
              autoComplete="current-password" required
              placeholder="请输入密码"
              type={visible ? "text" : "password"}
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
            <button type="button" aria-label={visible ? "隐藏密码" : "显示密码"} aria-pressed={visible} onClick={() => setVisible(v => !v)}>
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>{visible && <path d="M3 3l18 18"/>}</svg>
            </button>
          </div>
          {error ? <div className="mv-auth-error" role="alert">{error}</div> : null}
          <button className="mv-auth-submit" disabled={loading} aria-busy={loading} type="submit">
            {loading ? "正在登录…" : "登录系统"}<span aria-hidden="true">→</span>
          </button>
        </form>
        </div>
      </section>
      </div>
    </main>
  );
}
