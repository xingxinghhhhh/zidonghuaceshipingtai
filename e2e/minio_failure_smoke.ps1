$ErrorActionPreference = "Stop"
$base = "http://localhost:8000"
$headers = @{ "x-actor" = "minio-failure" }
function Post-Json([string]$uri, [hashtable]$body) {
  Invoke-RestMethod -Method Post -Uri $uri -Headers $headers -ContentType "application/json" -Body ($body | ConvertTo-Json -Depth 10)
}

$project = Post-Json "$base/api/v1/projects" @{ name = "minio-failure-smoke" }
$environment = Post-Json "$base/api/v1/projects/$($project.id)/environments" @{ name = "fixture"; base_url = "http://fixture:8010" }
$case = Post-Json "$base/api/v1/projects/$($project.id)/test-cases" @{ name = "health"; payload = @{ method = "GET"; url = "/health" } }
docker compose stop minio | Out-Host
try {
  $readyStatus = 0
  try { Invoke-WebRequest -UseBasicParsing "$base/readyz" -ErrorAction Stop | Out-Null } catch { $readyStatus = $_.Exception.Response.StatusCode.value__ }
  if ($readyStatus -ne 503) { throw "expected readyz 503 while MinIO is stopped, got $readyStatus" }
  $run = Post-Json "$base/api/v1/projects/$($project.id)/runs" @{ environment_id = $environment.id; test_case_version_id = $case.versions[0].id; idempotency_key = "minio-failure-1" }
  for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    $run = Invoke-RestMethod -Uri "$base/api/v1/runs/$($run.id)" -Headers $headers
    if ($run.status -in @("passed", "failed", "timeout", "infra_error", "evidence_incomplete")) { break }
  }
  if ($run.status -ne "evidence_incomplete") { throw "expected evidence_incomplete, got $($run.status)" }
  [pscustomobject]@{ readyz_when_down = $readyStatus; run_status = $run.status; error_code = $run.attempts[0].error_code }
} finally {
  docker compose start minio | Out-Host
}
