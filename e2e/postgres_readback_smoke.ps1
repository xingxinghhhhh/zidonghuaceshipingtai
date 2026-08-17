param(
    [string]$ApiBaseUrl = "http://127.0.0.1:8000",
    [Parameter(Mandatory = $true)][string]$ProjectId,
    [Parameter(Mandatory = $true)][string]$RunId,
    [string]$Actor = "postgres-smoke"
)

$headers = @{ "x-actor" = $Actor }
$project = Invoke-RestMethod -Method Get -Uri "$ApiBaseUrl/api/v1/projects/$ProjectId" -Headers $headers
$run = Invoke-RestMethod -Method Get -Uri "$ApiBaseUrl/api/v1/runs/$RunId" -Headers $headers
$artifacts = Invoke-RestMethod -Method Get -Uri "$ApiBaseUrl/api/v1/runs/$RunId/artifacts" -Headers $headers

[pscustomobject]@{
    project_id = $project.id
    project_name = $project.name
    run_id = $run.id
    run_status = $run.status
    attempt_count = @($run.attempts).Count
    artifact_count = @($artifacts).Count
} | ConvertTo-Json -Depth 8
