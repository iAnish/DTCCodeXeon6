# Starts the three parts, each in its own PowerShell window, then opens the dashboard.
# Close a window (or press Ctrl+C in it) to stop that part.
. (Join-Path $PSScriptRoot "_common.ps1")
$shell = (Get-Process -Id $PID).Path          # powershell.exe or pwsh.exe, whichever runs this script

function Start-Part([string]$Script) {
    $file = Join-Path $PSScriptRoot $Script
    Start-Process -FilePath $shell -ArgumentList @("-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$file`"")
}

Start-Part "start-llm.ps1"          # GPU: Gemma 2 9B on OpenVINO Model Server
Start-Part "start-api.ps1"          # CPU: API; NPU: classical-ML inference
Start-Part "start-dashboard.ps1"    # CPU: dashboard

Write-Host "Waiting for the API on port $ApiPort ..."
if (Wait-Http "http://127.0.0.1:$ApiPort/api/v1/health" 120) {
    Start-Process "http://localhost:$DashboardPort"
    Write-Host "Dashboard: http://localhost:$DashboardPort   API: http://localhost:$ApiPort   LLM: http://localhost:$LlmPort/v3" -ForegroundColor Green
    Write-Host "The LLM window downloads/loads Gemma on first start; diagnoses use the rule-based fallback until it is ready."
} else {
    Write-Warning "The API did not answer within 2 minutes - check the 'Fleet Insight - API' window."
}
