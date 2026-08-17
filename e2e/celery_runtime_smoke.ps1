param(
    [string]$ApiBaseUrl = "http://127.0.0.1:8000",
    [string]$Actor = "celery-smoke"
)

$headers = @{ "x-actor" = $Actor }

function Wait-Run([string]$RunId) {
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        $run = Invoke-RestMethod -Method Get -Uri "$ApiBaseUrl/api/v1/runs/$RunId" -Headers $headers
        if ($run.status -in @("passed", "failed", "timeout", "infra_error", "evidence_incomplete", "cancelled")) {
            return $run
        }
        Start-Sleep -Seconds 1
    }
    throw "run did not converge: $RunId"
}

$project = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects" -Headers $headers -ContentType "application/json" -Body (@{ name = "celery-runtime-smoke" } | ConvertTo-Json)
$environment = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/environments" -Headers $headers -ContentType "application/json" -Body (@{ name = "fixture"; base_url = "http://fixture:8010" } | ConvertTo-Json)

function New-Run([string]$Name, [int]$ExpectedStatus, [string]$BaseUrl = "http://fixture:8010") {
    $case = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/test-cases" -Headers $headers -ContentType "application/json" -Body (@{ name = $Name; payload = @{ method = "GET"; url = "/health"; assertions = @(@{ type = "status_code"; expected = $ExpectedStatus }) } } | ConvertTo-Json -Depth 8)
    $run = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/runs" -Headers $headers -ContentType "application/json" -Body (@{ environment_id = $environment.id; test_case_version_id = $case.versions[0].id; idempotency_key = "celery-$Name" } | ConvertTo-Json)
    return Wait-Run $run.id
}

$passed = New-Run "passed" 200
$failed = New-Run "failed" 201
$infraCase = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/test-cases" -Headers $headers -ContentType "application/json" -Body (@{ name = "infra"; payload = @{ method = "GET"; url = "/health" } } | ConvertTo-Json -Depth 8)
$infraEnvironment = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/environments" -Headers $headers -ContentType "application/json" -Body (@{ name = "unreachable"; base_url = "http://fixture:8999" } | ConvertTo-Json)
$infraRequest = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/runs" -Headers $headers -ContentType "application/json" -Body (@{ environment_id = $infraEnvironment.id; test_case_version_id = $infraCase.versions[0].id; idempotency_key = "celery-infra" } | ConvertTo-Json)
$infra = Wait-Run $infraRequest.id

$summary = [pscustomobject]@{
    passed_status = $passed.status
    passed_worker = $passed.attempts[0].worker_id
    passed_lease_id = $passed.attempts[0].lease_id
    passed_artifacts = @($passed.artifacts).Count
    failed_status = $failed.status
    failed_error_code = $failed.attempts[0].error_code
    infra_status = $infra.status
    infra_error_code = $infra.attempts[0].error_code
}
$summary | ConvertTo-Json -Depth 8
if ($summary.passed_status -ne "passed" -or $summary.failed_status -ne "failed" -or $summary.infra_status -ne "infra_error" -or [string]::IsNullOrWhiteSpace($summary.passed_worker) -or $summary.passed_artifacts -ne 4) {
    throw "Celery runtime smoke failed"
}
