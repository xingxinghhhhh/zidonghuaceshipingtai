"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { apiBase, apiRequest, Artifact, Run } from "../../lib/api";

const terminal = new Set(["passed", "failed", "timeout", "cancelled", "infra_error", "evidence_incomplete"]);

export default function RunsPage() {
  const [projectId, setProjectId] = useState(""); const [environmentId, setEnvironmentId] = useState(""); const [versionId, setVersionId] = useState(""); const [run, setRun] = useState<Run | null>(null); const [artifacts, setArtifacts] = useState<Artifact[]>([]); const [log, setLog] = useState(""); const [message, setMessage] = useState("提交任务后，页面会自动刷新状态与证据。"); const [busy, setBusy] = useState(false);
  useEffect(() => { const params = new URLSearchParams(window.location.search); setProjectId(params.get("project_id") ?? ""); setEnvironmentId(params.get("environment_id") ?? ""); setVersionId(params.get("version_id") ?? ""); }, []);
  useEffect(() => { if (!run || terminal.has(run.status)) return; const timer = window.setInterval(async () => { try { const refreshed = await apiRequest<Run>(`/api/v1/runs/${run.id}`); setRun(refreshed); if (terminal.has(refreshed.status)) setMessage(`任务已完成：${refreshed.status}。`); } catch (error) { setMessage(error instanceof Error ? error.message : "状态查询失败"); } }, 1000); return () => window.clearInterval(timer); }, [run]);
  useEffect(() => { if (run && terminal.has(run.status)) void loadArtifacts(run.id); }, [run?.status, run?.id]);

  async function loadArtifacts(runId: string) {
    try { const loaded = await apiRequest<Artifact[]>(`/api/v1/runs/${runId}/artifacts`); setArtifacts(loaded); const logArtifact = loaded.find((item) => item.kind === "execution.log"); if (logArtifact) { const response = await fetch(`${apiBase}/api/v1/artifacts/${logArtifact.id}/download`, { headers: { "x-actor": "local-admin" }, cache: "no-store" }); setLog(await response.text()); } }
    catch (error) { setMessage(error instanceof Error ? error.message : "报告读取失败"); }
  }

  async function startRun() {
    if (!projectId || !environmentId || !versionId) return; setBusy(true);
    try { const created = await apiRequest<Run>(`/api/v1/projects/${projectId}/runs`, { method: "POST", body: JSON.stringify({ environment_id: environmentId, test_case_version_id: versionId, idempotency_key: `web-${Date.now()}`, timeout_seconds: 30 }) }); setRun(created); setArtifacts([]); setLog(""); setMessage("任务已入队，正在等待隔离 Worker。"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "任务提交失败"); }
    finally { setBusy(false); }
  }

  async function mutateRun(action: "cancel" | "retry") { if (!run) return; setBusy(true); try { setRun(await apiRequest<Run>(`/api/v1/runs/${run.id}/${action}`, { method: "POST" })); setMessage(action === "cancel" ? "取消请求已提交。" : "重跑任务已提交。"); } catch (error) { setMessage(error instanceof Error ? error.message : "操作失败"); } finally { setBusy(false); } }
  async function download(artifact: Artifact) { const response = await fetch(`${apiBase}/api/v1/artifacts/${artifact.id}/download`, { headers: { "x-actor": "local-admin" } }); if (!response.ok) { setMessage(`证据下载失败：${response.status}`); return; } const url = URL.createObjectURL(await response.blob()); const anchor = document.createElement("a"); anchor.href = url; anchor.download = artifact.kind; anchor.click(); URL.revokeObjectURL(url); }

  const canCancel = !!run && ["queued", "leased", "running"].includes(run.status);
  const canRetry = !!run && ["failed", "timeout", "infra_error", "cancelled", "evidence_incomplete"].includes(run.status);
  return <main className="shell"><nav className="topbar"><Link className="brand" href="/">TESTOPS / N1</Link><span className="nav-current">运行与报告</span></nav><section className="page-heading"><p className="eyebrow">Execution report</p><h1>让结果和证据在同一个地方收敛。</h1><p className="lede">每次运行都会留下状态、Attempt、四类 Artifact 和可下载日志。</p></section>
    {!versionId ? <div className="empty-state"><h2>缺少用例版本上下文</h2><p>请先创建项目、环境和 API 用例。</p><Link className="button-link" href="/">返回项目页</Link></div> : <><section className="run-launch card"><div><div className="step">RUN / CONTROL</div><h2>API 用例执行</h2><p className="muted">Version <span className="mono">{versionId}</span></p></div><div className="launch-actions"><button onClick={startRun} disabled={busy || (!!run && !terminal.has(run.status))}>{busy ? "处理中…" : "启动一次运行"}</button>{canCancel && <button className="secondary" onClick={() => mutateRun("cancel")} disabled={busy}>取消</button>}{canRetry && <button className="secondary" onClick={() => mutateRun("retry")} disabled={busy}>重跑</button>}</div></section>{run && <section className="grid report-grid"><article className="card report-card"><div className="step">RUN / STATUS</div><div className="status-line"><span className={`status-dot ${run.status}`} /> <strong data-testid="run-status">{run.status}</strong></div><dl className="details"><dt>Run ID</dt><dd className="mono">{run.id}</dd><dt>Attempt</dt><dd>{run.attempts[run.attempts.length - 1]?.attempt_number ?? "—"}</dd><dt>Worker</dt><dd>{run.attempts[run.attempts.length - 1]?.status ?? "queued"}</dd></dl><p className="muted">{terminal.has(run.status) ? "任务已收敛。" : "Worker 正在处理，请稍候…"}</p></article><article className="card"><div className="step">RUN / EVIDENCE</div><h2>证据文件 <span className="count">{artifacts.length}/4</span></h2><div className="artifact-list">{artifacts.map((artifact) => <button className="artifact" key={artifact.id} onClick={() => download(artifact)}><span><strong>{artifact.kind}</strong><small>{artifact.byte_size} bytes · SHA-256 已记录</small></span><span>下载 ↗</span></button>)}</div>{log && <pre className="log-view">{log}</pre>}</article></section>}</>}
    <p className="status" role="status">{message}</p>
  </main>;
}
