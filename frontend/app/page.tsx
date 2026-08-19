"use client";

import Link from "next/link";
import { FormEvent, useState } from "react";
import { apiRequest, Environment, EnvironmentSecret, EnvironmentVariable, Project } from "../lib/api";

export default function ProjectPage() {
  const [projectName, setProjectName] = useState("Demo Project");
  const [baseUrl, setBaseUrl] = useState("http://fixture:8010");
  const [project, setProject] = useState<Project | null>(null);
  const [environment, setEnvironment] = useState<Environment | null>(null);
  const [variables, setVariables] = useState<EnvironmentVariable[]>([]);
  const [secrets, setSecrets] = useState<EnvironmentSecret[]>([]);
  const [variableName, setVariableName] = useState("tenant");
  const [variableValue, setVariableValue] = useState("acme");
  const [secretName, setSecretName] = useState("api_token");
  const [secretValue, setSecretValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("先创建项目，再配置一个测试环境。");

  async function createProject(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true);
    try { const created = await apiRequest<Project>("/api/v1/projects", { method: "POST", body: JSON.stringify({ name: projectName }) }); setProject(created); setMessage("项目已创建，请继续创建环境。"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "项目创建失败"); }
    finally { setBusy(false); }
  }

  async function createEnvironment(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!project) return; setBusy(true);
    try { const created = await apiRequest<Environment>(`/api/v1/projects/${project.id}/environments`, { method: "POST", body: JSON.stringify({ name: "Fixture 环境", base_url: baseUrl }) }); setEnvironment(created); await loadEnvironmentConfig(created.id); setMessage("环境已就绪，可以配置变量或安全凭证。"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "环境创建失败"); }
    finally { setBusy(false); }
  }

  async function loadEnvironmentConfig(environmentId: string) {
    const [plain, configured] = await Promise.all([
      apiRequest<EnvironmentVariable[]>(`/api/v1/environments/${environmentId}/variables`),
      apiRequest<EnvironmentSecret[]>(`/api/v1/environments/${environmentId}/secrets`),
    ]);
    setVariables(plain); setSecrets(configured);
  }

  async function saveVariable(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!environment) return; setBusy(true);
    try { await apiRequest<EnvironmentVariable>(`/api/v1/environments/${environment.id}/variables/${encodeURIComponent(variableName)}`, { method: "PUT", body: JSON.stringify({ value: variableValue }) }); await loadEnvironmentConfig(environment.id); setMessage("普通变量已保存。测试人员只能使用，不能修改。"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "普通变量保存失败"); }
    finally { setBusy(false); }
  }

  async function saveSecret(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); if (!environment || !secretValue) return; setBusy(true);
    try { await apiRequest<EnvironmentSecret>(`/api/v1/environments/${environment.id}/secrets/${encodeURIComponent(secretName)}`, { method: "PUT", body: JSON.stringify({ value: secretValue }) }); setSecretValue(""); await loadEnvironmentConfig(environment.id); setMessage("安全凭证已保存；明文不会回显，也不会写入报告。"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "安全凭证保存失败"); }
    finally { setBusy(false); }
  }

  return <main className="shell">
    <nav className="topbar"><span className="brand">TESTOPS / N1</span><span className="nav-current">项目与环境</span></nav>
    <section className="hero"><p className="eyebrow">Independent enterprise platform</p><h1>把一次 API 测试，变成可追溯的质量证据。</h1><p className="lede">从项目、环境到隔离 Worker、MinIO 报告，沿着一条清晰的执行链路验证系统。</p></section>
    <section className="grid two-col">
      <article className="card"><div className="step">01 / PROJECT</div><h2>创建项目</h2><p className="muted">项目是环境、用例、运行和证据的隔离边界。</p><form onSubmit={createProject}><label htmlFor="project-name">项目名称</label><input id="project-name" value={projectName} onChange={(event) => setProjectName(event.target.value)} required /><button type="submit" disabled={busy}>{busy ? "处理中…" : "创建项目"}</button></form>{project && <div className="success-box"><strong>{project.name}</strong><span>项目 ID：{project.id}</span></div>}</article>
      <article className={`card ${project ? "" : "muted-card"}`}><div className="step">02 / ENVIRONMENT</div><h2>配置环境</h2><p className="muted">PoC 默认使用 Compose 内部 Fixture API，不连接真实客户系统。</p><form onSubmit={createEnvironment}><label htmlFor="base-url">目标 Base URL</label><input id="base-url" value={baseUrl} onChange={(event) => setBaseUrl(event.target.value)} disabled={!project} required /><button type="submit" disabled={!project || busy}>{busy ? "处理中…" : "创建环境"}</button></form>{environment && <div className="success-box"><strong>{environment.name}</strong><span>{environment.base_url}</span></div>}</article>
    </section>
    <p className="status" role="status">{message}</p>
    {project && environment && <>
      <section className="grid two-col">
        <article className="card"><div className="step">03 / VARIABLES</div><h2>环境变量</h2><p className="muted">普通变量可用于 v2 用例的 Header、Query 和 JSON 标量。</p><form onSubmit={saveVariable}><label htmlFor="variable-name">变量名</label><input id="variable-name" value={variableName} onChange={(event) => setVariableName(event.target.value)} required /><label htmlFor="variable-value">变量值</label><input id="variable-value" value={variableValue} onChange={(event) => setVariableValue(event.target.value)} required /><button type="submit" disabled={busy}>{busy ? "保存中…" : "保存变量"}</button></form><div className="config-list">{variables.map((item) => <span key={item.name}><strong>{item.name}</strong><small>{item.value}</small></span>)}</div></article>
        <article className="card"><div className="step">04 / SECRETS</div><h2>安全凭证</h2><p className="muted">只显示名称和配置状态，保存后输入框立即清空。</p><form onSubmit={saveSecret}><label htmlFor="secret-name">凭证名</label><input id="secret-name" value={secretName} onChange={(event) => setSecretName(event.target.value)} required /><label htmlFor="secret-value">凭证值</label><input id="secret-value" type="password" value={secretValue} onChange={(event) => setSecretValue(event.target.value)} required /><button type="submit" disabled={busy || !secretValue}>{busy ? "保存中…" : "保存安全凭证"}</button></form><div className="config-list">{secrets.map((item) => <span key={item.name}><strong>{item.name}</strong><small>已配置 · 明文不可读取</small></span>)}</div></article>
      </section>
      <section className="next-panel"><div><span className="step">NEXT</span><h2>开始定义 API 用例</h2><p className="muted">可以创建 v1 健康检查，也可以创建引用普通变量/安全凭证的 api-case-v2。</p></div><Link className="button-link" href={`/cases?project_id=${project.id}&environment_id=${environment.id}`}>进入 API 用例 →</Link></section>
      <section className="next-panel"><div><span className="step">N6 / OPERATIONS</span><h2>查看运行诊断</h2><p className="muted">管理员可以按项目查看 Worker、队列、错误码和最近失败。</p></div><Link className="button-link" href={`/diagnostics?project_id=${project.id}`}>进入运行诊断 →</Link></section>
    </>}
  </main>;
}
