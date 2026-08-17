$ErrorActionPreference = "Stop"
$base = "http://localhost:8000"
$headers = @{ "x-actor" = "minio-smoke" }

function Post-Json([string]$uri, [hashtable]$body) {
  Invoke-RestMethod -Method Post -Uri $uri -Headers $headers -ContentType "application/json" -Body ($body | ConvertTo-Json -Depth 10)
}

$project = Post-Json "$base/api/v1/projects" @{ name = "minio-runtime-smoke" }
$environment = Post-Json "$base/api/v1/projects/$($project.id)/environments" @{ name = "fixture"; base_url = "http://fixture:8010" }
$case = Post-Json "$base/api/v1/projects/$($project.id)/test-cases" @{ name = "health"; payload = @{ method = "GET"; url = "/health"; assertions = @(@{ type = "status_code"; expected = 200 }) } }
$run = Post-Json "$base/api/v1/projects/$($project.id)/runs" @{ environment_id = $environment.id; test_case_version_id = $case.versions[0].id; idempotency_key = "minio-runtime-1" }

for ($i = 0; $i -lt 30; $i++) {
  Start-Sleep -Seconds 1
  $run = Invoke-RestMethod -Uri "$base/api/v1/runs/$($run.id)" -Headers $headers
  if ($run.status -in @("passed", "failed", "timeout", "infra_error", "evidence_incomplete")) { break }
}
if ($run.status -ne "passed") { throw "expected passed, got $($run.status)" }

$artifacts = Invoke-RestMethod -Uri "$base/api/v1/runs/$($run.id)/artifacts" -Headers $headers
if ($artifacts.Count -ne 4) { throw "expected 4 artifacts, got $($artifacts.Count)" }
$artifact = $artifacts[0]
if (-not $artifact.object_key.StartsWith("projects/")) { throw "object key is not project-scoped" }
if ($artifact.byte_size -le 0) { throw "artifact byte size is missing" }
$download = Invoke-WebRequest -UseBasicParsing -Uri "$base/api/v1/artifacts/$($artifact.id)/download" -Headers $headers
if ([int]$download.StatusCode -ne 200 -or $download.RawContentStream.Length -ne $artifact.byte_size) { throw "artifact download mismatch" }

$bobStatus = 0
try {
  Invoke-WebRequest -UseBasicParsing -Uri "$base/api/v1/runs/$($run.id)/artifacts" -Headers @{ "x-actor" = "other-actor" } -ErrorAction Stop | Out-Null
} catch {
  $bobStatus = $_.Exception.Response.StatusCode.value__
}
if ($bobStatus -ne 403) { throw "expected cross-project access 403, got $bobStatus" }

[pscustomobject]@{
  project_id = $project.id
  run_id = $run.id
  status = $run.status
  artifacts = $artifacts.Count
  object_key_prefix = ($artifact.object_key -split "/" | Select-Object -First 5) -join "/"
  byte_size = $artifact.byte_size
  download_status = $download.StatusCode
  cross_project_status = $bobStatus
}
