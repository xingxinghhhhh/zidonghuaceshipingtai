from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx

BASE_URL = "http://127.0.0.1:8000"
HEADERS = {"x-actor": "postgres-concurrency-smoke"}


def post(path: str, payload: dict[str, object]) -> httpx.Response:
    return httpx.post(f"{BASE_URL}{path}", headers=HEADERS, json=payload, timeout=10)


project = post("/api/v1/projects", {"name": f"concurrency-{uuid4()}"}).json()
project_id = project["id"]
environment = post(f"/api/v1/projects/{project_id}/environments", {"name": "fixture", "base_url": "http://fixture:8010"}).json()
test_case = post(
    f"/api/v1/projects/{project_id}/test-cases",
    {"name": "health", "payload": {"method": "GET", "url": "/health"}},
).json()
payload = {
    "environment_id": environment["id"],
    "test_case_version_id": test_case["versions"][0]["id"],
    "idempotency_key": f"concurrent-{uuid4()}",
}

with ThreadPoolExecutor(max_workers=8) as pool:
    responses = list(pool.map(lambda _: post(f"/api/v1/projects/{project_id}/runs", payload), range(8)))

ids = {response.json().get("id") for response in responses if response.status_code == 201}
statuses = [response.status_code for response in responses]
if statuses.count(201) != 8 or len(ids) != 1:
    raise SystemExit(f"concurrency idempotency failed: statuses={statuses}, ids={ids}")

print({"statuses": statuses, "unique_run_ids": len(ids), "run_id": next(iter(ids))})
