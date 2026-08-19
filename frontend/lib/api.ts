export const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) { super(message); this.status = status; }
}

export async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    credentials: "include",
    headers: { "content-type": "application/json", ...(init.headers ?? {}) },
    cache: "no-store",
  });
  const text = await response.text();
  let body: { detail?: string } | null = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = null; }
  if (!response.ok) {
    if (response.status === 401 && typeof window !== "undefined" && !path.startsWith("/api/v1/auth/")) window.location.href = "/login";
    throw new ApiError(response.status, body?.detail ?? `请求失败（${response.status}）`);
  }
  return body as T;
}

export async function login(username: string, password: string): Promise<User> {
  return apiRequest<User>("/api/v1/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
}
export function startOidcLogin(): void { window.location.href = `${apiBase}/api/v1/auth/oidc/start`; }

export async function logout(): Promise<void> { await apiRequest("/api/v1/auth/logout", { method: "POST" }); }
export async function getMe(): Promise<User> { return apiRequest<User>("/api/v1/auth/me"); }

export type User = { id: string; username: string; platform_role: string | null; active: boolean; created_at: string };
export type Project = { id: string; name: string; owner_actor: string; owner_user_id?: string | null };
export type Environment = { id: string; project_id?: string; name: string; base_url: string; variables?: Record<string, string>; enabled: boolean };
export type EnvironmentVariable = { name: string; value: string; value_type: "plain"; updated_at: string };
export type EnvironmentSecret = { name: string; configured: true; updated_at: string };
export type Version = { id: string; version: number; schema_version: string; payload: Record<string, unknown> };
export type TestCase = { id: string; name: string; versions: Version[] };
export type Artifact = { id: string; kind: string; object_key: string; sha256: string; byte_size: number; content_type: string };
export type Run = { id: string; status: string; attempts: Array<{ id: string; attempt_number: number; status: string; error_code?: string | null }>; artifacts: Artifact[] };
export type PlanRunItem = { id: string; ordinal: number; test_case_version_id: string; status: string; test_run_id: string | null; error_code: string | null; run?: Run | null };
export type PlanRun = { id: string; project_id: string; plan_version_id: string; environment_id: string; status: string; items: PlanRunItem[]; created_at: string; finished_at: string | null };
export type DiagnosticsSummary = { generated_at: string; project_id: string; runs_by_status: Record<string, number>; plan_runs_by_status: Record<string, number>; workers: Record<string, number>; queue_depth: number; recent_errors: Array<{ error_code: string; count: number }> };
export type DiagnosticFailure = { run_id: string; attempt_id: string; attempt_number: number; status: string; error_code: string | null; worker_id: string | null; started_at: string | null; finished_at: string | null };
