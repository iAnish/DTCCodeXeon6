# Fleet Insight dashboard (the same HTML/JS as the Docker build), served by a small Python server
# that also proxies /api and the live event stream to the API. Replaces the nginx container.
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "_common.ps1")
$Host.UI.RawUI.WindowTitle = "Fleet Insight - Dashboard"
if (-not (Test-Path $VenvPython)) { throw "Python environment missing - run windows\setup.ps1 first" }

$env:READ_API_KEY    = $ReadApiKey
$env:DASHBOARD_TITLE = "Fleet Insight - Core Ultra"
& $VenvPython (Join-Path $DashDir "dev_server.py") --api "http://127.0.0.1:$ApiPort" --port $DashboardPort
