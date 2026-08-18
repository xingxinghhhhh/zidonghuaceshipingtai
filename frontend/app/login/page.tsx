"use client";

import { FormEvent, useState } from "react";
import { login } from "../../lib/api";

export default function LoginPage() {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true); setMessage("");
    try { await login(username, password); window.location.href = "/"; }
    catch (error) { setMessage(error instanceof Error ? "用户名或密码错误" : "登录失败"); }
    finally { setBusy(false); }
  }

  return <main className="shell"><section className="page-heading"><p className="eyebrow">Local identity</p><h1>登录 TestOps</h1><p className="lede">使用本地账号进入独立企业自动化测试平台。</p></section><section className="card auth-card"><form onSubmit={submit}><label htmlFor="username">用户名</label><input id="username" value={username} onChange={(event) => setUsername(event.target.value)} autoComplete="username" required /><label htmlFor="password">密码</label><input id="password" type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required /><button type="submit" disabled={busy}>{busy ? "登录中…" : "登录"}</button></form>{message && <p className="status error">{message}</p>}</section></main>;
}
