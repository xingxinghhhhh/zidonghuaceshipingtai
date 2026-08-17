"use client";

import Link from "next/link";
import { FormEvent, useState } from "react";
import { apiRequest, Environment, Project } from "../lib/api";

export default function ProjectPage() {
  const [projectName, setProjectName] = useState("Demo Project");
  const [baseUrl, setBaseUrl] = useState("http://fixture:8010");
  const [project, setProject] = useState<Project | null>(null);
  const [environment, setEnvironment] = useState<Environment | null>(null);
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
    try { const created = await apiRequest<Environment>(`/api/v1/projects/${project.id}/environments`, { method: "POST", body: JSON.stringify({ name: "Fixture 环境", base_url: baseUrl }) }); setEnvironment(created); setMessage("环境已就绪，可以进入 API 用例页面。"); }
    catch (error) { setMessage(error instanceof Error ? error.message : "环境创建失败"); }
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
    {project && environment && <section className="next-panel"><div><span className="step">NEXT</span><h2>开始定义 API 用例</h2><p className="muted">用声明式 JSON 创建第一条健康检查，再提交一次真实隔离任务。</p></div><Link className="button-link" href={`/cases?project_id=${project.id}&environment_id=${environment.id}`}>进入 API 用例 →</Link></section>}
  </main>;
}
