"""Run an API/MinIO tamper-and-restore acceptance check inside Compose."""

import time

import boto3
import httpx


def post(client: httpx.Client, url: str, payload: dict[str, object]) -> dict[str, object]:
    response = client.post(url, json=payload, headers={"x-actor": "minio-tamper"})
    response.raise_for_status()
    return response.json()


with httpx.Client(base_url="http://api:8000", timeout=10) as client:
    for _ in range(30):
        try:
            if client.get("/readyz").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(1)
    else:
        raise RuntimeError("API did not become ready")
    project = post(client, "/api/v1/projects", {"name": "minio-tamper-smoke"})
    project_id = str(project["id"])
    environment = post(client, f"/api/v1/projects/{project_id}/environments", {"name": "fixture", "base_url": "http://fixture:8010"})
    case = post(client, f"/api/v1/projects/{project_id}/test-cases", {"name": "health", "payload": {"method": "GET", "url": "/health"}})
    version_id = str(case["versions"][0]["id"])  # type: ignore[index]
    run = post(client, f"/api/v1/projects/{project_id}/runs", {"environment_id": environment["id"], "test_case_version_id": version_id, "idempotency_key": "minio-tamper-1"})  # type: ignore[index]
    run_id = str(run["id"])
    for _ in range(30):
        time.sleep(1)
        run = client.get(f"/api/v1/runs/{run_id}", headers={"x-actor": "minio-tamper"}).json()
        if run["status"] in {"passed", "failed", "timeout", "infra_error", "evidence_incomplete"}:
            break
    assert run["status"] == "passed", run
    artifacts = client.get(f"/api/v1/runs/{run_id}/artifacts", headers={"x-actor": "minio-tamper"})
    artifacts.raise_for_status()
    artifact = artifacts.json()[0]
    original = client.get(f"/api/v1/artifacts/{artifact['id']}/download", headers={"x-actor": "minio-tamper"})
    original.raise_for_status()

    s3 = boto3.client("s3", endpoint_url="http://minio:9000", aws_access_key_id="minioadmin", aws_secret_access_key="minioadmin")
    s3.put_object(Bucket="testops-artifacts", Key=artifact["object_key"], Body=b"tampered", ContentType=artifact["content_type"])
    tampered = client.get(f"/api/v1/runs/{run_id}/artifacts", headers={"x-actor": "minio-tamper"})
    assert tampered.status_code == 409, tampered.text

    s3.put_object(Bucket="testops-artifacts", Key=artifact["object_key"], Body=original.content, ContentType=artifact["content_type"], Metadata={"sha256": artifact["sha256"]})
    restored = client.get(f"/api/v1/runs/{run_id}/artifacts", headers={"x-actor": "minio-tamper"})
    restored.raise_for_status()
    assert len(restored.json()) == 4
    forbidden = client.get(f"/api/v1/runs/{run_id}/artifacts", headers={"x-actor": "other-actor"})
    assert forbidden.status_code == 403

print({"status": "passed", "run_id": run_id, "artifacts": 4, "tamper_status": 409, "forbidden_status": 403})
