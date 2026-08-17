export const apiBase = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export async function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, {
    ...init,
    headers: { "content-type": "application/json", "x-actor": "local-admin", ...(init.headers ?? {}) },
    cache: "no-store",
  });
  const text = await response.text();
  const body = text ? JSON.parse(text) : null;
  if (!response.ok) throw new Error(body?.detail ?? `请求失败（${response.status}）`);
  return body as T;
}

export type Project = { id: string; name: string; owner_actor: string };
export type Environment = { id: string; name: string; base_url: string; enabled: boolean };
export type Version = { id: string; version: number; schema_version: string; payload: Record<string, unknown> };
export type TestCase = { id: string; name: string; versions: Version[] };
export type Artifact = { id: string; kind: string; object_key: string; sha256: string; byte_size: number; content_type: string };
export type Run = { id: string; status: string; attempts: Array<{ id: string; attempt_number: number; status: string; error_code?: string | null }>; artifacts: Artifact[] };
