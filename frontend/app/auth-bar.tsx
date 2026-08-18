"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { getMe, logout, User } from "../lib/api";

export default function AuthBar() {
  const [user, setUser] = useState<User | null>(null);
  useEffect(() => { void getMe().then(setUser).catch(() => setUser(null)); }, []);
  async function signOut() { await logout().catch(() => undefined); setUser(null); window.location.href = "/login"; }
  return <div className="auth-bar">{user ? <><span>{user.username} · {user.platform_role ?? "项目成员"}</span><button className="secondary" onClick={signOut}>退出</button></> : <Link href="/login">登录</Link>}</div>;
}
