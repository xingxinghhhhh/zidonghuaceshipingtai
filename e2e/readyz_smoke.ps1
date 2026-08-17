param(
    [string]$ApiBaseUrl = "http://127.0.0.1:8000"
)

try {
    $response = Invoke-WebRequest -UseBasicParsing -Uri "$ApiBaseUrl/readyz" -ErrorAction Stop
    [pscustomobject]@{ status_code = [int]$response.StatusCode; body = $response.Content } | ConvertTo-Json -Compress
}
catch {
    $statusCode = if ($_.Exception.Response) { [int]$_.Exception.Response.StatusCode } else { 0 }
    [pscustomobject]@{ status_code = $statusCode; body = $_.ErrorDetails.Message } | ConvertTo-Json -Compress
}
