# Fleet Insight API on the CPU (Uvicorn). Classical-ML inference is compiled with OpenVINO for the
# NPU (fallback GPU, CPU); training runs on the CPU with oneDAL (Intel Extension for Scikit-learn).
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "_common.ps1")
$Host.UI.RawUI.WindowTitle = "Fleet Insight - API (CPU, ML on $OvMlDevices)"
if (-not (Test-Path $VenvPython)) { throw "Python environment missing - run windows\setup.ps1 first" }

Set-ApiEnvironment

Set-Location $ApiDir
Write-Host "API on http://0.0.0.0:$ApiPort  (data in $DataDir)" -ForegroundColor Cyan
& $VenvPython -m uvicorn app.main:app --host 0.0.0.0 --port $ApiPort
