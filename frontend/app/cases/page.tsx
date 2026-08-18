"use client";

import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";
import { apiRequest, TestCase } from "../../lib/api";

export default function CasesPage() {
  const [projectId, setProjectId] = useState(""); const [environmentId, setEnvironmentId] = useState(""); const [caseName, setCaseName] = useState("健康检查"); const [caseData, setCaseData] = useState<TestCase | null>(null); const [busy, setBusy] = useState(false); const [useV2, setUseV2] = useState(false); const [secretName, setSecretName] = useState("api_token"); const [message, setMessage] = useState("定义一条声明式 API 用例。");
  useEffect(() => { const params = new URLSearchParams(window.location.search); setProjectId(params.get("project_id") ?? ""); setEnvironmentId(params.get("environment_id") ?? ""); }, []);

  async function createCase(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!projectId) return; setBusy(true);
    try { const payload = useV2 ? { method: "POST", url: "/echo", headers: { "x-fixture-token": `{{secret.${secretName}}}` }, body: { value: `{{secret.${secretName}}}` }, assertions: [{ type: "status_code", expected: 200 }] } : { method: "GET", url: "/health", assertions: [{ type: "status_code", expected: 200 }] }; const created = await apiRequest<TestCase>(`/api/v1/projects/${projectId}/test-cases`, { method: "POST", body: JSON.stringify({ name: caseName, schema_version: useV2 ? "api-case-v2" : "api-case-v1", payload }) }); setCaseData(created); setMessage(`${useV2 ? "用例 v2（含安全凭证引用）" : "用例 v1"} 已保存，可以提交运行任务。`); }
    catch (error) { setMessage(error instanceof Error ? error.message : "用例创建失败"); }
    finally { setBusy(false); }
  }

  return <main className="shell"><nav className="topbar"><Link className="brand" href="/">TESTOPS / N1</Link><span className="nav-current">API 用例与版本</span></nav>
    <section className="page-heading"><p className="eyebrow">Declarative API cases</p><h1>用例版本，保持简单而可审计。</h1><p className="lede">每次运行都绑定一个不可变版本，Worker 只执行平台支持的声明式协议。</p></section>
    {!projectId ? <div className="empty-state"><h2>缺少项目上下文</h2><p>请从项目与环境页面进入。</p><Link className="button-link" href="/">返回项目页</Link></div> : <section className="grid two-col"><article className="card"><div className="step">CASE / NEW</div><h2>创建 API 用例</h2><form onSubmit={createCase}><label htmlFor="case-name">用例名称</label><input id="case-name" value={caseName} onChange={(event) => setCaseName(event.target.value)} required /><label className="checkbox-row"><input type="checkbox" checked={useV2} onChange={(event) => setUseV2(event.target.checked)} />使用 api-case-v2 安全凭证引用</label>{useV2 && <><label htmlFor="case-secret-name">安全凭证名</label><input id="case-secret-name" value={secretName} onChange={(event) => setSecretName(event.target.value)} required /><div className="code-block">POST /echo{"\n"}Header: x-fixture-token = {`{{secret.${secretName}}}`}{"\n"}Body: value = {`{{secret.${secretName}}}`}</div></>} {!useV2 && <div className="code-block">GET /health{"\n"}断言：status_code = 200</div>}<button type="submit" disabled={busy || (useV2 && !secretName)}>{busy ? "保存中…" : `保存用例 ${useV2 ? "v2" : "v1"}`}</button></form></article><article className="card"><div className="step">CASE / VERSION</div><h2>当前版本</h2>{caseData ? <><div className="case-title"><span className="version-badge">v{caseData.versions[0].version}</span><strong>{caseData.name}</strong></div><dl className="details"><dt>Schema</dt><dd>{caseData.versions[0].schema_version}</dd><dt>Version ID</dt><dd className="mono">{caseData.versions[0].id}</dd><dt>Environment ID</dt><dd className="mono">{environmentId}</dd></dl><Link className="button-link" href={`/runs?project_id=${projectId}&environment_id=${environmentId}&version_id=${caseData.versions[0].id}`}>进入运行报告 →</Link></> : <div className="empty-state compact"><p>保存用例后，这里会显示版本和运行入口。</p></div>}</article></section>}
    <p className="status" role="status">{message}</p>
  </main>;
}
