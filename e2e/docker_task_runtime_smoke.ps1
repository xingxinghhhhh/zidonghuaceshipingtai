$ErrorActionPreference = "Stop"
$base = "http://localhost:8000"
$headers = @{ "x-actor" = "docker-task-smoke" }
function Post-Json([string]$uri, [hashtable]$body) {
  Invoke-RestMethod -Method Post -Uri $uri -Headers $headers -ContentType "application/json" -Body ($body | ConvertTo-Json -Depth 10)
}

$project = Post-Json "$base/api/v1/projects" @{ name = "docker-task-runtime-smoke" }
$environment = Post-Json "$base/api/v1/projects/$($project.id)/environments" @{ name = "fixture"; base_url = "http://fixture:8010" }
$case = Post-Json "$base/api/v1/projects/$($project.id)/test-cases" @{ name = "delay"; payload = @{ method = "GET"; url = "/delay/2"; timeout_seconds = 1 } }
$run = Post-Json "$base/api/v1/projects/$($project.id)/runs" @{ environment_id = $environment.id; test_case_version_id = $case.versions[0].id; idempotency_key = "docker-task-timeout"; timeout_seconds = 1 }
for ($i = 0; $i -lt 30; $i++) {
  Start-Sleep -Seconds 1
  $run = Invoke-RestMethod -Uri "$base/api/v1/runs/$($run.id)" -Headers $headers
  if ($run.status -in @("passed", "failed", "timeout", "infra_error", "evidence_incomplete")) { break }
}
if ($run.status -ne "timeout" -or $run.attempts[0].error_code -ne "request_timeout") { throw "expected task timeout/request_timeout, got $($run.status)/$($run.attempts[0].error_code)" }

$blocked = Post-Json "$base/api/v1/projects/$($project.id)/environments" @{ name = "blocked-host"; base_url = "http://example.com" }
$blockedCase = Post-Json "$base/api/v1/projects/$($project.id)/test-cases" @{ name = "blocked"; payload = @{ method = "GET"; url = "/health" } }
$blockedRun = Post-Json "$base/api/v1/projects/$($project.id)/runs" @{ environment_id = $blocked.id; test_case_version_id = $blockedCase.versions[0].id; idempotency_key = "docker-task-allowlist" }
for ($i = 0; $i -lt 30; $i++) {
  Start-Sleep -Seconds 1
  $blockedRun = Invoke-RestMethod -Uri "$base/api/v1/runs/$($blockedRun.id)" -Headers $headers
  if ($blockedRun.status -in @("passed", "failed", "timeout", "infra_error", "evidence_incomplete")) { break }
}
if ($blockedRun.status -ne "infra_error" -or $blockedRun.attempts[0].error_code -ne "task_url_not_allowed") { throw "expected allowlist rejection, got $($blockedRun.status)/$($blockedRun.attempts[0].error_code)" }
[pscustomobject]@{ timeout_status = $run.status; timeout_error = $run.attempts[0].error_code; blocked_status = $blockedRun.status; blocked_error = $blockedRun.attempts[0].error_code }
