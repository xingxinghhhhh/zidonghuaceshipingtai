"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { apiBase, apiRequest, Artifact, PlanRun, Run } from "../../lib/api";

const terminal = new Set(["passed", "failed", "timeout", "cancelled", "infra_error", "evidence_incomplete"]);
const planTerminal = new Set(["passed", "failed", "cancelled"]);

export default function RunsPage() {
  const [projectId, setProjectId] = useState("");
  const [environmentId, setEnvironmentId] = useState("");
  const [versionId, setVersionId] = useState("");
  const [planVersionId, setPlanVersionId] = useState("");
  const [run, setRun] = useState<Run | null>(null);
  const [planRun, setPlanRun] = useState<PlanRun | null>(null);
  const [artifacts, setArtifacts] = useState<Artifact[]>([]);
  const [log, setLog] = useState("");
  const [message, setMessage] = useState("提交任务后，页面会自动刷新状态与证据。");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    setProjectId(params.get("project_id") ?? "");
    setEnvironmentId(params.get("environment_id") ?? "");
    setVersionId(params.get("version_id") ?? "");
    setPlanVersionId(params.get("plan_version_id") ?? "");
    const planRunId = params.get("plan_run_id");
    const runId = params.get("run_id");
    if (planRunId) void loadPlanRun(planRunId);
    if (runId) void loadRun(runId);
  }, []);

  useEffect(() => {
    if (!run || terminal.has(run.status)) return;
    const timer = window.setInterval(async () => {
      try {
        const refreshed = await apiRequest<Run>(`/api/v1/runs/${run.id}`);
        setRun(refreshed);
        if (terminal.has(refreshed.status)) setMessage(`任务已完成：${refreshed.status}。`);
      } catch (error) {
        setMessage(error instanceof Error ? error.message : "状态查询失败");
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [run]);

  useEffect(() => {
    if (!planRun || planTerminal.has(planRun.status)) return;
    const timer = window.setInterval(async () => {
      try {
        const refreshed = await apiRequest<PlanRun>(`/api/v1/plan-runs/${planRun.id}`);
        setPlanRun(refreshed);
        if (planTerminal.has(refreshed.status)) setMessage(`计划已完成：${refreshed.status}。`);
      } catch (error) {
        setMessage(error instanceof Error ? error.message : "计划状态查询失败");
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [planRun]);

  useEffect(() => {
    if (run && terminal.has(run.status)) void loadArtifacts(run.id);
  }, [run?.status, run?.id]);

  async function loadArtifacts(runId: string) {
    try {
      const loaded = await apiRequest<Artifact[]>(`/api/v1/runs/${runId}/artifacts`);
      setArtifacts(loaded);
      const logArtifact = loaded.find((item) => item.kind === "execution.log");
      if (logArtifact) {
        const response = await fetch(`${apiBase}/api/v1/artifacts/${logArtifact.id}/download`, { credentials: "include", cache: "no-store" });
        setLog(await response.text());
      }
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "报告读取失败");
    }
  }

  async function loadPlanRun(planRunId: string) {
    try {
      setPlanRun(await apiRequest<PlanRun>(`/api/v1/plan-runs/${planRunId}`));
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "计划报告读取失败");
    }
  }

  async function loadRun(runId: string) {
    try { setRun(await apiRequest<Run>(`/api/v1/runs/${runId}`)); }
    catch (error) { setMessage(error instanceof Error ? error.message : "Run 报告读取失败"); }
  }

  async function startRun() {
    if (!projectId || !environmentId || !versionId) return;
    setBusy(true);
    try {
      const created = await apiRequest<Run>(`/api/v1/projects/${projectId}/runs`, { method: "POST", body: JSON.stringify({ environment_id: environmentId, test_case_version_id: versionId, idempotency_key: `web-${Date.now()}`, timeout_seconds: 30 }) });
      setRun(created); setArtifacts([]); setLog(""); setMessage("任务已入队，正在等待隔离 Worker。");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "任务提交失败");
    } finally { setBusy(false); }
  }

  async function startPlan() {
    if (!projectId || !environmentId || !planVersionId) return;
    setBusy(true);
    try {
      const created = await apiRequest<PlanRun>(`/api/v1/projects/${projectId}/plan-runs`, { method: "POST", body: JSON.stringify({ environment_id: environmentId, plan_version_id: planVersionId, idempotency_key: `web-plan-${Date.now()}` }) });
      setPlanRun(created); setMessage("计划已提交，正在按固定顺序执行子 Run。");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "计划提交失败");
    } finally { setBusy(false); }
  }

  async function mutateRun(action: "cancel" | "retry") {
    if (!run) return;
    setBusy(true);
    try { setRun(await apiRequest<Run>(`/api/v1/runs/${run.id}/${action}`, { method: "POST" })); setMessage(action === "cancel" ? "取消请求已提交。" : "重跑任务已提交。"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "操作失败"); }
    finally { setBusy(false); }
  }

  async function cancelPlan() {
    if (!planRun) return;
    setBusy(true);
    try { setPlanRun(await apiRequest<PlanRun>(`/api/v1/plan-runs/${planRun.id}/cancel`, { method: "POST" })); setMessage("计划取消请求已提交。"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "计划取消失败"); }
    finally { setBusy(false); }
  }

  async function download(artifact: Artifact) {
    const response = await fetch(`${apiBase}/api/v1/artifacts/${artifact.id}/download`, { credentials: "include" });
    if (!response.ok) { setMessage(`证据下载失败：${response.status}`); return; }
    const url = URL.createObjectURL(await response.blob()); const anchor = document.createElement("a"); anchor.href = url; anchor.download = artifact.kind; anchor.click(); URL.revokeObjectURL(url);
  }

  const canCancel = !!run && ["queued", "leased", "running"].includes(run.status);
  const canRetry = !!run && ["failed", "timeout", "infra_error", "cancelled", "evidence_incomplete"].includes(run.status);
  const canCancelPlan = !!planRun && ["queued", "running"].includes(planRun.status);
  return <main className="shell">
    <nav className="topbar"><Link className="brand" href="/">TESTOPS / N4</Link><span className="nav-current">运行与报告</span></nav>
    <section className="page-heading"><p className="eyebrow">Execution report</p><h1>让结果和证据在同一个地方收敛。</h1><p className="lede">单 Run 保留四类 Artifact，测试计划按固定版本串行聚合子 Run。</p></section>
    {planVersionId && <section className="run-launch card"><div><div className="step">PLAN / CONTROL</div><h2>测试计划执行</h2><p className="muted">Plan Version <span className="mono">{planVersionId}</span></p></div><div className="launch-actions"><button onClick={startPlan} disabled={busy || (!!planRun && !planTerminal.has(planRun.status))}>{busy ? "处理中…" : "启动测试计划"}</button>{canCancelPlan && <button className="secondary" onClick={cancelPlan} disabled={busy}>取消计划</button>}</div></section>}
    {planRun && <section className="card report-card"><div className="step">PLAN / SUMMARY</div><div className="status-line"><span className={`status-dot ${planRun.status}`} /><strong data-testid="plan-run-status">{planRun.status}</strong></div><dl className="details"><dt>Plan Run ID</dt><dd className="mono">{planRun.id}</dd><dt>Plan Version</dt><dd className="mono">{planRun.plan_version_id}</dd><dt>子 Run</dt><dd>{planRun.items.length}</dd></dl><div className="artifact-list">{planRun.items.map((item) => <Link className="artifact" key={item.id} href={item.test_run_id ? `/runs?run_id=${item.test_run_id}` : "#"}><span><strong>#{item.ordinal} · {item.status}</strong><small>Version {item.test_case_version_id} · {item.run?.artifacts?.length ?? 0}/4 artifacts{item.error_code ? ` · ${item.error_code}` : ""}</small></span><span>{item.test_run_id ? "查看子 Run ↗" : "等待"}</span></Link>)}</div></section>}
    {(versionId || run) && <><section className="run-launch card"><div><div className="step">RUN / CONTROL</div><h2>API 用例执行</h2><p className="muted">Version <span className="mono">{versionId || "—"}</span></p></div><div className="launch-actions"><button onClick={startRun} disabled={busy || !versionId || (!!run && !terminal.has(run.status))}>{busy ? "处理中…" : "启动一次运行"}</button>{canCancel && <button className="secondary" onClick={() => mutateRun("cancel")} disabled={busy}>取消</button>}{canRetry && <button className="secondary" onClick={() => mutateRun("retry")} disabled={busy}>重跑</button>}</div></section>{run && <section className="grid report-grid"><article className="card report-card"><div className="step">RUN / STATUS</div><div className="status-line"><span className={`status-dot ${run.status}`} /><strong data-testid="run-status">{run.status}</strong></div><dl className="details"><dt>Run ID</dt><dd className="mono">{run.id}</dd><dt>Attempt</dt><dd>{run.attempts[run.attempts.length - 1]?.attempt_number ?? "—"}</dd><dt>Worker</dt><dd>{run.attempts[run.attempts.length - 1]?.status ?? "queued"}</dd></dl><p className="muted">{terminal.has(run.status) ? "任务已收敛。" : "Worker 正在处理，请稍候…"}</p></article><article className="card"><div className="step">RUN / EVIDENCE</div><h2>证据文件 <span className="count">{artifacts.length}/4</span></h2><div className="artifact-list">{artifacts.map((artifact) => <button className="artifact" key={artifact.id} onClick={() => download(artifact)}><span><strong>{artifact.kind}</strong><small>{artifact.byte_size} bytes · SHA-256 已记录</small></span><span>下载 ↗</span></button>)}</div>{log && <pre className="log-view">{log}</pre>}</article></section>}</>}
    {!versionId && !planVersionId && !planRun && <div className="empty-state"><h2>缺少执行上下文</h2><p>请先从项目/环境和 API 用例页面进入，或提供已发布计划版本。</p><Link className="button-link" href="/">返回项目页</Link></div>}
    <p className="status" role="status">{message}</p>
  </main>;
}
