"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { apiRequest, DiagnosticFailure, DiagnosticsSummary } from "../../lib/api";

export default function DiagnosticsPage() {
  const [projectId, setProjectId] = useState("");
  const [summary, setSummary] = useState<DiagnosticsSummary | null>(null);
  const [failures, setFailures] = useState<DiagnosticFailure[]>([]);
  const [message, setMessage] = useState("加载项目诊断数据…");

  async function load(id: string) {
    try {
      const [nextSummary, nextFailures] = await Promise.all([
        apiRequest<DiagnosticsSummary>(`/api/v1/projects/${id}/diagnostics/summary`),
        apiRequest<DiagnosticFailure[]>(`/api/v1/projects/${id}/diagnostics/failures?limit=20`),
      ]);
      setSummary(nextSummary); setFailures(nextFailures); setMessage("诊断数据已刷新。");
    } catch (error) { setMessage(error instanceof Error ? error.message : "诊断数据读取失败"); }
  }

  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get("project_id") ?? "";
    setProjectId(id); if (id) void load(id); else setMessage("缺少项目上下文。");
  }, []);

  const entries = summary ? Object.entries(summary.runs_by_status) : [];
  return <main className="shell">
    <nav className="topbar"><Link className="brand" href="/">TESTOPS / N6</Link><span className="nav-current">运行诊断</span></nav>
    <section className="page-heading"><p className="eyebrow">Operational diagnostics</p><h1>从失败结果定位到执行现场。</h1><p className="lede">关联项目、Run、Attempt、Worker、错误码和证据数量，帮助管理员判断当前阶段与依赖故障。</p></section>
    {!projectId ? <div className="empty-state"><h2>缺少项目上下文</h2><p>请从项目页进入诊断，或在地址中提供 project_id。</p><Link className="button-link" href="/">返回项目页</Link></div> : <>
      {summary && <section className="grid two-col">
        <article className="card"><div className="step">HEALTH / RUNS</div><h2>Run 状态</h2><div className="config-list">{entries.length ? entries.map(([status, count]) => <span key={status}><strong>{status}</strong><small>{count}</small></span>) : <span><strong>暂无运行</strong><small>0</small></span>}</div><p className="muted">队列深度：{summary.queue_depth < 0 ? "不可用" : summary.queue_depth}</p></article>
        <article className="card"><div className="step">HEALTH / WORKERS</div><h2>Worker 健康</h2><div className="config-list">{Object.entries(summary.workers).map(([status, count]) => <span key={status}><strong>{status}</strong><small>{count}</small></span>)}</div><p className="muted">数据生成：{new Date(summary.generated_at).toLocaleString()}</p></article>
      </section>}
      <section className="card"><div className="step">FAILURES / RECENT</div><h2>最近失败</h2>{failures.length ? <div className="artifact-list">{failures.map((item) => <Link className="artifact" key={item.attempt_id} href={`/runs?run_id=${item.run_id}`}><span><strong>{item.error_code ?? item.status}</strong><small>Run {item.run_id} · Attempt {item.attempt_number} · Worker {item.worker_id ?? "—"}</small></span><span>查看 →</span></Link>)}</div> : <p className="muted">当前项目没有可诊断失败。</p>}</section>
      {summary && <section className="card"><div className="step">ERROR / COUNTS</div><h2>错误码</h2><div className="config-list">{summary.recent_errors.length ? summary.recent_errors.map((item) => <span key={item.error_code}><strong>{item.error_code}</strong><small>{item.count}</small></span>) : <span><strong>暂无错误</strong><small>—</small></span>}</div></section>}
    </>}
    <p className="status" role="status">{message}</p>
  </main>;
}
