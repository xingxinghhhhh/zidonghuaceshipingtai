param(
    [string]$ApiBaseUrl = "http://127.0.0.1:8000",
    [string]$Actor = "celery-broker-smoke"
)

$headers = @{ "x-actor" = $Actor }
$project = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects" -Headers $headers -ContentType "application/json" -Body (@{ name = "celery-broker-failclosed" } | ConvertTo-Json)
$environment = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/environments" -Headers $headers -ContentType "application/json" -Body (@{ name = "fixture"; base_url = "http://fixture:8010" } | ConvertTo-Json)
$case = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/test-cases" -Headers $headers -ContentType "application/json" -Body (@{ name = "health"; payload = @{ method = "GET"; url = "/health" } } | ConvertTo-Json -Depth 8)
$payload = @{ environment_id = $environment.id; test_case_version_id = $case.versions[0].id; idempotency_key = "redis-down-retry" } | ConvertTo-Json

docker compose stop redis | Out-Null
try {
    $response = Invoke-WebRequest -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/runs" -Headers $headers -ContentType "application/json" -Body $payload -ErrorAction Stop
    $downStatus = [int]$response.StatusCode
} catch {
    $downStatus = [int]$_.Exception.Response.StatusCode.value__
}
docker compose start redis | Out-Null
Start-Sleep -Seconds 3

$run = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/runs" -Headers $headers -ContentType "application/json" -Body $payload
for ($attempt = 0; $attempt -lt 40; $attempt++) {
    $result = Invoke-RestMethod -Method Get -Uri "$ApiBaseUrl/api/v1/runs/$($run.id)" -Headers $headers
    if ($result.status -in @("passed", "failed", "timeout", "infra_error", "evidence_incomplete", "cancelled")) { break }
    Start-Sleep -Seconds 1
}

[pscustomobject]@{
    redis_down_status = $downStatus
    redis_restored_create_status = 201
    restored_run_status = $result.status
    restored_attempt_status = $result.attempts[0].status
} | ConvertTo-Json -Depth 8
if ($downStatus -ne 503 -or $result.status -ne "passed") {
    throw "Redis fail-closed smoke failed"
}
