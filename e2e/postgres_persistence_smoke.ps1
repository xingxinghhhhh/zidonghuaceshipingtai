param(
    [string]$ApiBaseUrl = "http://127.0.0.1:8000",
    [string]$Actor = "postgres-smoke"
)

$headers = @{ "x-actor" = $Actor }
$project = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects" -Headers $headers -ContentType "application/json" -Body (@{ name = "postgres-persistence-smoke" } | ConvertTo-Json)
$environment = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/environments" -Headers $headers -ContentType "application/json" -Body (@{ name = "fixture"; base_url = "http://fixture:8010" } | ConvertTo-Json)
$testCase = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/test-cases" -Headers $headers -ContentType "application/json" -Body (@{ name = "health"; payload = @{ method = "GET"; url = "/health"; assertions = @(@{ type = "status_code"; expected = 200 }) } } | ConvertTo-Json -Depth 8)
$versionId = $testCase.versions[0].id
$runBody = @{ environment_id = $environment.id; test_case_version_id = $versionId; idempotency_key = "postgres-smoke-idempotency" } | ConvertTo-Json
$firstRun = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/runs" -Headers $headers -ContentType "application/json" -Body $runBody
$secondRun = Invoke-RestMethod -Method Post -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/runs" -Headers $headers -ContentType "application/json" -Body $runBody
$audit = Invoke-RestMethod -Method Get -Uri "$ApiBaseUrl/api/v1/projects/$($project.id)/audit" -Headers $headers

[pscustomobject]@{
    project_id = $project.id
    environment_id = $environment.id
    test_case_id = $testCase.id
    test_case_version_id = $versionId
    first_run_id = $firstRun.id
    second_run_id = $secondRun.id
    idempotency_same_run = ($firstRun.id -eq $secondRun.id)
    run_status = $firstRun.status
    audit_event_count = @($audit).Count
} | ConvertTo-Json -Depth 8
